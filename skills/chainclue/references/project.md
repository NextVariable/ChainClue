# 项目级调查 / Project investigation

## 在线项目请求 / Live request

运行环境为 macOS 或 Linux。将请求与任务目录放在用户工作区，使用绝对路径。运行 `python3 scripts/v3.py --input REQUEST.json --store STORE --brief`。以下为 Ethereum 主网 Compound Timelock 的请求示例，来源见 [Compound 部署清单](https://docs.compound.finance/v2/)。实际调用前确认该地址属于用户要核查的范围。

```json
{
  "goal": "activity",
  "scope": {"recent_blocks": 4},
  "budget_seconds": 60,
  "manifest": {
    "schema_version": "1",
    "project": "Compound V2 · Timelock",
    "deployments": [{
      "id": "ethereum",
      "chain_id": 1,
      "contracts": [{
        "address": "0x6d903f6003cca6255d85cca4d3b5e5146dc33925",
        "attribution": {"status": "confirmed", "sources": ["https://docs.compound.finance/v2/"]}
      }]
    }]
  }
}
```

- `goal` 选 activity（直接发起与成功子集）、flows（成功顶层原生币）或 overview（两者）。明确填写的 `goal` 和 `scope` 优先。仅省略 `goal` 时才由 `--objective` 推断调查目标。回执冲突时隔离关联事件，快照冲突时续跑会重查该链的已确认合约。遇到 `missing_shared_evidence` 时说明缺失方、证据示例及样本限制。用 `--resume` 重查异常合约。
- 链 ID 为 1、8453、10143。最多 8 项，预算 15–240 秒。可选部署区块和时间，未知时按未知处理。即使有字节码，归属仍依赖人工确认。
- 显式指定 `goal` 时，目标分解留在本地。查看 `skipped_contracts` 确认哪些链没有生成报告及原因。出现 `receipt_log_missing` 表示已取回的回执存在范围内日志，事件查询未能全部验证。该事件流有缺口，重查时会重新取日志。若刷新失败，旧文件只作留存，不参加本轮统计。
- `scope` 只能选一种。最近 1–32 块，单链指定 `start_block` 和 `end_block`（最多 32 块），`{"days": 7}` 或 30 天，或带时区的整秒 `from_time` 和 `to_time`（左闭右开，最多 30 天）。多链按统一时间比较，最近块按各链分别取样。
- 历史索引优先使用已配置的本地快照。Ethereum 可用 Routescan，其他网络的长窗口交易候选可能需要 `ETHERSCAN_API_KEY`。无索引水位证明时不能宣称完整历史。
- 以 `--show ID` 查看原结果，按需加 `--brief`。继续采集才用 `--resume ID`，带上原 `--store STORE`。简报的 coverage_complete 分别描述交易、事件和回执。查看原报告的 chains → 链 ID → report → evidence_index 对照原始行。不要把有缺口的样本当作总体。

## 离线聚合 / Saved reports only

先用现有的 `--address ... --investigate` 分别保存报告。使用同一组固定区块区间，或同一对带时区的固定绝对时间。各输入报告必须具有同一网络、解析后的区块和时间范围、结束区块哈希，以及成功的快照复查。滚动窗口通常不适合跨地址拼接。使用 V2.1 生成的地址报告，旧报告缺少快照锚点或证据引用时需重查。

Create the manifest and saved reports under the same directory. Paths are confined to that directory. Run `python3 scripts/query.py --project-file project.json` from the Skill directory, using the actual path to your manifest. The project mode reads local evidence only.

```json
{
  "schema_version": "1",
  "project": "Example project",
  "deployments": [{
    "id": "testnet-v1",
    "chain_id": 10143,
    "contracts": [{
      "address": "0x000000000000000000000000000000000000dEaD",
      "deployment_block": 123,
      "deployed_at": "2026-01-01T00:00:00Z",
      "attribution": {
        "status": "confirmed",
        "sources": ["https://example.org/official-deployment"]
      },
      "report_file": "contract-a.json"
    }]
  }]
}
```

示例地址、部署信息和网址仅展示格式。实际使用时请先查证项目公开部署说明、创建交易等材料。状态支持 `confirmed`、`unconfirmed`、`disputed`。只有已确认且附有来源、部署区块和时间的地址可纳入统计。确认由清单维护者提供，程序不会访问来源 URL 或自动查证归属。未确认和存疑合约列在报告里，统计时排除。最多 32 个地址。报告为本地证据产品，请使用可信来源生成的文件。

Project output is `project-2.1`. Transactions are deduplicated by transaction hash within the shared chain snapshot. Logs are deduplicated by block and log index. Conflicting evidence for the same identity is excluded and recorded as a gap. Each record identifies the input contracts whose reports supplied it. Evidence before the claimed deployment block or time is ignored for that contract. Successful top-level native value is partitioned into project inflow, outflow, and internal movement at the time of the transaction. Token-event counts and native value use separate units.

Project completeness applies to the confirmed manifest perimeter and submitted reports. Missing or incompatible confirmed reports yield exit code 2. Unconfirmed entries remain visible as exclusions. Partial metrics describe the evidence checked, including any zero counts. They cannot establish absence of activity where coverage is missing. A shared ending hash is a consistency check. This does not authenticate caller-supplied attestations or establish legal ownership, wallet identity, or commercial adoption.
