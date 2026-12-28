"""Independently check saved output without importing the scanner or its metrics."""

import argparse
import collections
import datetime as dt
import decimal
import hashlib
import json
from pathlib import Path

TOKEN_TOPICS = {
    "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef": "Transfer",
    "0x8c5be1e5ebec7d5bd14f71427d1e84f3dd0314c0f7b2291e5b200ac8c7c3b925": "Approval",
}


def verify_event(row):
    """Recompute the displayed token fields from the log, including zero transfers."""
    raw = row["raw_log"]
    topics = [topic.lower() for topic in raw["topics"]]
    assert raw["removed"] is False
    assert row["contract"] == raw["address"].lower()
    assert row["transaction_hash"] == raw["transactionHash"].lower()
    assert row["log_index"] == int(raw["logIndex"], 16)
    assert row["transaction_index"] == int(raw["transactionIndex"], 16)
    assert row["topics"] == topics and row["data"] == raw["data"].lower()
    token = row["token"]
    if (
        len(topics) != 3
        or topics[0] not in TOKEN_TOPICS
        or len(raw["data"]) != 66
        or any(not t.startswith("0x" + "0" * 24) for t in topics[1:])
    ):
        assert token is None
        return
    kind = TOKEN_TOPICS[topics[0]]
    assert token and token["kind"] == kind
    fields = ("from", "to") if kind == "Transfer" else ("owner", "spender")
    for field, topic in zip(fields, topics[1:]):
        assert token[field] == "0x" + topic[-40:]
    amount = int(raw["data"], 16)
    assert token["amount_raw"] == str(amount)
    d = token["decimals"]
    if d is None:
        assert token["amount_display"] is None
        assert token.get("decimals_at_block") is None
    else:
        assert type(d) is int and 0 <= d <= 255
        if "decimals_at_block" in token:
            assert token["decimals_at_block"] == row["block"]
        with decimal.localcontext() as context:
            context.prec = 350
            expected = decimal.Decimal(amount).scaleb(-d)
            assert token["amount_display"] == format(expected, f".{d}f")


def verify_streams(coverage):
    if coverage["complete"]:
        # A checkpoint warning affects resume, not evidence already observed.
        assert all(g["reason"] == "history_state_persist_failed" for g in coverage.get("gaps", []))
    for name in ("transactions", "events", "receipts"):
        stream = coverage[name]
        if coverage["complete"]:
            assert stream["complete"]
        if stream["complete"]:
            assert not stream.get("gaps")


def sha256_json(value):
    return hashlib.sha256(
        json.dumps(
            value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()


def verify_references(report):
    catalog = report["evidence_index"]
    evidence = report["on_chain_evidence"]
    failed = {tx["hash"] for tx in evidence["transactions"] if tx["status"] == "failed"}
    assert failed.isdisjoint(e["transaction_hash"] for e in evidence["events"]), (
        "A failed transaction cannot emit a confirmed event"
    )
    seen = set()
    for group, raw_key in (
        ("transactions", "raw_transaction"),
        ("events", "raw_log"),
        ("unverified_logs", "raw_log"),
    ):
        for position, row in enumerate(report["on_chain_evidence"].get(group, [])):
            ref = row["evidence_ref"]
            assert ref not in seen
            seen.add(ref)
            entry = catalog[ref]
            assert entry["pointer"] == f"/on_chain_evidence/{group}/{position}"
            raw = row[raw_key]
            assert entry["raw_sha256"] == (sha256_json(raw) if raw is not None else None)
            receipt = row.get("receipt_evidence")
            assert entry["receipt_sha256"] == (sha256_json(receipt) if receipt else None)
            if group == "unverified_logs":
                continue
            assert row["block_hash"] == raw["blockHash"].lower()
            assert row["block"] == int(raw["blockNumber"], 16)
            if group == "transactions":
                tx_hash, status = row["hash"], row["status"]
                assert tx_hash == raw["hash"].lower()
                assert row["from"] == raw["from"].lower()
                assert row["to"] == (raw["to"].lower() if raw["to"] else None)
                assert row["value_wei"] == str(int(raw["value"], 16))
            else:
                tx_hash, status = row["transaction_hash"], "success"
                verify_event(row)
            if status == "unknown":
                assert receipt is None and not report["coverage"]["complete"]
                continue
            assert receipt and int(receipt["status"], 16) == {"success": 1, "failed": 0}[status]
            assert receipt["transactionHash"].lower() == tx_hash
            assert receipt["blockHash"].lower() == row["block_hash"]
            assert int(receipt["blockNumber"], 16) == row["block"]
    assert seen == set(catalog)
    calculation = report["calculation"]
    for group, key in (("transactions", "transaction_refs"), ("events", "event_refs")):
        refs = calculation[key]
        assert len(refs) == len(set(refs))
        expected = {row["evidence_ref"] for row in evidence[group]}
        if "perimeter" in calculation or report["coverage"]["complete"]:
            assert set(refs) == expected
        else:
            assert set(refs) <= expected


def verify_project(result):
    report = result["report"]
    assert result["coverage"] == report["coverage"]
    if result["coverage"]["complete"]:
        assert not result["coverage"]["gaps"] and not result.get("errors")
    verify_references(report)
    stats = report["deterministic_metrics"]
    evidence = report["on_chain_evidence"]
    txs, events = evidence["transactions"], evidence["events"]
    if stats is None:
        assert not txs and not events and not result["coverage"]["complete"]
        return {"schema_version": result["schema_version"], "complete": False}
    perimeter = set(report["calculation"]["perimeter"])
    contracts = {c["address"]: c for d in report["deployments"] for c in d["contracts"]}
    assert perimeter == {
        address for address, c in contracts.items() if c["attribution"]["status"] == "confirmed"
    }
    for addr in perimeter:
        member = contracts[addr]
        if result["coverage"]["complete"]:
            assert member["included"] and member["coverage"]["complete"]
        if member["included"]:
            verify_streams(member["coverage"])

    def active(t, endpoint):
        addr = t[endpoint]
        if addr not in perimeter:
            return False
        c = contracts[addr]
        return (c["deployment_block"] is None or t["block"] >= c["deployment_block"]) and (
            c["deployed_at"] is None
            or dt.datetime.fromisoformat(t["timestamp"])
            >= dt.datetime.fromisoformat(c["deployed_at"])
        )

    assert stats["transactions"] == len({row["hash"] for row in txs}) == len(txs)
    assert (
        stats["events"] == len({(row["block"], row["log_index"]) for row in events}) == len(events)
    )
    assert all(
        stats["status"][status] == sum(t["status"] == status for t in txs)
        for status in ("success", "failed", "unknown")
    )
    callers = collections.Counter(
        t["raw_transaction"]["from"].lower() for t in txs if active(t, "to")
    )
    denominator = sum(callers.values())
    assert stats["direct_initiators"] == [
        {"address": address, "count": count, "denominator": denominator}
        for address, count in sorted(callers.items(), key=lambda pair: (-pair[1], pair[0]))
    ], "Direct initiator counts or denominators differ from transaction evidence"
    for direction, match in (
        ("in", lambda a, b: not a and b),
        ("out", lambda a, b: a and not b),
        ("internal", lambda a, b: a and b),
    ):
        value = sum(
            int(t["raw_transaction"]["value"], 16)
            for t in txs
            if t["status"] == "success" and match(active(t, "from"), active(t, "to"))
        )
        assert stats["successful_native_value_wei"][direction] == str(value)
    assert all(
        stats["token_event_counts"][kind]
        == sum(bool(e["token"]) and e["token"]["kind"] == kind for e in events)
        for kind in ("Transfer", "Approval")
    )
    return {
        "schema_version": result["schema_version"],
        "transactions": len(txs),
        "events": len(events),
        "complete": result["coverage"]["complete"],
    }


def verify_investigation(result):
    report = result["report"]
    assert result["coverage"] == report["coverage"]
    verify_streams(result["coverage"])
    evidence = report["on_chain_evidence"]
    if result["coverage"]["complete"]:
        assert evidence["snapshot_checked"] and not result.get("errors")
    computed = report["deterministic_metrics"]
    if "evidence_index" in report:
        verify_references(report)
    txs = evidence["transactions"]
    events = evidence["events"]
    if not evidence["snapshot_checked"]:
        assert computed["transactions"] is None and computed["token_event_counts"] is None
        return {"schema_version": "2.0", "snapshot_checked": False}
    totals = computed["transactions"]
    if totals is not None:
        assert len({t["hash"] for t in txs}) == len(txs) == totals["direct_transactions"]
        assert all(
            totals[s] == len([t for t in txs if t["status"] == s])
            for s in ("success", "failed", "unknown")
        )
        target = report["target"]
        for direction, field in (("in", "to"), ("out", "from")):
            value = sum(
                int(t["raw_transaction"]["value"], 16)
                for t in txs
                if t[field] == target and t["status"] == "success"
            )
            assert totals["native_value_successful_top_level_only"][direction + "_wei"] == str(
                value
            )
        dates = {row["date"]: row for row in computed["daily_utc"]}
        daily = collections.Counter(t["timestamp"][:10] for t in txs)
        assert all(dates[day]["direct_transactions"] == count for day, count in daily.items())
        assert sum(row["direct_transactions"] or 0 for row in dates.values()) == len(txs)
    assert len({(e["block_hash"], e["log_index"]) for e in events}) == len(events)
    tokens = [e for e in events if e["token"]]
    if "evidence_index" not in report:
        for event in tokens:
            verify_event(event)
    if computed["token_event_counts"] is not None:
        assert all(
            computed["token_event_counts"][k] == sum(t["token"]["kind"] == k for t in tokens)
            for k in ("Transfer", "Approval")
        )
    return {
        "schema_version": "2.0",
        "transactions": len(txs),
        "events": len(events),
        "token_events": len(tokens),
        "complete": result["coverage"]["complete"],
    }


def verify(path):
    if not __debug__:
        raise RuntimeError("Evidence verification requires Python assertions. Run without -O.")
    result = json.loads(path.read_text())
    if result.get("schema_version") == "investigation-3":
        chains = {}
        for key, chain in result["chains"].items():
            chains[key] = verify_project(chain)
            analysis = chain.get("analysis")
            if not analysis:
                continue
            graph = analysis["graph"]
            catalog = chain["report"]["evidence_index"]
            for edge in graph["facts"]:
                assert edge["from"] in graph["nodes"] and edge["to"] in graph["nodes"]
                assert edge["evidence_ref"] in catalog
            for candidate in analysis["investigation_candidates"]:
                assert all(ref in catalog for ref in candidate["evidence_refs"])
        conclusions = result.get("conclusions", {})
        if result["complete"]:
            assert chains and all(c["complete"] for c in chains.values())
            assert not result.get("issues") and not conclusions.get("evidence_gaps")
            if "pinned" in result:
                assert result["pinned"].keys() == chains.keys()
        for fact in conclusions.get("facts", []):
            key = str(fact["chain_id"])
            summary = chains[key]
            assert fact["coverage_complete"] == summary["complete"]
            if "counts_are_observed_sample" in fact:
                assert fact["counts_are_observed_sample"] is (not summary["complete"])
            if summary["complete"] and "stream_complete" in fact:
                assert all(
                    fact["stream_complete"][k] for k in ("transactions", "events", "receipts")
                )
            calculation = result["chains"][key]["report"]["calculation"]
            assert fact["proof"] == calculation["transaction_refs"] + calculation["event_refs"]
            for group in ("transactions", "events"):
                count = summary[group]
                if count == 0 and not summary["complete"] and "stream_complete" not in fact:
                    # Older partial reports did not distinguish empty streams.
                    assert fact[group] in (None, 0)
                elif count == 0 and not fact.get("stream_complete", {}).get(group, True):
                    assert fact[group] is None
                else:
                    assert fact[group] == count
        return {
            "schema_version": "investigation-3",
            "complete": result["complete"],
            "chains": chains,
        }
    if result.get("schema_version") == "project-2.1":
        return verify_project(result)
    if result.get("schema_version") == "2.0":
        return verify_investigation(result)
    txs = result["transactions"]
    metrics = result["metrics"]
    if metrics is None:
        assert not result["coverage"]["complete"]
        return {"file": path.name, "complete": False, "metrics": None, "records": len(txs)}
    address = result["address"]
    assert len({tx["hash"] for tx in txs}) == len(txs)
    assert metrics["direct_transactions"] == len(txs)
    status_counts = collections.Counter(tx["status"] for tx in txs)
    for status in ("success", "failed", "unknown"):
        assert metrics[status] == status_counts[status]
    sums = {}
    with decimal.localcontext() as context:
        context.prec = 120
        for direction, field in (("in", "to"), ("out", "from")):
            amount = sum(
                int(tx["value_wei"])
                for tx in txs
                if tx[field] == address and tx["status"] == "success"
            )
            values = metrics["native_value_successful_top_level_only"]
            assert values[direction + "_wei"] == str(amount)
            assert values[direction + "_mon"] == format(
                decimal.Decimal(amount) / decimal.Decimal(10**18), ".18f"
            )
            sums[direction + "_wei"] = str(amount)
    incoming = [tx for tx in txs if tx["to"] == address]
    callers = collections.Counter(tx["from"] for tx in incoming)
    assert metrics["direct_to_transactions"] == len(incoming)
    assert metrics["distinct_direct_initiators"] == len(callers)
    assert [(rank["address"], rank["count"]) for rank in metrics["caller_ranking"]] == sorted(
        callers.items(), key=lambda item: (-item[1], item[0])
    )
    for rank in metrics["caller_ranking"]:
        assert rank["share_numerator"] == callers[rank["address"]]
        assert rank["share_denominator"] == len(incoming)
    assert metrics["repeated_direct_initiators"] == sum(count >= 2 for count in callers.values())
    assert metrics["distinct_counterparties"] == len(
        {peer for tx in txs for peer in (tx["from"], tx["to"]) if peer and peer != address}
    )
    assert metrics["direct_to_with_input_data"]["transactions"] == sum(
        tx["has_input_data"] is True for tx in incoming
    )
    assert metrics["direct_to_without_input_data"] == sum(
        tx["has_input_data"] is False for tx in incoming
    )
    assert metrics["direct_to_unknown_input_data"] == sum(
        tx["has_input_data"] is None for tx in incoming
    )
    coverage = result["coverage"]
    if coverage["complete"]:
        assert result["chain_id"] == 10143
        assert coverage["scan_complete"] and coverage["chain_consistent"]
        assert not any(
            coverage[key] for key in ("failed_blocks", "missing_receipts", "data_anomalies")
        )
        assert not result["errors"] and status_counts["unknown"] == 0
        bounds = result["requested_range"]["resolved"]
        assert coverage["successful_blocks"] == list(
            range(bounds["start_block"], bounds["end_block"] + 1)
        )
    return {
        "file": path.name,
        "complete": coverage["complete"],
        "records": len(txs),
        "status": dict(status_counts),
        "successful_value": sums,
        "elapsed_seconds": result["elapsed_seconds"],
        "performance": result.get("performance"),
        "verification": "Output ledger recomputation; not an independent node or consensus proof.",
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path)
    print(json.dumps(verify(parser.parse_args().file), ensure_ascii=False, indent=2))
