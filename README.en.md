# ChainClue

**AI-Native Onchain Investigation Skill**

> Back every onchain finding with evidence.

[中文](README.md) · [Install](#codex-quickstart) · [Project requests](skills/chainclue/references/project.md) · [Host acceptance](docs/codex-acceptance.md) · [![CI](https://github.com/NextVariable/ChainClue/actions/workflows/ci.yml/badge.svg)](https://github.com/NextVariable/ChainClue/actions/workflows/ci.yml)

ChainClue helps Web3 researchers and developers investigate activity across confirmed contracts. Codex runs read-only checks on transactions, logs and receipts for each chain. Reports show how concentrated direct senders are, link findings to the underlying records and identify coverage gaps.

## How many of 171 USDC events moved a nonzero amount?

In the [archived sample](examples/beta/ethereum-26468359-drpc.json) for Ethereum block [26,468,359](https://etherscan.io/block/26468359), 171 matching logs came from **25 distinct transaction hashes**. [One transaction](https://etherscan.io/tx/0x642abc9168276f61c6f625a7414e9f7c21e34a6480bedeab7ef0072597710c87) accounted for **135 logs (78.9%)**, all zero-value transfers. The remaining logs were **32 nonzero transfers and 4 approvals**. Only **12 top-level transactions** named the USDC contract as sender or recipient. None of these measures counts individual users.

Run `python3 skills/chainclue/scripts/v3.py --input examples/beta/circle.json --brief` to query this block again. Check `coverage_complete` before comparing `events`, `event_activity` and `transactions`. Public provider limits can reduce the observed sample.

### What belongs in the report?

| Historical host case | Observed | Unknown |
| --- | --- | --- |
| Monad Testnet USDC | All 12 blocks scanned, zero matching top-level transactions | Activity outside that window |
| Ethereum Compound Timelock | 2 successful top-level transactions and 31 receipt-matched logs observed over a rolling 30-day request | 9 unchecked logs and 6 seconds of missing coverage prevent a full-window total |
| Base USDC | Chain confirmed, range resolution timed out | Transactions, events and receipts remain unknown |

See [historical evidence](docs/codex-acceptance.md). Each case covers only the named contracts and window. Sender addresses cannot establish human user counts.

## Codex quickstart

ChainClue was previously called ChainInquest. Existing installations use `$onchain-address-inspector`. New installations use `$chainclue`. Keep the old directory while you verify the new command in a fresh workspace. Saved reports remain readable offline.

Copy the complete Skill into a new investigation workspace. The command preserves an existing installation and prints its location for review.

```sh
git clone https://github.com/NextVariable/ChainClue.git ChainClue
mkdir -p chainclue-workspace/.agents/skills
skill_destination="chainclue-workspace/.agents/skills/chainclue"
if [ -e "$skill_destination" ] || [ -L "$skill_destination" ]; then
  printf 'Skill already exists at %s\n' "$skill_destination" >&2
else
  cp -R ChainClue/skills/chainclue "$skill_destination"
fi
cd chainclue-workspace
```

Open the workspace in Codex and use the installed Skill.

```text
Use $chainclue for the latest 4 blocks of Compound V2 Timelock on Ethereum.
I confirm this scope only: 0x6d903f6003cca6255d85cca4d3b5e5146dc33925
Source https://docs.compound.finance/v2/ . Budget 120 seconds.
How many transactions succeeded? How concentrated were direct senders?
Show the evidence and separate transaction, log and receipt coverage.
```

Or run from the repository root with Python 3.10+ on macOS or Linux. No wallet or separate model API key is required.

```sh
skill=skills/chainclue/scripts
python3 "$skill/v3.py" --input examples/compound-activity.json --brief
# Substitute the returned ID to inspect stored evidence offline
python3 "$skill/v3.py" --show JOB_ID
```

The request’s `scope` controls the range. An optional `--objective` can infer a missing goal. Explicit goals take precedence. If a transaction or event should appear in two deployed contracts’ reports and one omits it, coverage is partial. The gap identifies the missing side and links an example. Treat observed counts as samples and use `--resume JOB_ID` to retry within the original range.

## Choose a workflow

- Explain existing reports directly without contacting a provider.
- [Reconcile overlapping scans](docs/usage.md#reconcile) for one Monad Testnet address offline.
- [Investigate confirmed contracts](docs/v3.md) on Ethereum, Base and Monad Testnet using [a multi-chain request](examples/circle-multichain.json).
- [Scan a Monad Testnet address](docs/usage.md) or [aggregate local investigations](skills/chainclue/references/project.md).

Index freshness, RPC availability and budgets limit coverage. Inspect gaps even on exit 2. This Skill covers top-level transactions and selected logs. Internal traces, identity attribution, investment advice and risk scoring are outside its scope.

[Documentation](docs/README.md) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [MIT](LICENSE)
