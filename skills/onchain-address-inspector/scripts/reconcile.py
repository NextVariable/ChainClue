"""Reconcile trusted Monad Testnet scan exports locally. Never fetch or attest chain data."""

import argparse
import json
import re
import sys
from pathlib import Path

from chains import CHAINS
from evidence import QueryError, metrics, mon
from project import MAX_INPUT_BYTES, MAX_REPORT_BYTES, load_json
from query import CHAIN_ID, MAX_BLOCKS


def require(condition, reason="invalid_report", block=None):
    if not condition:
        error = QueryError("Totals withheld", reason)
        error.block = block if type(block) is int else None
        raise error


def validate_scan(report, address):
    require(report["schema_version"] == "1.7", "unsupported_report")
    c = report["coverage"]
    require(
        report["address"] == address
        and re.fullmatch("0x[0-9a-f]{40}", address)
        and type(report["chain_id"]) is int
        and report["chain_id"] == CHAIN_ID
        and report["network"] == CHAINS[CHAIN_ID].name
        and c["scope"] == "top-level from/to only",
        "incompatible_scope",
    )
    require(c["chain_consistent"] is True, "chain_conflict")
    require(
        c["complete"] is True
        and c["scan_complete"] is True
        and report["errors"] == []
        and all(
            c[k] == []
            for k in ("failed_blocks", "missing_receipts", "receipt_failures", "data_anomalies")
        ),
        "incomplete_scan",
    )
    bounds = report["requested_range"]["resolved"]
    lo, hi = bounds["start_block"], bounds["end_block"]
    require(
        type(lo) is int
        and type(hi) is int
        and 0 <= lo <= hi < lo + MAX_BLOCKS
        and bounds["inclusive"] is True
    )
    require(
        all(type(n) is int for n in c["successful_blocks"])
        and c["successful_blocks"] == list(range(lo, hi + 1))
        and report["actual_scanned_range"]
        == {
            "start_block": lo,
            "end_block": hi,
            "successful_count": hi - lo + 1,
            "may_have_gaps": False,
        }
        and len(c["block_headers"]) == hi - lo + 1,
        "incomplete_scan",
    )
    require(isinstance(c["block_headers"], list))
    blocks = {}
    for n, h in enumerate(c["block_headers"], lo):
        require(
            type(h["block"]) is int
            and h["block"] == n
            and all(re.fullmatch("0x[0-9a-f]{64}", h[k]) for k in ("hash", "parent_hash"))
        )
        blocks[n] = (h["hash"], h["parent_hash"], {})
    require(isinstance(report["transactions"], list))
    for tx in report["transactions"]:
        n, key, value = tx["block"], tx["hash"], tx["value_wei"]
        require(
            type(n) is int and n in blocks and tx["block_hash"] == blocks[n][0], "chain_conflict", n
        )
        require(
            re.fullmatch("0x[0-9a-f]{64}", key)
            and key not in blocks[n][2]
            and re.fullmatch("0x[0-9a-f]{40}", tx["from"])
            and (tx["to"] is None or re.fullmatch("0x[0-9a-f]{40}", tx["to"]))
            and address in (tx["from"], tx["to"])
            and re.fullmatch("0|[1-9][0-9]{0,77}", value)
            and int(value) < 2**256
            and tx["value_mon"] == mon(int(value))
        )
        require(tx["status"] in ("success", "failed"), "unresolved_receipt")
        blocks[n][2][key] = tx
    require(report["metrics"] == metrics(report["transactions"], address), "metric_mismatch")
    return blocks


def reconcile(reports):
    blocks = {}
    seen = 0
    for i, report in enumerate(reports):
        if not i:
            address = report["address"]
        for n, block in validate_scan(report, address).items():
            previous = blocks.setdefault(n, block)
            require(previous[:2] == block[:2], "chain_conflict", n)
            require(previous[2] == block[2], "transaction_conflict", n)
            seen += len(block[2])
    require(blocks)
    txs = {}
    first, last = min(blocks), max(blocks)
    require(last - first + 1 == len(blocks), "window_gap")
    hashes = set()
    for n in range(first, last + 1):
        block_hash, parent, rows = blocks[n]
        require(
            block_hash not in hashes and (n == first or parent == blocks[n - 1][0]),
            "chain_conflict",
            n,
        )
        hashes.add(block_hash)
        require(txs.keys().isdisjoint(rows), "transaction_conflict", n)
        txs.update(rows)
    values = metrics(txs.values(), address)["native_value_successful_top_level_only"]
    incoming, outgoing = int(values["in_wei"]), int(values["out_wei"])
    internal = sum(
        int(t["value_wei"])
        for t in txs.values()
        if t["from"] == t["to"] and t["status"] == "success"
    )
    return {
        "status": "consistent_exports",
        "chain_id": CHAIN_ID,
        "address": address,
        "scope": "Local consistency only. Reported successful top-level MON, excluding gas. No live chain or receipt recheck.",
        "start_block": first,
        "end_block": last,
        "end_block_hash": blocks[last][0],
        "unique_transactions": len(txs),
        "duplicates_removed": seen - len(txs),
        "failed_excluded": sum(t["status"] == "failed" for t in txs.values()),
        "totals_wei": {
            "in": str(incoming),
            "out": str(outgoing),
            "self": str(internal),
            "external_in": str(incoming - internal),
            "external_out": str(outgoing - internal),
            "net": str(incoming - outgoing),
        },
        "successful_hashes": sorted(k for k, t in txs.items() if t["status"] == "success"),
    }


def read_reports(paths):
    remaining = MAX_INPUT_BYTES
    for path in paths:
        report, raw = load_json(path, min(remaining, MAX_REPORT_BYTES))
        remaining -= len(raw)
        yield report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reports", type=Path, nargs="+")
    args = parser.parse_args()
    try:
        print(json.dumps(reconcile(read_reports(args.reports)), indent=2))
        return 0
    except (
        QueryError,
        ValueError,
        OSError,
        KeyError,
        TypeError,
        AttributeError,
        RecursionError,
    ) as error:
        print(
            json.dumps(
                {
                    "status": "withheld",
                    "reason": getattr(error, "category", "invalid_report"),
                    "block": getattr(error, "block", None),
                    "totals_wei": None,
                }
            )
        )
        return 2


if __name__ == "__main__":
    sys.exit(main())
