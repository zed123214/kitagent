# KitAgent Harness 配对实验 v1

在同一 KitAgent Core 上比较默认 Loop 与启用 SQLite checkpoint、工具 journal 和恢复入口的 Graph。任务是三个 SQLite 查询修复。模型看得到题意、表结构、待修文件和一个公开样例。每题另有两个模型看不到的数据集，由 Python 参考逻辑独立计算期望行序列。

[追加实验：Loop 保留工作区并新开会话，能否完成中断的任务？](workspace-restart.md)

## 2026-11-29 的结果

KitAgent 基线为 `1e024fe`，WSL2 Linux，CPython 3.12.13，SQLite 3.53.1，LangGraph 1.2.8，Anthropic SDK 0.109.2，真实 DeepSeek Anthropic 兼容服务，模型名固定为 `deepseek-flash`。正常条件下 3 题各跑 2 对，交替两组先后顺序；两个故障点各跑 3 对，总计 24 个 run。部分正常样本与独立故障试验在同一机器同时进行。服务端模型版本、采样和共享缓存未冻结。

| 条件 | 引擎 | 成功 | 文件通过隐藏用例 | 每轮平均输入 token | 其中非缓存读取/创建的输入 | 每轮平均输出 token | 中位耗时 |
|---|---|---:|---:|---:|---:|---:|---:|
| 正常 | Loop | 6/6 | 6/6 | 2815.3 | 831.3 | 689.8 | 4.78 s |
| 正常 | Graph | 6/6 | 6/6 | 2749.2 | 765.2 | 661.3 | 4.49 s |
| 结果已返回 | Loop | 0/3 | 3/3 | 941.7 | 387.0 | 450.3 | 4.60 s |
| 结果已返回 | Graph | 3/3 | 3/3 | 2677.3 | 714.7 | 697.3 | 8.57 s |
| 文件已写、工具未返回 | Loop | 0/3 | 3/3 | 942.3 | 387.7 | 354.0 | 4.55 s |
| 文件已写、工具未返回 | Graph | 0/3 | 3/3 | 938.7 | 384.0 | 507.0 | 4.68 s |

成功同时要求运行时返回 success 和文件通过全部隐藏用例。两组在所有样本都只写入一次。checkpoint 条件下，Graph 重启后恢复同一 run 并完成后续调用，Loop 重启后拒绝原 session 的恢复请求。unknown 条件下，Graph 将 run 挂起为 outcome_unknown，Loop 同样拒绝恢复。判题器能在进程外看到文件正确，运行时在工具返回前无法证实执行结果。

每个时间从首次发送任务起算，初始 daemon 已就绪。故障行包含进程重启和恢复请求，计至成功、挂起或返回不支持。失败较早的行只支付了部分推理成本。输入为提供方报告的 input_tokens、cache_read_input_tokens、cache_creation_input_tokens 之和，非缓存列直接取 input_tokens。输出取 output_tokens。正常样本全部成功，当前数据不足以比较复杂任务成功率，也不足以把约 0.29 秒差距归因于引擎。

## 复跑

从本工作树仓库根目录在 Linux / WSL 运行。使用 Python 3.12 及锁定依赖。真实模型运行产生 API 用量。可导出 ANTHROPIC_API_KEY 和 ANTHROPIC_BASE_URL（https://api.deepseek.com/anthropic），或为 bench.py 加上 --env-file 指向已有模型配置。使用无全局 context.md 内容的测试账号及默认运行配置。

```bash
uv sync --frozen --extra graph-sqlite
cd benchmarks/harness_pair
uv run --frozen --extra graph-sqlite python bench.py --faults none --repeats 2 --out new-normal.jsonl
uv run --frozen --extra graph-sqlite python bench.py --tasks accounts --faults checkpoint unknown --out new-fault-a.jsonl
uv run --frozen --extra graph-sqlite python bench.py --tasks latest second --faults checkpoint unknown --out new-fault-b.jsonl
uv run --frozen --extra graph-sqlite python summarize.py new-normal.jsonl new-fault-a.jsonl new-fault-b.jsonl
```

离线复算本次的统计不调用模型：

```bash
python summarize.py normal-live.jsonl fault-live.jsonl fault-other.jsonl
```

## 实验边界

- 相同工具 schema、题目文本、初始文件、公开样例和隐藏数据。三个任务考查正数分组求和与空分组、带并列时的最新记录、含重复与 NULL 的第二高分。每个试次在新临时目录启动 Core 进程，通过 IPC 创建会话。工作区工具只提供读取、替换 query.sql 和检查公开样例。两组使用各自生产引擎的系统提示。
- 每个 run 最多 6 次模型响应、6 次工具调用和 6 个执行步。计数跨重启延续；模型提出越过剩余预算的整批工具时，实验适配器终止该次推理。Graph 使用真实 SQLite 持久化路径。两组均使用本地执行、预授权实验工具并关闭自动压缩，未测 Kubernetes、人工审批或记忆压缩收益。
- checkpoint 故障在第一次实际写入之后、下一次 provider 请求发出前令 daemon 直接退出。unknown 故障在 edit 工具内写完文件后直接退出。父进程等待故障退出码 91，再启动新 Core，对原 session 请求恢复。Loop 不支持此能力，不另建 session 重做。
- 结果 JSONL 每行保留任务、组别、轮次、故障是否命中、运行状态、隐藏判题、写入次数、工具次数、耗时和每次响应的原始 usage。文件完成一次落盘一次。汇总程序拒绝重复或缺少配对的记录。本次早期接线调试中有一批零模型调用的无效预跑，已排除。
