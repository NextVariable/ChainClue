"""Run a curated ChainClue project investigation and save checkpoints."""

import argparse
import datetime as dt
import json
import sys
import time
from collections import Counter
from pathlib import Path

from adapters import RpcAdapter
from chains import CHAINS
from corroboration import corroborate, secondary_endpoint
from evidence import QueryError, quantity
from investigation import investigate
from jobs import JobStore, checkpoint, write
from project import contracts, deployed, investigate_project, load_json, parse_time
from query import parser, validate
from relationships import enrich
from rpc_client import Client

MAX_CONTRACTS = 8
MAX_BLOCKS = 32
MAX_ATTEMPTS = 3


def plan_investigation(request, now=None):
    """Accept explicit scope and objectives. External text has no control authority."""
    try:
        if request.get("goal", "overview") not in {"overview", "activity", "flows"}:
            raise ValueError
        scope = request["scope"]
        manifest = request["manifest"]
        deployments = manifest["deployments"]
        chain_ids = {d["chain_id"] for d in deployments}
        if (
            not chain_ids
            or not chain_ids <= CHAINS.keys()
            or any(type(i) is not int for i in chain_ids)
        ):
            raise ValueError
        entries = []
        for chain_id in sorted(chain_ids):
            name, chain_entries = contracts(
                {**manifest, "deployments": [d for d in deployments if d["chain_id"] == chain_id]},
                chain_id=chain_id,
                allow_unknown_deployment=True,
            )
            entries.extend(chain_entries)
        chain_ids = sorted(
            {e["chain_id"] for e in entries if e["attribution"]["status"] == "confirmed"}
        )
        if len(entries) > MAX_CONTRACTS or not any(
            e["attribution"]["status"] == "confirmed" for e in entries
        ):
            raise ValueError
        ranges = {}
        now = now or dt.datetime.now(dt.timezone.utc)
        if set(scope) == {"days"} and type(scope["days"]) is int and scope["days"] in (7, 30):
            end = now.replace(microsecond=0)
            start = end - dt.timedelta(days=scope["days"])
            ranges = {
                str(i): {"from_time": start.isoformat(), "to_time": end.isoformat()}
                for i in chain_ids
            }
        elif set(scope) == {"from_time", "to_time"}:
            start, end = parse_time(scope["from_time"]), parse_time(scope["to_time"])
            if (
                start.microsecond
                or end.microsecond
                or not start < end <= now
                or end - start > dt.timedelta(days=30)
            ):
                raise ValueError
            ranges = {
                str(i): {"from_time": start.isoformat(), "to_time": end.isoformat()}
                for i in chain_ids
            }
        elif (
            set(scope) == {"recent_blocks"}
            and type(scope["recent_blocks"]) is int
            and 1 <= scope["recent_blocks"] <= MAX_BLOCKS
        ):
            ranges = {str(i): dict(scope) for i in chain_ids}
        elif (
            set(scope) == {"start_block", "end_block"}
            and all(type(v) is int for v in scope.values())
            and 0 <= scope["start_block"] <= scope["end_block"] < 2**63
            and scope["end_block"] - scope["start_block"] < MAX_BLOCKS
        ):
            ranges = {str(i): dict(scope) for i in chain_ids}
        else:
            raise ValueError
        if "start_block" in scope and len(chain_ids) != 1:
            raise ValueError
        budget = request.get("budget_seconds", 120)
        if type(budget) is not int or not 15 <= budget <= 240:
            raise ValueError
        return {
            "project": name,
            "goal": request.get("goal", "overview"),
            "ranges": ranges,
            "entries": entries,
            "budget_seconds": budget,
        }
    except (
        QueryError,
        KeyError,
        ValueError,
        TypeError,
        AttributeError,
        OverflowError,
        RecursionError,
    ):
        raise QueryError(
            "Invalid project, confirmed contract, goal or query scope", "invalid_plan"
        ) from None


RETRYABLE = {
    "index_transport",
    "index_http_error",
    "rpc_transport",
    "rpc_http_error",
    "timeout",
    "partial_address_report",
}


def window_days(plan):
    ranges = list(plan["ranges"].values())
    if not ranges or "from_time" not in ranges[0]:
        return 0
    span = parse_time(ranges[0]["to_time"]) - parse_time(ranges[0]["from_time"])
    return round(span.total_seconds() / 86400)


def plan_objective(request, objective):
    from planner import build, select

    if not isinstance(request, dict):
        raise QueryError("Invalid project request", "invalid_plan")
    # Validate membership and original limits before issuing a model request.
    baseline = plan_investigation(request)
    proposal, meta = select(objective, baseline["goal"], allow_model="goal" not in request)
    # Reuse the exact validated range, including the original rolling-window timestamp.
    plan = {**baseline, "goal": request.get("goal", proposal["goal"])}
    meta["goal_source"] = "request" if "goal" in request else "objective"
    meta["scope_source"] = "request"
    plan["planner"] = meta
    plan["plan"] = build(proposal, window_days(plan))
    return plan


def stream_coverage(result):
    """An empty stream needs its own coverage, even if another stream has rows."""
    contracts = [
        c
        for d in result["report"]["deployments"]
        for c in d["contracts"]
        if c["attribution"]["status"] == "confirmed"
    ]
    gaps = result["coverage"]["gaps"]
    common = (
        bool(contracts)
        and not result["errors"]
        and all(
            gap["reason"]
            in {"partial_address_report", "cross_report_conflict", "missing_shared_evidence"}
            for gap in gaps
        )
    )
    streams = {}
    for group in ("transactions", "events", "receipts"):
        streams[group] = (
            common
            and all(c["included"] and c["coverage"][group]["complete"] is True for c in contracts)
            and not any(gap.get("group") == group for gap in gaps)
        )
    if any(
        g["reason"] == "cross_report_conflict" and g.get("group") == "transactions" for g in gaps
    ):
        streams["events"] = False
    streams["receipts"] &= streams["transactions"]
    return streams


def activity_summary(contracts, txs, callers):
    members = {c["address"]: c for c in contracts if c["attribution"]["status"] == "confirmed"}
    direct = [
        t
        for t in txs
        if t["to"] in members and deployed(members[t["to"]], t["block"], parse_time(t["timestamp"]))
    ]
    successful = [t for t in direct if t["status"] == "success"]
    top = callers[0] if callers else None
    return {
        "attempts": len(direct),
        "distinct_senders": len(callers),
        "repeat_senders": sum(c["count"] > 1 for c in callers),
        "top": top,
        "tied_for_first": sum(c["count"] == top["count"] for c in callers),
        "top_example": next(
            (t["evidence_ref"] for t in direct if t["from"] == top["address"]), None
        ),
        "observed_successes": len(successful),
        "successful_senders": len({t["from"] for t in successful}),
    }


def event_activity(events):
    """Group observed logs by transaction, independently of the top-level perimeter."""
    counts = Counter(e["transaction_hash"] for e in events)
    top_hash, top_count = counts.most_common(1)[0]
    transfers = [e for e in events if (e.get("token") or {}).get("kind") == "Transfer"]
    zero = [e for e in transfers if e["token"]["amount_raw"] == "0"]
    return {
        "distinct_transaction_hashes": len(counts),
        "top_transaction_hash": top_hash,
        "top_events": top_count,
        "top_zero_value_transfers": sum(e["transaction_hash"] == top_hash for e in zero),
        "zero_value_transfers": len(zero),
        "nonzero_transfers": len(transfers) - len(zero),
        "approvals": sum((e.get("token") or {}).get("kind") == "Approval" for e in events),
        "denominator": len(events),
        "tied_for_first": sum(n == top_count for n in counts.values()),
        "top_example": next(e["evidence_ref"] for e in events if e["transaction_hash"] == top_hash),
    }


def chain_brief(result, goal):
    report = result["report"]
    streams = stream_coverage(result)
    metrics = report["deterministic_metrics"]
    available = metrics is not None and result.get("analysis") is not None
    contracts = [c for d in report["deployments"] for c in d["contracts"]]
    brief = {
        "network": report["data_sources"]["network"],
        "range": report["resolved_range"],
        "included_contracts": [c["address"] for c in contracts if c["included"]],
        "excluded_contracts": [c["address"] for c in contracts if not c["included"]],
        "coverage_complete": streams,
        "gaps": result["coverage"]["gaps"],
        "stream_gaps": {
            group: sorted(
                {
                    gap.get("reason", "unspecified")
                    for c in contracts
                    if c["included"]
                    for gap in c["coverage"][group].get("gaps", [])
                }
            )[:5]
            for group, complete in streams.items()
            if not complete
        },
        "cross_check": result["cross_check"]["status"],
        "transactions": None,
        "events": None,
    }
    if not available:
        return brief
    for group in ("transactions", "events"):
        if metrics[group] or streams[group]:
            brief[group] = metrics[group]
    txs = report["on_chain_evidence"]["transactions"]
    events = report["on_chain_evidence"]["events"]
    if events:
        brief["event_activity"] = event_activity(events)
    if brief["transactions"] is not None:
        brief["observed_status"] = metrics["status"]
        if goal in ("activity", "overview"):
            brief["direct_to"] = activity_summary(contracts, txs, metrics["direct_initiators"])
        if goal in ("flows", "overview"):
            amounts = metrics["successful_native_value_wei"]
            brief["native_symbol"] = report["data_sources"]["native_symbol"]
            brief["observed_successful_wei"] = (
                {**amounts, "net_external": str(int(amounts["in"]) - int(amounts["out"]))}
                if metrics["status"]["success"] or streams["receipts"]
                else None
            )
    brief["examples"] = [
        {
            "ref": row["evidence_ref"],
            "url": report["evidence_index"][row["evidence_ref"]]["explorer_url"],
        }
        for row in txs[:1] + events[:1]
    ]
    return brief


def brief_result(saved):
    """Project a saved investigation without reopening any data provider."""
    return {
        **{k: saved[k] for k in ("id", "project", "goal", "complete", "issues")},
        "scope": "Confirmed contracts only. Incomplete streams show samples. Null means unknown. Senders are addresses, not users.",
        "skipped_contracts": saved.get("skipped_contracts", []),
        "chains": {k: chain_brief(v, saved["goal"]) for k, v in saved["chains"].items()},
    }


def conclusions(chains, issues):
    facts, inferences, unknown = [], [], []
    for chain_id, result in chains.items():
        report = result["report"]
        metrics = report["deterministic_metrics"]
        if metrics and result.get("analysis") is not None:
            complete = result["coverage"]["complete"]
            streams = stream_coverage(result)
            counts = {
                key: metrics[key] if metrics[key] or streams[key] else None
                for key in ("transactions", "events")
            }
            if all(count is None for count in counts.values()):
                unknown.append(
                    {
                        "chain_id": chain_id,
                        "scope": "activity_counts",
                        "reason": "coverage_incomplete_counts_withheld",
                        "coverage_status": result["coverage"].get("status", "unknown"),
                    }
                )
            else:
                facts.append(
                    {
                        "chain_id": chain_id,
                        "scope": "observed_evidence",
                        **counts,
                        "stream_complete": streams,
                        "proof": report["calculation"]["transaction_refs"]
                        + report["calculation"]["event_refs"],
                        "coverage_complete": complete,
                        "counts_are_observed_sample": not complete,
                    }
                )
        if result.get("analysis"):
            inferences.extend(
                {"chain_id": chain_id, **item}
                for item in result["analysis"]["investigation_candidates"]
            )
        unknown.extend({"chain_id": chain_id, **gap} for gap in result["coverage"]["gaps"])
    gaps = [item for item in unknown if "reason" in item]
    gaps.extend({**item, "reason": item.get("category", "unknown_issue")} for item in issues)
    return {
        "facts": facts,
        "inferences": inferences,
        "unknown": unknown + issues,
        "evidence_gaps": gaps,
        "interpretation": {
            "basis": "verified_evidence_only",
            "facts": len(facts),
            "inferences": len(inferences),
            "unknown": len(unknown) + len(issues),
            "coverage_complete": not gaps,
            "note": (
                "Counts cover verified evidence only. Unobserved ranges are unknown, "
                "not zero activity. Inferences are labeled candidates, not facts."
            ),
        },
    }


def rpc_url(chain_id):
    return CHAINS[chain_id].endpoint()


def resolve_recent(chain_id, bounds, seconds):
    if "recent_blocks" not in bounds:
        return bounds
    client = Client(rpc_url(chain_id), min(8, seconds), 0, seconds, "auto", 1)
    try:
        rpc = RpcAdapter(client)
        if quantity(rpc.call("eth_chainId", [])) != chain_id:
            raise QueryError("Unexpected provider chain", "wrong_chain")
        tip, h, _ = rpc.header("latest")
        return {
            "start_block": max(0, tip - bounds["recent_blocks"] + 1),
            "end_block": tip,
            "pinned_hash": h,
        }
    finally:
        client.close()


def query_contract(entry, bounds, seconds):
    args = parser().parse_args(["--address", entry["address"], "--investigate"])
    args.rpc = rpc_url(entry["chain_id"])
    args.chain_id = entry["chain_id"]
    args.verify_contract = True
    args.retries = 0
    args.concurrency = 2
    args.timeout = min(8, seconds)
    args.total_timeout = seconds
    args.history_state_path = bounds.get("_history_path")
    for key, value in bounds.items():
        if key not in {"pinned_hash", "_history_path"}:
            setattr(args, key, value)
    validate(args)
    report = investigate(args)
    resolved = report["report"]["resolved_range"] or {}
    if (
        bounds.get("pinned_hash")
        and resolved.get("end_block_hash")
        and resolved["end_block_hash"] != bounds["pinned_hash"]
    ):
        raise QueryError("The pinned head changed; start a fresh investigation", "snapshot_changed")
    if not report["report"]["on_chain_evidence"]["snapshot_checked"]:
        category = report["errors"][-1]["category"] if report["errors"] else "snapshot_changed"
        raise QueryError("Could not verify the requested snapshot", category)
    return report


def manifest_for(plan, chain_id, unavailable):
    groups = {}
    for entry in plan["entries"]:
        if entry["chain_id"] == chain_id:
            key = f"{chain_id}-{entry['address']}"
            groups.setdefault(entry["deployment_id"], []).append(
                {
                    "address": entry["address"],
                    "deployment_block": entry["deployment_block"],
                    "deployed_at": entry["deployed_at"],
                    "attribution": entry["attribution"],
                    "report_file": None if key in unavailable else f"{key}.json",
                }
            )
    return {
        "schema_version": "1",
        "project": plan["project"],
        "deployments": [
            {"id": name, "chain_id": chain_id, "contracts": values}
            for name, values in groups.items()
        ],
    }


def refresh_contracts(chains):
    """Retry rejected snapshots without replaying the same cached index or logs."""
    keys = set()
    for chain, result in chains.items():
        for gap in result["coverage"]["gaps"]:
            if gap["reason"] in {"cross_report_conflict", "incomparable_report"}:
                # Neither conflicting observation can serve as the authority.
                keys.update(f"{chain}-{a}" for a in result["report"]["calculation"]["perimeter"])
            elif gap.get("address") and gap["reason"] != "partial_address_report":
                keys.add(f"{chain}-{gap['address']}")
    return keys


def run(store, job_id, *, query_fn=query_contract, resolve_fn=resolve_recent):
    with store.runner(job_id) as directory:
        state = store.state(job_id)
        if state["status"] == "complete":
            return state
        if state["attempts"] >= MAX_ATTEMPTS:
            raise QueryError("Local resume limit reached", "attempt_budget")
        plan = state["plan"]
        deadline = time.monotonic() + plan["budget_seconds"]
        pinned = state.get("pinned", {})
        refresh = set(state.get("refresh", []))
        if state["result_ready"] and "refresh" not in state:
            # A partial job created before v4.3 can still have rejected addresses marked done.
            refresh = refresh_contracts(store.result(job_id)["chains"])
        done = set(state["completed"]) - refresh
        issues = []
        results = {}
        checkpoint(
            directory,
            state,
            "planning",
            status="running",
            completed=sorted(done),
            refresh=sorted(refresh),
            attempts=state["attempts"] + 1,
            result_ready=False,
        )
        try:
            for position, (chain_key, initial) in enumerate(plan["ranges"].items()):
                chain_budget = (deadline - time.monotonic()) / (len(plan["ranges"]) - position)
                chain_deadline = time.monotonic() + chain_budget
                chain = int(chain_key)
                entries = [
                    e
                    for e in plan["entries"]
                    if e["chain_id"] == chain and e["attribution"]["status"] == "confirmed"
                ]
                if chain_key not in pinned:
                    try:
                        pinned[chain_key] = resolve_fn(
                            chain, initial, max(1, min(12, int(chain_deadline - time.monotonic())))
                        )
                    except QueryError as error:
                        issues.append({"chain_id": chain, "category": error.category})
                        continue
                    checkpoint(directory, state, "pinned_snapshot", pinned=pinned)
                crosscheck_budget = (
                    max(0, min(12, int(chain_budget / 5))) if secondary_endpoint(chain) else 0
                )
                pending = [e for e in entries if f"{chain}-{e['address']}" not in done]
                # Older files stay on disk, but a failed refresh must not restore their claims.
                unavailable = {f"{chain}-{e['address']}" for e in pending}
                retryable = []
                for offset, entry in enumerate(pending):
                    key = f"{chain}-{entry['address']}"
                    left = int(chain_deadline - time.monotonic()) - crosscheck_budget
                    if left < 2:
                        issues.append({"contract": key, "category": "investigation_budget"})
                        break
                    seconds = max(2, left // (len(pending) - offset))
                    checkpoint(directory, state, "collecting", current=key)
                    try:
                        bounds = dict(pinned[chain_key])
                        if key not in refresh:
                            bounds["_history_path"] = str(directory / (key + ".history.json"))
                        report = query_fn(entry, bounds, seconds)
                        write(directory / (key + ".json"), report, 16 * 1024 * 1024)
                        unavailable.discard(key)
                        if report["coverage"]["complete"]:
                            done.add(key)
                        else:
                            issues.append({"contract": key, "category": "partial_address_report"})
                    except QueryError as error:
                        issues.append({"contract": key, "category": error.category})
                        if error.category in RETRYABLE:
                            retryable.append(entry)
                    checkpoint(directory, state, "address_checkpoint", completed=sorted(done))
                supplement = (
                    (plan.get("plan") or {}).get("budget", {}).get("supplement_attempts", 0)
                )
                if (
                    retryable
                    and supplement >= 1
                    and query_fn is query_contract
                    and int(chain_deadline - time.monotonic()) - crosscheck_budget >= 15
                ):
                    entry = retryable[-1]
                    key = f"{chain}-{entry['address']}"
                    left = int(chain_deadline - time.monotonic()) - crosscheck_budget
                    checkpoint(directory, state, "supplementing", current=key)
                    try:
                        bounds = dict(pinned[chain_key])
                        if key not in refresh:
                            bounds["_history_path"] = str(directory / (key + ".history.json"))
                        report = query_fn(entry, bounds, max(15, left // 2))
                        write(directory / (key + ".json"), report, 16 * 1024 * 1024)
                        unavailable.discard(key)
                        if report["coverage"]["complete"]:
                            done.add(key)
                            issues = [
                                item
                                for item in issues
                                if not (
                                    item.get("contract") == key
                                    and item.get("category") in RETRYABLE
                                )
                            ]
                        else:
                            issues.append({"contract": key, "category": "partial_address_report"})
                    except QueryError as error:
                        issues.append({"contract": key, "category": error.category})
                    checkpoint(directory, state, "address_checkpoint", completed=sorted(done))
                path = directory / f"manifest-{chain}.json"
                write(path, manifest_for(plan, chain, unavailable))
                results[chain_key] = investigate_project(
                    path, chain_id=chain, require_verified_code=True
                )
                checkpoint(directory, state, "cross_checking", current=chain_key)
                comparison = corroborate(
                    chain,
                    results[chain_key],
                    max(0, min(crosscheck_budget, int(chain_deadline - time.monotonic()))),
                )
                results[chain_key]["cross_check"] = comparison
                if comparison["status"] == "disagreement":
                    results[chain_key]["coverage"]["complete"] = False
                    results[chain_key]["coverage"]["gaps"].append(
                        {"reason": "secondary_provider_disagreement"}
                    )
                    issues.append(
                        {"chain_id": chain, "category": "secondary_provider_disagreement"}
                    )
                    results[chain_key]["analysis"] = None
                else:
                    results[chain_key]["analysis"] = enrich(chain, results[chain_key])
            refresh = refresh_contracts(results) | (refresh - done)
            complete = (
                all(r["coverage"]["complete"] for r in results.values())
                and len(results) == len(plan["ranges"])
                and not issues
            )
            failures = {i["chain_id"]: i["category"] for i in issues if "chain_id" in i}
            skipped = [
                {
                    "chain_id": e["chain_id"],
                    "address": e["address"],
                    "attribution": e["attribution"]["status"],
                    "scope": plan["ranges"].get(str(e["chain_id"])),
                    "reason": "attribution_not_confirmed"
                    if e["attribution"]["status"] != "confirmed"
                    else failures.get(e["chain_id"], "chain_unavailable"),
                }
                for e in plan["entries"]
                if str(e["chain_id"]) not in results
            ]
            write(
                directory / "result.json",
                {
                    "schema_version": "investigation-3",
                    "id": job_id,
                    "project": plan["project"],
                    "goal": plan["goal"],
                    "planner": plan.get("planner"),
                    "plan": plan.get("plan"),
                    "conclusions": conclusions(results, issues),
                    "complete": complete,
                    "pinned": pinned,
                    "chains": results,
                    "skipped_contracts": skipped,
                    "issues": issues,
                },
            )
            checkpoint(
                directory,
                state,
                "report_ready",
                status="complete" if complete else "partial",
                completed=sorted(done - refresh),
                refresh=sorted(refresh),
                result_ready=True,
                current=None,
                issues=issues,
            )
        except (OSError, ValueError, TypeError, KeyError, QueryError):
            checkpoint(
                directory,
                state,
                "failed",
                status="failed",
                current=None,
                issues=issues + [{"category": "investigation_runtime_failure"}],
            )
        return state


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--store", default="artifacts/investigations")
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--input")
    mode.add_argument("--resume")
    mode.add_argument("--show", help="Read a saved job offline without resuming")
    p.add_argument(
        "--brief",
        action="store_true",
        help="Print a concise view and retain full evidence in the job",
    )
    p.add_argument("--objective", help="Classify a natural-language investigation goal")
    args = p.parse_args(argv)
    try:
        if args.show and not Path(args.store).is_dir():
            raise QueryError("No saved investigation store", "invalid_job")
        store = JobStore(args.store)
        if args.show:
            if args.objective:
                raise QueryError("A saved job is read-only", "invalid_plan")
            saved = store.result(args.show)
            print(json.dumps(brief_result(saved) if args.brief else saved, indent=2))
            return 0 if saved["complete"] else 2
        if args.resume:
            if args.objective:
                raise QueryError(
                    "A resumed investigation preserves its original plan", "invalid_plan"
                )
            job_id = args.resume
        else:
            request = load_json(Path(args.input), 128 * 1024)[0]
            plan = (
                plan_objective(request, args.objective)
                if args.objective
                else plan_investigation(request)
            )
            job_id = store.create(plan)
        print(f"Investigation {job_id}", file=sys.stderr)
        state = run(store, job_id)
        saved = store.result(job_id) if state["result_ready"] else state
        print(
            json.dumps(
                brief_result(saved) if args.brief and state["result_ready"] else saved, indent=2
            )
        )
        return 0 if state["status"] == "complete" else 2
    except (
        OSError,
        ValueError,
        TypeError,
        AttributeError,
        KeyError,
        IndexError,
        RecursionError,
        QueryError,
    ) as error:
        print(
            json.dumps(
                {"status": "failed", "category": getattr(error, "category", "invalid_input")}
            )
        )
        return 2


if __name__ == "__main__":
    sys.exit(main())
