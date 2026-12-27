# ChainInquest · 链上活动核查

**项目说链上很活跃。哪些合约有记录？多少交易成功了？是不是同一批地址在反复交互？**

[English](README.en.md) · [安装](#codex-快速开始) · [项目请求](skills/onchain-address-inspector/references/project.md) · [历史实测](docs/codex-acceptance.md) · [![CI](https://github.com/NextVariable/ChainInquest/actions/workflows/ci.yml/badge.svg)](https://github.com/NextVariable/ChainInquest/actions/workflows/ci.yml)

ChainInquest 是面向 Web3 研究者和开发者的只读 Codex Skill。给出已确认的合约和时间窗，Codex 负责理解问题，随包脚本逐链核对交易、事件及回执。先看结论和缺口，需要复核时再回到具体记录。

## 哪些结论可以写进研究报告？

| 历史宿主验收 | 可以确认 | 仍然未知 |
| --- | --- | --- |
| Monad 测试网 · USDC | 12 个区块全部查完，匹配的顶层交易为 0 | 这段范围之外的活动 |
| Ethereum · Compound Timelock | 滚动 30 天内核到 2 笔成功顶层交易、31 条与回执匹配的日志 | 9 条日志未查完，末尾 6 秒缺覆盖，整窗总数未知 |
| Base · USDC | 确认网络后，解析范围超时 | 交易、事件及回执均未知，不能填 0 |

以上是[历史样本](docs/codex-acceptance.md)，只针对指定合约和窗口。直接发起地址可能重复，地址数不等于用户数。

## Codex 快速开始

在新工作目录安装完整 Skill。若同名目录已经存在，安装命令会保留原目录并提示检查。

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

用 Codex 打开工作区，调用名保留 `$onchain-address-inspector`。例如：

```text
使用 $onchain-address-inspector 核查 Ethereum 主网 Compound V2 Timelock 最近 4 块。
我确认本次仅查 0x6d903f6003cca6255d85cca4d3b5e5146dc33925，
来源 https://docs.compound.finance/v2/ 。预算 60 秒。
有几笔成功交易？直接发起地址是否集中？分别说明交易、事件、回执的覆盖，并给出核对依据。
```

在仓库根目录也可直接使用以下入口。Python 3.10+，项目任务使用 macOS 或 Linux。无需钱包或独立模型密钥。

```sh
skill=skills/onchain-address-inspector/scripts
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
| 查 Monad 测试网单地址 | [地址查询与时间窗](docs/usage.md) · [本地项目聚合](skills/onchain-address-inspector/references/project.md) |

覆盖取决于索引水位、RPC 和预算。退出码 2 时仍要读缺口。仅核查顶层交易及指定日志，不做内部调用追踪、身份归因、风险评级或投资判断。

[文档索引](docs/README.md) · [贡献](CONTRIBUTING.md) · [安全](SECURITY.md) · [MIT](LICENSE)
