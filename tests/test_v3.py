import dataclasses
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/chainclue/scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from corroboration import corroborate
from evidence import QueryError
from jobs import JobStore
from test_investigation import A, B, Ledger, args, block_hash, investigate
from v3 import brief_result, plan_investigation, query_contract, run
from verify_evidence import verify


def request():
    return {
        "goal": "activity",
        "scope": {"start_block": 1, "end_block": 3},
        "manifest": {
            "schema_version": "1",
            "project": "Verified fixture",
            "deployments": [
                {
                    "id": "fixture",
                    "chain_id": 10143,
                    "contracts": [
                        {
                            "address": address,
                            "attribution": {
                                "status": "confirmed",
                                "sources": ["https://example.org/verified"],
                            },
                        }
                        for address in (A, B)
                    ],
                }
            ],
        },
    }


@dataclasses.dataclass
class ContractQuery:
    unavailable: str = ""
    calls: list = dataclasses.field(default_factory=list)

    def __call__(self, entry, bounds, seconds):
        self.calls.append(entry["address"])
        if self.unavailable == entry["address"]:
            raise QueryError("fixture unavailable", "timeout")
        config = args(
            "--start-block", str(bounds["start_block"]), "--end-block", str(bounds["end_block"])
        )
        config.address = entry["address"]
        config.verify_contract = True
        config.chain_id = entry["chain_id"]
        ledger = Ledger()
        call = ledger.call

        def reply(method, params):
            if method == "eth_getCode":
                return "0x6000"
            if method == "eth_chainId":
                return hex(entry["chain_id"])
            return call(method, params)

        ledger.call = reply
        return investigate(config, ledger)


class InvestigationJobTests(unittest.TestCase):
    def test_verifier_checks_conclusions_against_chain_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = JobStore(tmp)
            job = store.create(plan_investigation(request()))
            path = store.directory(job) / "result.json"
            run(store, job, query_fn=ContractQuery(B))
            self.assertFalse(verify(path)["complete"])
            run(store, job, query_fn=ContractQuery())
            self.assertTrue(verify(path)["complete"])
            for field in ("events", "proof", "gap", "issues"):
                with self.subTest(field=field):
                    data = store.result(job)
                    fact = data["conclusions"]["facts"][0]
                    if field == "gap":
                        data["chains"]["10143"]["coverage"]["gaps"] = [
                            {"reason": "snapshot_changed"}
                        ]
                    elif field == "issues":
                        data["issues"] = [{"category": "timeout"}]
                    else:
                        fact[field] = [] if field == "proof" else 99999
                    changed = Path(tmp) / "altered.json"
                    changed.write_text(json.dumps(data))
                    with self.assertRaises(AssertionError):
                        verify(changed)

    def test_missing_snapshot_preserves_provider_failure(self):
        entry = plan_investigation(request())["entries"][0]
        for category in ("timeout", "wrong_chain", "rpc_http_error"):
            for pin in ({}, {"pinned_hash": block_hash(3)}):
                with (
                    self.subTest(category=category, pin=pin),
                    patch(
                        "investigation.Client.call", side_effect=QueryError("unavailable", category)
                    ),
                ):
                    with self.assertRaises(QueryError) as raised:
                        query_contract(entry, {**request()["scope"], **pin}, 10)
                    self.assertEqual(raised.exception.category, category)

    def test_failed_refresh_cannot_reinclude_stale_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = JobStore(tmp)
            job = store.create(plan_investigation(request()))
            query = ContractQuery()

            def mismatch(entry, bounds, seconds):
                report = query(entry, bounds, seconds)
                if entry["address"] == A:
                    report["report"]["resolved_range"]["end_block_hash"] = "0x" + "ab" * 32
                return report

            self.assertEqual(run(store, job, query_fn=mismatch)["status"], "partial")
            query.unavailable = B
            self.assertEqual(run(store, job, query_fn=query)["status"], "partial")
            result = store.result(job)
            brief = brief_result(result)["chains"]["10143"]
            self.assertFalse(any(brief["coverage_complete"].values()))
            self.assertEqual(brief["excluded_contracts"], [B])
            self.assertTrue(result["conclusions"]["facts"][0]["counts_are_observed_sample"])
            self.assertTrue((store.directory(job) / f"10143-{B}.json").is_file())
            query.unavailable = ""
            self.assertEqual(run(store, job, query_fn=query)["status"], "complete")
            self.assertEqual(query.calls, [A, B, A, B, B])

    def test_unqueried_chains_are_explained(self):
        payload = request()
        payload["scope"] = {"recent_blocks": 3}
        payload["manifest"]["deployments"].append(
            {
                "id": "excluded",
                "chain_id": 1,
                "contracts": [{"address": A, "attribution": {"status": "disputed"}}],
            }
        )

        def unavailable(chain, bounds, seconds):
            self.assertEqual(chain, 10143)
            raise QueryError("unavailable", "timeout")

        with tempfile.TemporaryDirectory() as tmp:
            store = JobStore(tmp)
            job = store.create(plan_investigation(payload))
            run(store, job, resolve_fn=unavailable)
            brief = brief_result(store.result(job))
            self.assertFalse(brief["chains"])
            skipped = brief["skipped_contracts"]
            self.assertEqual(skipped[0]["attribution"], "disputed")
            self.assertEqual(skipped[0]["reason"], "attribution_not_confirmed")
            self.assertEqual(skipped[1]["reason"], "timeout")
            self.assertEqual(skipped[1]["scope"], payload["scope"])

    def test_non_object_state_file_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = JobStore(tmp)
            job = store.create(plan_investigation(request()))
            (Path(tmp) / job / "state.json").write_text("[]", encoding="utf-8")
            with self.assertRaises(QueryError) as raised:
                store.state(job)
            self.assertEqual(raised.exception.category, "invalid_job")
            with self.assertRaises(QueryError):
                store.result(job)

    def test_state_file_with_wrong_field_types_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = JobStore(tmp)
            job = store.create(plan_investigation(request()))
            path = Path(tmp) / job / "state.json"
            state = json.loads(path.read_text(encoding="utf-8"))
            state["attempts"] = "one"
            path.write_text(json.dumps(state), encoding="utf-8")
            with self.assertRaises(QueryError) as raised:
                store.state(job)
            self.assertEqual(raised.exception.category, "invalid_job")
            with self.assertRaises(QueryError):
                store.result(job)

    def test_empty_log_cache_is_scoped_to_chain_and_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "history.json"
            config = args("--start-block", "1", "--end-block", "3")
            config.history_state_path = str(path)
            empty = Ledger()
            empty.logs = []
            investigate(config, empty)
            doc = json.loads(path.read_text())
            for key, value in (("chain_id", 1), ("end_block_hash", "0x" + "ab" * 32)):
                path.write_text(json.dumps({**doc, key: value}))
                ledger = Ledger()
                result = investigate(config, ledger)
                self.assertTrue(any(name == "eth_getLogs" for name, _ in ledger.calls))
                self.assertEqual(len(result["report"]["on_chain_evidence"]["events"]), 3)

    def test_missing_shared_rows_downgrade_only_affected_streams_and_retry(self):
        for omitted in ("transactions", "events"):
            with self.subTest(omitted=omitted), tempfile.TemporaryDirectory() as tmp:
                store = JobStore(tmp)
                job = store.create(plan_investigation(request()))
                query = ContractQuery()

                def response(entry, bounds, seconds):
                    ledger = Ledger()
                    call = ledger.call

                    def omit(method, params):
                        result = call(method, params)
                        if method == "eth_getBlockByNumber" and omitted == "transactions":
                            result["transactions"] = []
                        if method == "eth_getLogs" and omitted == "events":
                            return []
                        if method == "eth_getTransactionReceipt" and omitted == "events":
                            # Neither source for B sees the log. Only A can expose this omission.
                            result["logs"] = []
                        return result

                    if entry["address"] == B:
                        ledger.call = omit
                    with patch("test_v3.Ledger", return_value=ledger):
                        return query(entry, bounds, seconds)

                state = run(store, job, query_fn=response)
                self.assertEqual(state["status"], "partial")
                brief = brief_result(store.result(job))["chains"]["10143"]
                (gap,) = brief["gaps"]
                self.assertEqual(gap["reason"], "missing_shared_evidence")
                self.assertEqual(gap["address"], B)
                self.assertEqual(gap["count"], 1)
                self.assertIn(
                    gap["example"], store.result(job)["chains"]["10143"]["report"]["evidence_index"]
                )
                self.assertEqual(
                    brief["coverage_complete"],
                    {
                        "transactions": omitted != "transactions",
                        "receipts": omitted != "transactions",
                        "events": omitted != "events",
                    },
                )
                self.assertEqual(run(store, job, query_fn=query)["status"], "complete")
                self.assertEqual(query.calls, [A, B, B])

    def test_snapshot_mismatch_retries_rejected_contract_including_legacy_job(self):
        for legacy, wrong in ((False, A), (False, B), (True, A), (True, B)):
            with self.subTest(legacy=legacy, wrong=wrong), tempfile.TemporaryDirectory() as tmp:
                store = JobStore(tmp)
                job = store.create(plan_investigation(request()))
                query = ContractQuery()

                def response(entry, bounds, seconds):
                    report = query(entry, bounds, seconds)
                    if entry["address"] == wrong and query.calls.count(wrong) == 1:
                        report["report"]["resolved_range"]["end_block_hash"] = "0x" + "ab" * 32
                    elif query.calls.count(entry["address"]) > 1:
                        self.assertNotIn("_history_path", bounds)
                    return report

                state = run(store, job, query_fn=response)
                self.assertEqual(state["status"], "partial")
                self.assertEqual(state["completed"], [])
                if legacy:
                    del state["refresh"]
                    state["completed"] = [f"10143-{A}", f"10143-{B}"]
                    (store.directory(job) / "state.json").write_text(json.dumps(state))
                self.assertEqual(run(store, job, query_fn=response)["status"], "complete")
                self.assertEqual(query.calls, [A, B, A, B])

    def test_disputed_transaction_quarantines_its_events(self):
        query = ContractQuery()

        def response(entry, bounds, seconds):
            ledger = Ledger()
            if entry["address"] == B:
                ledger.status = "0x0"
                ledger.logs = []
            else:
                ledger.logs = [ledger.log, ledger.unknown]
            with patch("test_v3.Ledger", return_value=ledger):
                return query(entry, bounds, seconds)

        with tempfile.TemporaryDirectory() as tmp:
            store = JobStore(tmp)
            job = store.create(plan_investigation(request()))
            self.assertEqual(run(store, job, query_fn=response)["status"], "partial")
            saved = store.result(job)
            brief = brief_result(saved)["chains"]["10143"]
            self.assertIsNone(brief["events"])
            self.assertFalse(brief["coverage_complete"]["events"])
            self.assertEqual(saved["chains"]["10143"]["report"]["on_chain_evidence"]["events"], [])
            self.assertEqual(run(store, job, query_fn=query)["status"], "complete")

    def test_multicontract_flow_and_resume(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = JobStore(tmp)
            job = store.create(plan_investigation(request()))
            probe = ContractQuery(B)
            state = run(store, job, query_fn=probe)
            self.assertEqual(state["status"], "partial")
            self.assertEqual([e["category"] for e in state["issues"]], ["timeout"])
            probe.unavailable = ""
            result = run(store, job, query_fn=probe)
            self.assertEqual(result["status"], "complete")
            self.assertEqual(probe.calls.count(A), 1)
            self.assertEqual(probe.calls.count(B), 2)
            project = store.result(job)["chains"]["10143"]["report"]
            self.assertEqual(project["deterministic_metrics"]["transactions"], 1)
            self.assertEqual(project["deterministic_metrics"]["events"], 3)
            analysis = store.result(job)["chains"]["10143"]["analysis"]
            facts = analysis["graph"]["facts"]
            self.assertTrue(
                any(edge["relation"] == "successful_top_level_native_value" for edge in facts)
            )
            self.assertEqual(
                sum(edge["relation"] == "erc20_shaped_transfer_log" for edge in facts), 1
            )
            self.assertTrue(all(e["evidence_ref"] in project["evidence_index"] for e in facts))
            self.assertEqual(analysis["graph"]["inferred_relationships"], [])

            self.assertTrue(
                project["deployments"][0]["contracts"][0]["coverage"]["contract_identity"][
                    "bytecode_present"
                ]
            )

    def test_unverified_bytecode_and_invalid_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = JobStore(tmp)
            plan = plan_investigation(request())
            job = store.create(plan)

            def absent(entry, bounds, seconds):
                config = args("--start-block", "1", "--end-block", "3")
                config.address = entry["address"]
                config.verify_contract = True
                return investigate(config, Ledger())

            self.assertEqual(run(store, job, query_fn=absent)["status"], "partial")
            self.assertIsNone(
                store.result(job)["chains"]["10143"]["report"]["deterministic_metrics"]
            )
        with self.assertRaises(QueryError):
            plan_investigation({**request(), "scope": {"recent_blocks": 100000}})

    def test_chain_specific_metrics_and_evidence(self):
        payload = request()
        payload["scope"] = {"recent_blocks": 3}
        first = payload["manifest"]["deployments"][0]
        for chain_id in (1, 8453):
            payload["manifest"]["deployments"].append({**first, "chain_id": chain_id})
        with tempfile.TemporaryDirectory() as tmp:
            store = JobStore(tmp)
            job = store.create(plan_investigation(payload))
            state = run(
                store,
                job,
                query_fn=ContractQuery(),
                resolve_fn=lambda *args: {"start_block": 1, "end_block": 3},
            )
            self.assertEqual(state["status"], "complete")
            results = store.result(job)["chains"]
            for cid, host in (
                ("1", "etherscan.io"),
                ("8453", "basescan.org"),
                ("10143", "testnet.monadscan.com"),
            ):
                report = results[cid]["report"]
                self.assertEqual(report["deterministic_metrics"]["transactions"], 1)
                tx = report["on_chain_evidence"]["transactions"][0]
                self.assertTrue(tx["evidence_ref"].startswith(f"tx:{cid}:"))
                self.assertTrue(
                    report["evidence_index"][tx["evidence_ref"]]["explorer_url"].startswith(
                        f"https://{host}/"
                    )
                )
                if cid != "10143":
                    self.assertIn("value_native", tx)
                    self.assertNotIn("value_mon", tx)

    def test_secondary_receipt_disagreement_suppresses_graph(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = JobStore(tmp)
            job = store.create(plan_investigation(request()))
            ledger = Ledger()
            ledger.close = lambda: None
            with (
                patch.dict(
                    os.environ, {"MONAD_TESTNET_RPC_SECONDARY": "https://secondary.example.org"}
                ),
                patch("corroboration.Client", return_value=ledger),
            ):
                result = run(store, job, query_fn=ContractQuery())
                self.assertEqual(result["status"], "complete")
                chain = store.result(job)["chains"]["10143"]
                self.assertEqual(chain["cross_check"]["status"], "matched_sample")
                self.assertTrue(chain["analysis"]["graph"]["facts"])
                ledger.status = "0x0"
                suspect = store.create(plan_investigation(request()))
                run(store, suspect, query_fn=ContractQuery())
                disputed = store.result(suspect)["chains"]["10143"]
                self.assertEqual(disputed["cross_check"]["status"], "disagreement")
                self.assertFalse(disputed["coverage"]["complete"])
                self.assertIsNone(disputed["analysis"])
                self.assertEqual(
                    corroborate(10143, chain, 1)["reason"], "snapshot_or_budget_unavailable"
                )

    def test_cli_real_loopback_runs_recent_plan_and_reopens_checkpoint(self):
        import json
        import os
        import subprocess
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                result = (
                    "0x6000"
                    if req["method"] == "eth_getCode"
                    else ledger.call(req["method"], req["params"])
                )
                body = json.dumps({"jsonrpc": "2.0", "id": req["id"], "result": result}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        ledger = Ledger()
        with (
            tempfile.TemporaryDirectory() as tmp,
            ThreadingHTTPServer(("127.0.0.1", 0), Handler) as app,
        ):
            thread = threading.Thread(target=app.serve_forever, daemon=True)
            thread.start()
            try:
                payload = request()
                payload["scope"] = {"recent_blocks": 2}
                payload["manifest"]["deployments"][0]["contracts"] = payload["manifest"][
                    "deployments"
                ][0]["contracts"][:1]
                f = Path(tmp) / "input.json"
                f.write_text(json.dumps(payload))
                env = {
                    **os.environ,
                    "MONAD_TESTNET_RPC": f"http://127.0.0.1:{app.server_port}",
                    "MONAD_TESTNET_RPC_SECONDARY": "",
                    "OPENAI_API_KEY": "",
                    "NO_PROXY": "127.0.0.1",
                }
                path = Path(__file__).parents[1] / "skills/chainclue/scripts/v3.py"
                cmd = [sys.executable, str(path), "--store", str(Path(tmp) / "jobs")]
                first = subprocess.run(
                    cmd + ["--input", str(f), "--objective", "review activity"],
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=45,
                )
                self.assertEqual(first.returncode, 0, first.stdout)
                result = json.loads(first.stdout)
                self.assertEqual(result["pinned"]["10143"]["end_block"], 3)
                self.assertEqual(result["conclusions"]["facts"][0]["transactions"], 1)
                previous = len(ledger.calls)
                reopened = subprocess.run(
                    cmd + ["--resume", result["id"]],
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                self.assertEqual(reopened.returncode, 0, reopened.stdout)
                self.assertEqual(json.loads(reopened.stdout), result)
                self.assertEqual(len(ledger.calls), previous)
            finally:
                app.shutdown()
                thread.join()
