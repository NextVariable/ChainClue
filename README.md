# ChainClue｜链索

**AI 原生链上活动核查工具** · AI-Native Onchain Investigation Skill

> 让每一个链上结论，都有据可查。

[English](README.en.md) · [安装](#codex-快速开始) · [项目请求](skills/chainclue/references/project.md) · [历史实测](docs/codex-acceptance.md) · [![CI](https://github.com/NextVariable/ChainClue/actions/workflows/ci.yml/badge.svg)](https://github.com/NextVariable/ChainClue/actions/workflows/ci.yml)

链索面向 Web3 研究者与开发者。你确认合约和时间范围后，Codex 调用只读脚本，按链核对交易、事件日志与回执，分析直接发起地址的集中度。报告保留原始记录的引用，并标出尚未查全的部分。

## 171 条 USDC 事件，多少条转账金额大于零？

在 Ethereum 区块 [26,468,359](https://etherscan.io/block/26468359) 的[历史样本](examples/beta/ethereum-26468359-drpc.json)中，171 条匹配日志按交易哈希分组后只涉及 **25 笔交易**。其中[一笔交易](https://etherscan.io/tx/0x642abc9168276f61c6f625a7414e9f7c21e34a6480bedeab7ef0072597710c87)就贡献了 **135 条（78.9%）**，金额全部为零。其余 **32 条为非零 Transfer，4 条为 Approval 授权事件**。按顶层交易的发送方或接收方匹配 USDC 合约，只得到 12 笔。这些口径不能相加，也无法据此判断用户数或动机。

用 `python3 skills/chainclue/scripts/v3.py --input examples/beta/circle.json --brief` 重新查询同一区块。先看 `coverage_complete`，再对照 `events`、`event_activity` 和 `transactions`。公共节点限流时，返回的样本可能更小。

## 哪些结论可以写进研究报告？

| 历史宿主验收 | 可以确认 | 仍然未知 |
| --- | --- | --- |
| Monad 测试网 · USDC | 12 个区块全部查完，匹配的顶层交易为 0 | 这段范围之外的活动 |
| Ethereum · Compound Timelock | 滚动 30 天内核到 2 笔成功顶层交易、31 条与回执匹配的日志 | 9 条日志未查完，末尾 6 秒缺覆盖，整窗总数未知 |
| Base · USDC | 确认网络后，解析范围超时 | 交易、事件及回执均未知，不能填 0 |

以上是[历史样本](docs/codex-acceptance.md)，只针对指定合约和窗口。直接发起地址可能重复，地址数不等于用户数。

## Codex 快速开始

ChainClue 原名 ChainInquest。旧安装仍用 `$onchain-address-inspector`，新安装使用 `$chainclue`。从旧版迁移时保留原目录，先在新工作区验证新调用名。已有报告可离线查看。

在新工作目录安装完整 Skill。若同名目录已经存在，安装命令会保留原目录并提示检查。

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

用 Codex 打开工作区，调用名为 `$chainclue`。例如：

```text
使用 $chainclue 核查 Ethereum 主网 Compound V2 Timelock 最近 4 块。
我确认本次仅查 0x6d903f6003cca6255d85cca4d3b5e5146dc33925，
来源 https://docs.compound.finance/v2/ 。预算 120 秒。
有几笔成功交易？直接发起地址是否集中？分别说明交易、事件、回执的覆盖，并给出核对依据。
```

在仓库根目录也可直接使用以下入口。Python 3.10+，项目任务使用 macOS 或 Linux。无需钱包或独立模型密钥。

```sh
skill=skills/chainclue/scripts
# 新调查。保留完整记录，只打印摘要
python3 "$skill/v3.py" --input examples/compound-activity.json --brief
# 用输出中的 ID 替换 JOB_ID，离线查看完整证据
python3 "$skill/v3.py" --show JOB_ID
```

## 按任务选择

| 需求 | 入口 |
| --- | --- |
| 解读已有报告 | 直接交给 Skill，默认不联网 |
| 同一地址多份扫描去重、核算净额 | [离线核算](docs/usage.md#reconcile) · Monad 测试网 1.7 导出 |
| 查项目或主网合约 | [项目调查](docs/v3.md) · Ethereum、Base 主网及 Monad 测试网 · [多链示例](examples/circle-multichain.json) |
| 查 Monad 测试网单地址 | [地址查询与时间窗](docs/usage.md) · [本地项目聚合](skills/chainclue/references/project.md) |

项目请求中的 `scope` 决定实际查询范围。只有省略 `goal` 时，`--objective` 才会推断调查目标。若两个已部署的合约应当同时记录一笔交易或事件，但只有一方返回，报告会标为部分覆盖，并给出缺失方和证据示例。使用 `--resume JOB_ID` 在原范围内重查。已观察到的记录仅代表样本。

覆盖取决于索引水位、RPC 和预算。退出码 2 时仍要读缺口。仅核查顶层交易及指定日志，不做内部调用追踪、身份归因、风险评级或投资判断。

[文档索引](docs/README.md) · [贡献](CONTRIBUTING.md) · [安全](SECURITY.md) · [MIT](LICENSE)
