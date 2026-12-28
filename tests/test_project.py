import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/chainclue/scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from citations import digest
from event_decoder import decimal_amount, log_fields, token_event
from project import investigate_project
from test_investigation import STAMP, TOKEN, A, B, H, Ledger, args, investigate, iso
from verify_evidence import verify

FIXTURES = Path(__file__).parent / "fixtures"


class RealFixtureTests(unittest.TestCase):
    def test_public_logs_and_offline_integer_precision(self):
        fixture = json.loads((FIXTURES / "monad_testnet_usdc.json").read_text())
        for case in fixture["cases"]:
            event = log_fields(case["raw_log"])
            parsed = token_event(event)
            self.assertEqual(
                (parsed["kind"], parsed["amount_raw"]), (case["kind"], case["amount_raw"])
            )
            self.assertEqual(event["transaction_hash"], case["receipt"]["transactionHash"])
            self.assertEqual(event["block_hash"], case["receipt"]["blockHash"])
            self.assertIsNone(decimal_amount(parsed["amount_raw"], None))
        self.assertEqual(decimal_amount(fixture["cases"][0]["amount_raw"], 6), "0.100000")


class ProjectTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.manifest = {
            "schema_version": "1",
            "project": "Fixture",
            "deployments": [
                {
                    "id": "testnet",
                    "chain_id": 10143,
                    "contracts": [
                        self.contract(A, "a.json"),
                        self.contract(B, "b.json"),
                        self.contract(TOKEN, "must-not-open.json", "unconfirmed"),
                    ],
                }
            ],
        }
        self.address_report("a.json", A)
        self.address_report("b.json", B)

    def contract(self, address, file, status="confirmed"):
        return {
            "address": address,
            "report_file": file,
            "deployment_block": 1,
            "deployed_at": iso(STAMP + 1),
            "attribution": {"status": status, "sources": ["https://example.org/project"]},
        }

    def address_report(self, file, address, ledger=None):
        parsed = args("--start-block", "1", "--end-block", "3")
        parsed.address = address
        result = investigate(parsed, ledger or Ledger())
        self.put(file, result)
        return result

    def put(self, file, value):
        (self.root / file).write_text(json.dumps(value))

    def run_project(self):
        self.put("project.json", self.manifest)
        return investigate_project(self.root / "project.json")

    def test_cli_deduplicates_and_preserves_attribution_boundary(self):
        self.put("project.json", self.manifest)
        package = Path(__file__).parents[1] / "skills/chainclue/scripts/query.py"
        run = subprocess.run(
            [sys.executable, str(package), "--project-file", str(self.root / "project.json")],
            capture_output=True,
            text=True,
        )
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        report = json.loads(run.stdout)["report"]
        (self.root / "result.json").write_text(run.stdout)
        verifier = Path(__file__).parents[1] / "scripts/verify_evidence.py"
        checked = subprocess.check_output(
            [sys.executable, str(verifier), str(self.root / "result.json")], text=True
        )
        self.assertEqual(json.loads(checked)["transactions"], 1)
        evidence = report["on_chain_evidence"]
        metrics = report["deterministic_metrics"]
        self.assertEqual(metrics["transactions"], 1)
        self.assertEqual(metrics["events"], 3)
        self.assertEqual(
            metrics["successful_native_value_wei"], {"in": "0", "out": "0", "internal": str(10**18)}
        )
        tx = evidence["transactions"][0]
        self.assertEqual(tx["hash"], H)
        self.assertEqual(tx["observed_for"], sorted([A, B]))
        self.assertEqual(
            report["evidence_index"][tx["evidence_ref"]]["raw_sha256"],
            digest(tx["raw_transaction"]),
        )
        self.assertEqual(
            report["deployments"][0]["contracts"][-1]["exclusion"], "attribution_not_confirmed"
        )

    def test_mixed_snapshots_and_path_escape_remain_partial(self):
        for fault in ("snapshot", "path"):
            with self.subTest(fault=fault):
                if fault == "snapshot":
                    b = json.loads((self.root / "b.json").read_text())
                    b["report"]["resolved_range"]["end_block_hash"] = "0x" + "ab" * 32
                    self.put("b.json", b)
                else:
                    self.manifest["deployments"][0]["contracts"][1]["report_file"] = (
                        "../escape.json"
                    )
                result = self.run_project()
                self.assertFalse(result["coverage"]["complete"])
                self.assertEqual(result["report"]["deterministic_metrics"]["transactions"], 1)

    def test_verifier_recomputes_initiator_counts_and_denominator(self):
        verifier = Path(__file__).parents[1] / "scripts/verify_evidence.py"
        for field in ("count", "denominator", "address"):
            result = self.run_project()
            result["report"]["deterministic_metrics"]["direct_initiators"][0][field] = 999
            self.put("bad.json", result)
            checked = subprocess.run(
                [sys.executable, str(verifier), str(self.root / "bad.json")], capture_output=True
            )
            self.assertNotEqual(checked.returncode, 0)

    def test_receipt_conflict_excluded(self):
        chain = Ledger()
        chain.status = "0x0"
        self.address_report("b.json", B, chain)
        result = self.run_project()
        self.assertFalse(result["coverage"]["complete"])
        self.assertIn(
            "cross_report_conflict", [gap["reason"] for gap in result["coverage"]["gaps"]]
        )
        self.assertEqual(result["report"]["deterministic_metrics"]["transactions"], 0)

    def test_aggregation_excludes_inconsistent_display_values_and_contradictory_coverage(self):
        for field in ("amount_display", "decimals_at_block", "decimals", "gap"):
            with self.subTest(field=field):
                bad = self.address_report("a.json", A)
                token = bad["report"]["on_chain_evidence"]["events"][0]["token"]
                if field == "gap":
                    bad["coverage"]["events"]["gaps"].append({"reason": "receipt_log_missing"})
                else:
                    token[field] = "999.000000" if field == "amount_display" else 999
                self.put("a.json", bad)
                result = self.run_project()
                self.assertFalse(result["coverage"]["complete"])
                self.assertFalse(result["report"]["deployments"][0]["contracts"][0]["included"])
                self.assertTrue(result["report"]["deployments"][0]["contracts"][1]["included"])

    def test_verifier_rejects_changed_decoding_and_omitted_references(self):
        for field in (
            "amount_raw",
            "amount_display",
            "kind",
            "sender",
            "hash",
            "value",
            "refs",
            "gap",
        ):
            with self.subTest(field=field):
                result = self.run_project()
                report = result["report"]
                evidence = report["on_chain_evidence"]
                transfer, approval, _ = evidence["events"]
                if field in ("amount_raw", "amount_display"):
                    transfer["token"][field] = "0"
                elif field == "kind":
                    transfer["token"]["kind"], approval["token"]["kind"] = "Approval", "Transfer"
                elif field == "sender":
                    transfer["token"]["from"] = B
                elif field == "hash":
                    transfer["hash"] = transfer["transaction_hash"]
                    transfer["transaction_hash"] = "0x" + "ab" * 32
                elif field == "value":
                    evidence["transactions"][0]["value_wei"] = "0"
                elif field == "refs":
                    report["calculation"]["event_refs"] = []
                else:
                    member = report["deployments"][0]["contracts"][0]
                    member["coverage"]["events"]["gaps"].append({"reason": "receipt_log_missing"})
                self.put("altered.json", result)
                with self.assertRaises(AssertionError):
                    verify(self.root / "altered.json")

    def test_legacy_failed_transaction_and_success_logs_cannot_coexist(self):
        def contradict(report):
            tx = report["on_chain_evidence"]["transactions"][0]
            tx["status"] = "failed"
            tx["receipt_evidence"]["status"] = "0x0"
            report["evidence_index"][tx["evidence_ref"]]["receipt_sha256"] = digest(
                tx["receipt_evidence"]
            )

        old = self.run_project()
        contradict(old["report"])
        self.put("old.json", old)
        verifier = Path(__file__).parents[1] / "scripts/verify_evidence.py"
        checked = subprocess.run(
            [sys.executable, str(verifier), str(self.root / "old.json")], capture_output=True
        )
        self.assertNotEqual(checked.returncode, 0)
        self.assertIn(b"failed transaction", checked.stderr)
        for file in ("a.json", "b.json"):
            result = json.loads((self.root / file).read_text())
            contradict(result["report"])
            self.put(file, result)
        result = self.run_project()
        self.assertFalse(result["coverage"]["complete"])
        evidence = result["report"]["on_chain_evidence"]
        self.assertEqual(evidence["transactions"], [])
        self.assertEqual(evidence["events"], [])

    def test_before_deployment_and_confirmed_source_requirement(self):
        entry = self.manifest["deployments"][0]["contracts"][0]
        entry["deployment_block"] = 3
        result = self.run_project()
        self.assertEqual(
            result["report"]["deployments"][0]["contracts"][0]["metrics"]["transactions"], 0
        )
        self.assertEqual(
            result["report"]["deterministic_metrics"]["successful_native_value_wei"]["out"],
            str(10**18),
        )
        entry["attribution"]["sources"] = []
        result = self.run_project()
        self.assertEqual(result["errors"][0]["category"], "invalid_project_manifest")
        self.assertIsNone(result["report"]["deterministic_metrics"])

    def test_input_digest_mismatch_rejects_report(self):
        b = json.loads((self.root / "b.json").read_text())
        b["report"]["on_chain_evidence"]["transactions"][0]["raw_transaction"]["value"] = "0x0"
        self.put("b.json", b)
        result = self.run_project()
        self.assertFalse(result["coverage"]["complete"])
        self.assertEqual(result["report"]["deployments"][0]["contracts"][1]["included"], False)
