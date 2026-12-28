"""Exercise the installed CLI against deterministic jobs. No public RPC."""

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from event_decoder import token_event
from test_v3 import A, B, ContractQuery, JobStore, plan_investigation, request, run
from v3 import brief_result, event_activity, main


class BriefTests(unittest.TestCase):
    def test_usdc_reference_block_distinguishes_logs_from_direct_transactions(self):
        source = Path(__file__).parents[1] / "examples/beta/ethereum-26468359-drpc.json"
        sample = json.loads(source.read_text())["circle"]
        events = [
            {
                "transaction_hash": row[0],
                "evidence_ref": index,
                "token": token_event({"data": row[1], "topics": row[3]}),
            }
            for index, row in sample["events"].items()
        ]
        result = event_activity(events)
        self.assertEqual(result["denominator"], 171)
        self.assertEqual(result["distinct_transaction_hashes"], 25)
        self.assertEqual(result["top_events"], 135)
        self.assertEqual(result["top_zero_value_transfers"], 135)
        self.assertEqual(result["zero_value_transfers"], 135)
        self.assertEqual(result["nonzero_transfers"], 32)
        self.assertEqual(result["approvals"], 4)
        self.assertEqual(len(sample["transactions"]), 12)
        self.assertNotIn(result["top_transaction_hash"], sample["transactions"])
        self.assertEqual(sample["events"][result["top_example"]][0], result["top_transaction_hash"])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = JobStore(tmp.name)

    def collect(self, query=None, goal="overview", payload=None):
        job = self.store.create(plan_investigation({**(payload or request()), "goal": goal}))
        run(self.store, job, query_fn=query or ContractQuery())
        return self.store.result(job)

    def test_read_only_project_summary(self):
        full = self.collect()
        before = self.store.state(full["id"])
        out = io.StringIO()
        with patch("v3.run", side_effect=AssertionError), contextlib.redirect_stdout(out):
            self.assertEqual(
                main(["--store", str(self.store.root), "--show", full["id"], "--brief"]), 0
            )
        self.assertEqual(self.store.state(full["id"]), before)
        self.assertLess(len(out.getvalue()), len(json.dumps(full)))
        chain = json.loads(out.getvalue())["chains"]["10143"]
        self.assertEqual(chain["direct_to"]["top"], {"count": 1, "denominator": 1, "address": B})
        self.assertEqual(chain["direct_to"]["successful_senders"], 1)
        self.assertEqual(chain["observed_successful_wei"]["net_external"], "0")
        self.assertEqual(chain["observed_successful_wei"]["internal"], str(10**18))
        catalog = full["chains"]["10143"]["report"]["evidence_index"]
        activity = chain["event_activity"]
        self.assertEqual(activity["distinct_transaction_hashes"], 1)
        self.assertEqual(activity["top_events"], 3)
        self.assertEqual(activity["zero_value_transfers"], 0)
        self.assertEqual(activity["nonzero_transfers"], 1)
        self.assertEqual(activity["approvals"], 1)
        self.assertEqual(activity["denominator"], chain["events"])
        self.assertIn(
            activity["top_transaction_hash"], catalog[activity["top_example"]]["explorer_url"]
        )
        self.assertIn(chain["direct_to"]["top_example"], catalog)
        for sample in chain["examples"]:
            self.assertEqual(sample["url"], catalog[sample["ref"]]["explorer_url"])

    def test_missing_store_stays_missing(self):
        missing = Path(self.store.root) / "missing"
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(["--store", str(missing), "--show", "bad"]), 2)
        self.assertFalse(missing.exists())

    def test_unknown_and_zero_are_distinct_per_stream(self):
        for group, other, observed in (
            ("events", "transactions", 1),
            ("transactions", "events", 3),
        ):
            for complete in (True, False):

                def collect(*args):
                    data = ContractQuery()(*args)
                    report = data["report"]
                    report["on_chain_evidence"][group] = []
                    report["calculation"][group[:-1] + "_refs"] = []
                    coverage = data["coverage"]
                    if not complete:
                        coverage["complete"] = coverage[group]["complete"] = False
                        coverage[group]["gaps"] = [{"reason": "index_unavailable"}]
                    return data

                full = self.collect(collect, goal="activity")
                chain = brief_result(full)["chains"]["10143"]
                facts = full["conclusions"]["facts"][0]
                self.assertEqual(facts[other], observed)
                self.assertEqual(facts[group], 0 if complete else None)
                self.assertEqual(chain[group], facts[group])
                if not complete:
                    self.assertIn("index_unavailable", chain["stream_gaps"][group])
                self.assertNotIn("observed_successful_wei", chain)

    def test_missing_contract_and_disputed_provider(self):
        full = self.collect(ContractQuery(B), goal="flows")
        chain = brief_result(full)["chains"]["10143"]
        self.assertEqual(chain["included_contracts"], [A])
        self.assertEqual(chain["excluded_contracts"], [B])
        self.assertFalse(any(chain["coverage_complete"].values()))
        self.assertNotIn("direct_to", chain)
        with patch("v3.corroborate", return_value={"status": "disagreement"}):
            full = self.collect()
        chain = brief_result(full)["chains"]["10143"]
        self.assertIsNone(chain["transactions"])
        self.assertIsNone(chain["events"])
        self.assertNotIn("observed_successful_wei", chain)

    def test_complete_cannot_hide_unknown_receipt_or_dropped_row(self):
        for fault in ("omission", "status", "coverage"):

            def bad(*args):
                data = ContractQuery()(*args)
                report = data["report"]
                if fault == "omission":
                    report["calculation"]["transaction_refs"] = []
                elif fault == "status":
                    report["on_chain_evidence"]["transactions"][0]["status"] = "unknown"
                else:
                    report["coverage"]["receipts"]["complete"] = False
                return data

            full = self.collect(bad)
            self.assertFalse(full["complete"])
            self.assertIsNone(brief_result(full)["chains"]["10143"]["transactions"])

    def test_documented_request_cli_and_offline_replay(self):
        example = Path(__file__).resolve().parents[1] / "examples" / "compound-activity.json"
        base = ["--store", str(self.store.root)]

        def invoke(args, code):
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(main(base + args), code, out.getvalue())
            return json.loads(out.getvalue())

        def local(store, job):
            return run(
                store,
                job,
                query_fn=ContractQuery(),
                resolve_fn=lambda *_: {"start_block": 1, "end_block": 3},
            )

        with patch("v3.run", side_effect=local):
            short = invoke(["--input", str(example), "--brief"], 0)
            self.assertEqual(list(short["chains"]), ["1"])
            self.assertEqual(short["chains"]["1"]["direct_to"]["top"], None)
            full = invoke(["--show", short["id"]], 0)
            self.assertEqual(short, brief_result(full))
            self.assertEqual(invoke(["--resume", short["id"], "--brief"], 0), short)
            for mode in ("--show", "--resume"):
                self.assertEqual(
                    invoke([mode, short["id"], "--objective", "flows"], 2)["category"],
                    "invalid_plan",
                )

    def test_distinct_transaction_and_success_denominators(self):
        from v3 import activity_summary

        rows = [
            {
                "from": sender,
                "to": A,
                "block": 3,
                "timestamp": "2026-01-01T00:00:00Z",
                "status": status,
                "evidence_ref": str(i),
            }
            for i, (sender, status) in enumerate(
                [(A, "failed"), (B, "success"), (A, "unknown"), (B, "success")]
            )
        ]
        contracts = [
            {
                "address": A,
                "deployment_block": 1,
                "deployed_at": None,
                "attribution": {"status": "confirmed"},
            }
        ]
        counts = [{"address": a, "count": 2, "denominator": 4} for a in (A, B)]
        summary = activity_summary(contracts, rows, counts)
        self.assertEqual(summary["attempts"], 4)
        self.assertEqual(summary["tied_for_first"], 2)
        self.assertEqual(summary["successful_senders"], 1)
        self.assertEqual(summary["observed_successes"], 2)
        self.assertEqual(summary["repeat_senders"], 2)
