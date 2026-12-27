"""Replay overlapping exports made by the real scanner against a synthetic ledger."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(
    0, str(Path(__file__).resolve().parents[1] / "skills/onchain-address-inspector/scripts")
)

from reconcile import reconcile
from test_query import A, B, C, Fake, evidence, q, transaction


def identity(n):
    return f"0x{n:064x}"


class Ledger(Fake):
    rows = [
        (111, B, A, 11),
        (152, B, A, 11),
        (155, A, A, 3),
        (174, C, A, 11),
        (182, A, B, 8),
        (213, A, C, 4),
    ]

    def call(self, m, p):
        if m == "eth_blockNumber":
            return hex(220)
        if m == "eth_getBlockByNumber":
            n = int(p[0], 16)
            return {
                "number": hex(n),
                "hash": identity(n),
                "parentHash": identity(n - 1),
                "timestamp": hex(n),
                "transactions": [
                    {**transaction(n, f, t, v, identity(n + 500)), "blockHash": identity(n)}
                    for height, f, t, v in self.rows
                    if n == height
                ],
            }
        if m == "eth_getTransactionReceipt":
            n = int(p[0], 16) - 500
            return {
                "transactionHash": p[0],
                "blockNumber": hex(n),
                "blockHash": identity(n),
                "status": "0x0" if n == 213 else "0x1",
            }
        return super().call(m, p)


def scan(lo, hi):
    return q.scan(
        q.parser().parse_args(["--address", A, "--start-block", str(lo), "--end-block", str(hi)]),
        Ledger(),
    )


class ReconcileTests(unittest.TestCase):
    def test_overlapping_exports(self):
        a, b = scan(101, 160), scan(151, 220)
        result = reconcile([a, b])
        self.assertEqual(result, reconcile([b, a]))
        self.assertEqual(
            result["totals_wei"],
            {
                "in": "36",
                "out": "11",
                "net": "25",
                "external_in": "33",
                "external_out": "8",
                "self": "3",
            },
        )
        self.assertEqual(result["failed_excluded"], 1)
        self.assertEqual(result["unique_transactions"], 6)
        self.assertEqual(result["duplicates_removed"], 2)
        self.assertEqual(reconcile([a, a, b])["totals_wei"], result["totals_wei"])
        self.assertEqual(reconcile([scan(101, 110)])["totals_wei"]["net"], "0")

    def test_withhold_inconsistent_data(self):
        a = scan(101, 160)

        def withheld(b, reason):
            with self.assertRaises(q.QueryError) as e:
                reconcile([a, b])
            self.assertEqual(e.exception.category, reason)

        b = scan(151, 220)
        b["transactions"].pop(0)
        b["metrics"] = evidence.metrics(b["transactions"], A)
        withheld(b, "transaction_conflict")
        b = scan(161, 220)
        b["coverage"]["block_headers"][0]["parent_hash"] = identity(999)
        withheld(b, "chain_conflict")
        withheld(scan(162, 220), "window_gap")
        b = scan(151, 220)
        b["metrics"]["success"] = 99
        withheld(b, "metric_mismatch")
        b["transactions"][0]["status"] = "unknown"
        withheld(b, "unresolved_receipt")
        b["coverage"]["complete"] = False
        withheld(b, "incomplete_scan")
        b["chain_id"] = 1
        withheld(b, "incompatible_scope")

    def test_cli_conflict_at_155_and_duplicate_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            a, b = [Path(tmp) / name for name in ("a.json", "b.json")]
            a.write_text(json.dumps(scan(101, 160)))
            second = scan(151, 220)
            b.write_text(json.dumps(second))

            def check(code):
                process = subprocess.run(
                    [
                        sys.executable,
                        str(Path(q.__file__).with_name("reconcile.py")),
                        str(a),
                        str(b),
                    ],
                    cwd=tmp,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(process.returncode, code, process.stderr)
                return json.loads(process.stdout)

            self.assertEqual(check(0)["totals_wei"]["net"], "25")
            second["coverage"]["block_headers"][4]["hash"] = identity(404)
            b.write_text(json.dumps(second))
            result = check(2)
            self.assertEqual(result["reason"], "chain_conflict")
            self.assertEqual(result["block"], 155)
            self.assertIsNone(result["totals_wei"])
            b.write_text('{"id":1,"id":2}')
            self.assertEqual(check(2)["reason"], "invalid_response")
