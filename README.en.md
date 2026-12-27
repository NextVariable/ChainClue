# ChainInquest

**What evidence supports a project's on-chain activity claims?**

[中文](README.md) · [Install](#codex-quickstart) · [Project requests](skills/onchain-address-inspector/references/project.md) · [Host acceptance](docs/codex-acceptance.md) · [![CI](https://github.com/NextVariable/ChainInquest/actions/workflows/ci.yml/badge.svg)](https://github.com/NextVariable/ChainInquest/actions/workflows/ci.yml)

A read-only Codex Skill for Web3 researchers and developers. Supply confirmed contracts and a window. Codex interprets the question. Local scripts check transactions, logs and receipts on each chain, measure repeat senders and retain evidence behind the summary.

### What belongs in the report?

| Historical host case | Observed | Unknown |
| --- | --- | --- |
| Monad Testnet USDC | All 12 blocks scanned, zero matching top-level transactions | Activity outside that window |
| Ethereum Compound Timelock | 2 successful top-level transactions and 31 receipt-matched logs observed over a rolling 30-day request | 9 unchecked logs and 6 seconds of missing coverage prevent a full-window total |
| Base USDC | Chain confirmed, range resolution timed out | Transactions, events and receipts remain unknown |

See [historical evidence](docs/codex-acceptance.md). Each case covers only the named contracts and window. Sender addresses cannot establish human user counts.

## Codex quickstart

Copy the complete Skill into a new investigation workspace. The command preserves an existing installation and prints its location for review.

```sh
git clone https://github.com/NextVariable/ChainInquest.git
mkdir -p chaininquest-workspace/.agents/skills
skill_destination="chaininquest-workspace/.agents/skills/onchain-address-inspector"
if [ -e "$skill_destination" ] || [ -L "$skill_destination" ]; then
  printf 'Skill already exists at %s\n' "$skill_destination" >&2
else
  cp -R ChainInquest/skills/onchain-address-inspector "$skill_destination"
fi
cd chaininquest-workspace
```

Open the workspace in Codex and use the installed Skill.

```text
Use $onchain-address-inspector for the latest 4 blocks of Compound V2 Timelock on Ethereum.
I confirm this scope only: 0x6d903f6003cca6255d85cca4d3b5e5146dc33925
Source https://docs.compound.finance/v2/ . Budget 60 seconds.
How many transactions succeeded? How concentrated were direct senders?
Show the evidence and separate transaction, log and receipt coverage.
```

Or run from the repository root with Python 3.10+ on macOS or Linux. No wallet or separate model API key is required.

```sh
skill=skills/onchain-address-inspector/scripts
python3 "$skill/v3.py" --input examples/compound-activity.json --brief
# Substitute the returned ID to inspect stored evidence offline
python3 "$skill/v3.py" --show JOB_ID
```

## Choose a workflow

- Explain existing reports directly without contacting a provider.
- [Reconcile overlapping scans](docs/usage.md#reconcile) for one Monad Testnet address offline.
- [Investigate confirmed contracts](docs/v3.md) on Ethereum, Base and Monad Testnet using [a multi-chain request](examples/circle-multichain.json).
- [Scan a Monad Testnet address](docs/usage.md) or [aggregate local investigations](skills/onchain-address-inspector/references/project.md).

Index freshness, RPC availability and budgets limit coverage. Inspect gaps even on exit 2. This Skill covers top-level transactions and selected logs. Internal traces, identity attribution, investment advice and risk scoring are outside its scope.

[Documentation](docs/README.md) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [MIT](LICENSE)
