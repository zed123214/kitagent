<div align="center">

<h1>KitAgent</h1>

<p><strong>面向算子开发的开源 Coding Agent Harness</strong><br />在一次会话里修改算子、校验精度，并与基线配对测速。</p>

<p>
  <a href="https://github.com/zed123214/kitagent/actions/workflows/ci.yml"><img src="https://github.com/zed123214/kitagent/actions/workflows/ci.yml/badge.svg" alt="CI" /></a>
  <a href="https://www.python.org/"><img src="https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white" alt="Python 3.12" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-F5C542" alt="MIT License" /></a>
  <a href="docs/kubernetes-sandbox.md"><img src="https://img.shields.io/badge/K8s%20M2-442%2F442-326CE5" alt="Kubernetes 沙箱 M2 验收 442/442" /></a>
  <a href="benchmarks/harness_pair/workspace-restart.md"><img src="https://img.shields.io/badge/Checkpoint%20resume-6%2F6-087F5B" alt="工具已返回时，Graph 从检查点恢复并完成任务 6/6" /></a>
</p>

**中文** · [English](README.en.md)

[快速开始](#quick-start) · [候选筛选](#operator-workflow) · [Ascend C 案例](#operator-demo) · [运行时架构](#architecture) · [Agent 自进化](#harness-evolution)

</div>

<a id="demo"></a>

## 工作台演示

以 Python 算子 `Equal` 为例，查看候选代码如何处理标量广播、75 个用例如何校验输出，以及哪些输入在本轮 CPU 测速中更快。演示使用固定的模型响应，文件操作、测试和计时均在本机执行。

![KitAgent 算子开发演示：实现 Equal、审批测试、对比实测性能并导出报告](docs/assets/equal-operator-demo.gif)

[运行本地演示](docs/web-workbench.md#无-api-key-的真实工具演示) · [高清截图](docs/assets/equal-operator-overview.png) · [完整视频](https://raw.githubusercontent.com/zed123214/kitagent/main/docs/assets/equal-operator-demo.webm)

<details>
<summary><strong>工具调用与人工审批 · 查看授权界面</strong></summary>

![KitAgent 审批界面：查看待执行工具及参数，选择批准或拒绝](docs/assets/equal-operator-approval.png)

工作台提供「只读 / 按需询问 / 自动批准」三种会话权限模式，并支持查看和撤销已记住的工具授权。

</details>

<details>
<summary><strong>测试与测速方法 · 输入规模、采样方式与原始记录</strong></summary>

| 要验证的问题 | 在这次运行中查看 |
| --- | --- |
| 改了什么？ | 写入 `operators/equal_<run_id>.py` 的实现对等长、左侧标量和右侧标量分别处理。参考实现通过逐元素取模计算下标。 |
| 输出正确吗？ | `check.py` 检查 75 个用例，覆盖双向标量广播、空输入、NaN、不兼容长度和固定随机种子的输入。 |
| 哪些输入变快了？ | 对两组等长输入（1,024、65,536 个元素）和一组右侧标量广播（65,536 对 1）各预热 3 次。基线与候选交替执行，分别取 9 次采样的中位数，计时包含输出列表分配。 |
| 如何复核？ | `benchmarks/<run_id>.json` 保存环境和原始采样，`reports/<run_id>.md` 从本轮成功的工具输出生成。 |

[查看候选实现、参考实现与计时脚本](src/agent_runtime/web/demo_operator.py)

</details>

<a id="operator-workflow"></a>

## 用配对实测筛选候选算子实现

这个可运行示例读取 SparseFlashAttentionGrad 在 Ascend 910B3 上的两轮归档实测。每个候选都与当轮基线配对比较。初版在两种执行顺序下都变慢，状态机转入下一轮。重新分配归约任务后，两种顺序都变快，候选进入人工审核。

![算子候选评估流程，从精度检查、性能评估到审核、迭代或保留基线](docs/assets/operator-workflow-zh.png)

[编辑 draw.io 源图](docs/assets/operator-workflow-zh.drawio)

<details>
<summary>实现细节 · 分支、检查点与人工审核</summary>

| 工作流环节 | 示例实现 | 你能看到什么 |
| --- | --- | --- |
| 有状态工作流 | `StateGraph` 保存阶段、候选序号、决策历史和选中版本 | 每轮结果随状态流转，失败记录持续保留 |
| 条件路由 | 精度与性能结果决定后继节点 | 精度失败跳过计时，性能退化进入诊断 |
| 迭代与终止 | `max_attempts` 控制候选轮次 | 预算耗尽后保留基线并生成报告 |
| 审核与恢复 | `interrupt()` 暂停，`Command(resume=...)` 传回决定 | 批准后交付，拒绝后保留基线 |
| 检查点 | `InMemorySaver` 按 `thread_id` 保存进程内状态 | 从审核节点续跑，已完成的评估保持原样 |
| 工具集成与观测 | KitAgent Graph 引擎调用工作流工具，业务图输出节点更新 | 同时观察 `model / kit_tools` 与业务阶段，导出 JSON 报告 |

</details>

**运行筛选示例**

```bash
uv run --frozen --extra graph python examples/operator_workflow_demo.py --review approve --output operator-report.json
```

切换 `--review reject` 查看审核拒绝分支；设置 `--max-attempts 1` 查看提前结束与基线保留。`--review` 指定本次演示在审核检查点恢复时使用的决定。

JSON 报告保存每个候选的基线与候选耗时、数据来源、审核决定和最终选中的版本。

[查看状态机代码](examples/operator_workflow_demo.py) · [查看分支与恢复测试](tests/unit/test_operator_workflow_demo.py) · [了解 KitAgent Graph 引擎](docs/graph-engine.md)

<a id="operator-demo"></a>

## Ascend C 算子工程案例

下面的结果来自 Ascend C 工程验收和板端实验。Equal 展示如何验证广播实现，SparseFlashAttentionGrad 展示为什么一次看似均衡的分片仍可能拖慢整条流水线。

### Equal 的 Host 分块与设备端广播

`Equal` 对两个 Tensor 逐元素比较，输出 BOOL。输入 `[2,1]` 和 `[1,3]` 时，输出是 `[2,3]`：一边沿列重复，另一边沿行重复。实现时可以通过地址映射读取原输入，让每一块输出找到对应的数据。

**第一步，把重复的索引工作提前算好。** Host 合并广播模式相同的相邻维度，预计算每一维的 stride。Kernel 每次定位一段连续数据，随后成批比较，减少内层循环的坐标计算。

**第二步，让搬进来的数据多用几次。** 按输入类型和 UB（片上缓冲区）容量确定 tile 大小，将输入、输出和计算暂存一起纳入预算。标量缓存、广播面缓存和尾行复用减少重复读取；多核切分让各核处理自己的输出区间。

**第三步，把数值语义放进测试。** 浮点比较覆盖 NaN、正负零和无穷大；INT64 将高低 32 位分别比较，再合成结果，保留完整整数信息。通过 ACLNN 接口，把参数校验、计算和输出交付串起来。

| 开发环节 | 学到的方法 | 交付结果 |
| --- | --- | --- |
| 规格与基线 | 用广播示例和特殊值定义正确行为。 | 输入输出契约、CPU golden、测试矩阵。 |
| Tiling 与 Kernel | 在 Host 预处理索引，在设备上按块比较和复用数据。 | 广播轴压缩、多核分块、向量比较、缓存复用。 |
| 验收与合入 | 固定版本，对照结果，汇总逐项测试。 | **306/306 精度通过**，代码通过 [cann/ops-math PR #5425](https://gitcode.com/cann/ops-math/pull/5425/discuss) 合入。 |

### SparseFlashAttentionGrad：把工作分对，减少整条流水的等待

稀疏 Attention 反向计算需要生成 `dQ / dK / dV` 三路梯度，同时处理索引、系数和梯度累加。优化时要一起考虑每块数据何时就绪、交给哪个核、结果在哪里汇总。

**先优化频数统计。** 稀疏索引 `[2,0,2,3]` 对应 key `[0,1,2,3]` 的频数是 `[1,0,2,1]`。重复 key 的贡献按次数进入梯度。将索引排序后，用累计计数边界的差批量生成频数，可以改变逐条读写计数槽的处理方式。

**再拆开计算与协调。** AIC（矩阵核）执行矩阵乘，AIV（向量核）处理频数和系数，并汇总就绪信号。用时间线把生产系数、发布信号、等待和梯度计算连起来，就能找到谁在阻塞下一轮。

![从重复索引的频数到矩阵核与向量核协作计算梯度](docs/assets/sfag-index-flow.svg)

<details>
<summary>展开设备实测时间线：5 个矩阵核、10 个向量核</summary>

![展开设备实测时间线：5 个矩阵核、10 个向量核](docs/assets/sfag-device-trace.svg)

</details>

**最后按完整任务分核。** 将 512 行切成 `128 / 128 / 128 / 64 / 64` 后，还要把各核后续的 dK / dV 归约计算进去。短块核承担的查询行少，却可能因为额外归约工作拖长收尾；把部分归约重新分给长块核，就能改善整组任务的完成时间。

<details>
<summary>展开查看五个矩阵核的实测退出时刻</summary>

![展开查看五个矩阵核的实测退出时刻](docs/assets/sfag-core-exits.svg)

五分片初稿第 2 次插桩采样中，第 0 组最后一个短块核比最后一个长块核晚退出 36.14 μs。图中为同次采样的设备时间戳，下方整算子对照采用常规计时。

</details>

<a id="five-tiling-demo"></a>

![五分片 Tiling 动图：512 行分片、定位短块核归约尾部、转移归约任务与双顺序性能对照](docs/assets/five-tiling-demo.gif)

**五分片动态演示：** 512 行分块 → 找到短块核尾部 → 长块核分担归约 → 双顺序对照。

[查看静态结果](docs/assets/five-tiling-demo.png) · [动图生成源码](scripts/render_five_tiling.py)

下面这轮 910B3 五分片样机实验，展示了如何用测量推动下一次修改：

| 迭代 | 观察 | 方法 |
| --- | --- | --- |
| 初次分片 | 两种测量顺序下，耗时分别增加 **4.76% / 1.47%**；dK / dV 尾部集中在短块核。 | 同时统计查询行和梯度归约的负担。 |
| 调整任务归属 | 正序 **280.17 → 258.99 μs**；反序 **275.31 → 259.71 μs**。 | 重新分配归约，耗时分别下降 **7.56% / 5.67%**。 |
| 集成回归 | R5 在 910B4 / CANN 8.5.0 下完成 **56 份 FP16 精度报告、112 次毒值检查**。 | 对完整梯度、输出写入和输入不变性一起验证。 |

这一轮的关键是：测出尾部集中在哪里，将查询与归约合起来分配，再用相同条件对照验证。下一次优化继续从新的时间线开始。

### 从案例中提炼四步优化方法

| 步骤 | 要解决的问题 | 具体做法 |
| --- | --- | --- |
| **① 测量耗时** | 时间花在计算、搬运还是等待？ | 跑通基线，用 profiling 和时间线找到决定完成时间的阶段。 |
| **② 减少搬运** | 同一份数据读写了多少次？ | 融合相邻计算，把数据切成能放进片上存储的小块，让中间结果和重复输入就地复用。 |
| **③ 安排并行** | 哪些核在忙，哪些核在等？ | 让矩阵核做矩阵乘、向量核处理系数；交叠搬运与计算，按实际工作量分配任务。 |
| **④ 对照验证** | 这项改动带来了什么变化？ | 对齐输入和环境，检查参考输出，重复测量基线与候选，记录差异并选择下一项优化。 |

相关研究中，Kernel Forge 记录候选的验证结果与基线耗时，AscendOptimizer 通过撤掉单项优化并上板复测来判断其贡献。[Kernel Forge](https://arxiv.org/abs/2607.24762) · [AscendOptimizer](https://arxiv.org/abs/2603.23566)

延伸阅读：小林coding 的[《杀进决赛！这 28 支队伍把算子优化卷疯了！》](https://mp.weixin.qq.com/s/Sr8wVJQw0Pt6xZSOtdHp2w)从数据搬运、分块复用和任务分配讲解算子优化。

### 把这套方法交给 KitAgent

在工作台中提供源码、任务说明、参考实现和测试命令，用同一会话推进分析、修改和验证。你可以随时补充要求，在工具时间线查看执行过程，从审批卡决定工具调用，最后导出运行报告。

| 轮次 | 交给 Agent 的任务 | 你检查的产物 |
| --- | --- | --- |
| **读懂任务** | 解释输入输出，画清数据依赖，整理构建和测试入口。 | 计算步骤、验证命令、正确性基线。 |
| **找到瓶颈** | 分析 profiling，比较算法、搬运和任务分配方案。 | 耗时分布、优化假设、候选改动。 |
| **跑一轮实验** | 修改候选，执行精度测试与配对测速。 | 代码差异、逐项结果、前后耗时。 |
| **继续迭代** | 根据结果保留或调整方案，完成集成回归。 | 可交付版本、实验结论、运行报告。 |

#### 复制这段任务，开始你的第一轮优化

```text
请协助优化工作区中的算子。

先阅读任务说明、源码与参考实现，整理输入输出、数据依赖、
构建命令和测试入口，建立正确性与性能基线。

分析时间花在计算、数据搬运、索引处理还是核间等待。
选择一项优化，解释它如何减少开销，保存基线并实现候选。

使用相同输入检查输出，按基线→候选、候选→基线的顺序
重复测速。汇总代码改动、精度结果与耗时变化，
据此决定下一轮实验，最后生成可复盘的优化报告。
```

处理更大的任务时，可用 [Subagents](docs/skills-subagents-mcp.md) 分别研究算法、流水线和测试，由主任务汇总方案、安排设备测量并完成集成。将成熟步骤整理为 Skills，下一次开发继续复用。

[启动工作台](#quick-start)，把你的算子优化任务交给 Agent。

<a id="features"></a>

## ✨ 核心能力

### 一个 Core，三种交互方式

在 **Web 工作台**中对话、审批和查看报告，在 **CLI** 中提交任务与接入脚本，在 **Textual TUI** 中进行终端交互。三种入口共用运行时协议，任务执行和会话状态由 Core 管理。

Web 网关持续连接 Core，刷新浏览器后可以继续观察正在执行的任务。

### 看得见的执行过程

通过流式回复和工具时间线查看任务进展：调用了什么工具、输入是什么、结果如何、用了多久。每次运行的事件保存到 `events.jsonl`，支持历史回放；父任务与子任务通过关联标识串联。

运行报告汇集本轮结论、工具输出和审批记录，方便复盘与分享。

### 多轮协作与工具审批

通过多轮对话补充要求、调整任务方向；通过审批卡片决定工具是否执行。你可以为当前会话记住某个工具的授权，也可以从权限菜单中撤销。

工具注册、参数校验、权限策略和执行记录采用同一套机制，内置工具与 MCP 工具都能接入。

### 会话记忆与能力扩展

会话历史、长期笔记和压缩摘要分层保存，让 Agent 在后续轮次中沿用已有信息。使用 Markdown **Skills** 封装工作流程，通过 **MCP** 连接外部工具，将独立子任务交给拥有各自上下文的 **Subagents**。

### 执行引擎与持久化恢复

默认的 Loop 引擎负责模型与工具调用。需要显式编排时，可选用基于 LangGraph 的 Graph 引擎。启用 **Graph + SQLite + Local** 后，可保存执行检查点与审批中断，在 Core 重启后续接任务，并复用已经记录的工具结果。

### 按会话组织的 Kubernetes 沙箱

本地开发使用 **Local** 工具环境；需要独立工作区时，启用 **Kubernetes Sandbox**，为每个会话按需创建 Pod。同一会话中的多轮任务与子 Agent 共用工作区，支持资源限制、网络策略、空闲回收和关闭清理。

<a id="architecture"></a>

## 🏗️ 系统架构

![KitAgent 系统架构：Web、CLI、TUI 连接 Core，通过共享的引擎、工具、权限和事件机制接入模型、本地环境、Kubernetes 沙箱与扩展能力](docs/assets/architecture.svg)

<p align="center">
  <a href="docs/assets/architecture.png">高清 PNG</a> · <a href="docs/assets/architecture.drawio">可编辑 draw.io 源文件</a> · <a href="docs/architecture.md">架构设计详解</a>
</p>

**任务路径：** 提交目标 → Core 创建任务 → 执行引擎调用模型 → 工具审批与执行 → 事件推送 → 会话结果。

| 层次 | 技术与职责 |
| --- | --- |
| **交互层** | React 19、TypeScript、assistant-ui、Textual；提供 Web、CLI 与 TUI。 |
| **连接层** | FastAPI、WebSocket；网关通过 JSON-RPC 2.0 / NDJSON TCP 连接 Core。 |
| **运行时** | Python 3.12、asyncio、Pydantic v2；管理会话、任务、权限与事件。 |
| **执行引擎** | Loop 与 Graph 共用模型、工具和会话接口。 |
| **模型接入** | Core 支持 Anthropic Messages 和 OpenAI Chat Completions，可在服务端配置模型与密钥。 |
| **工具环境** | Local / Kubernetes；承载命令执行与文件操作。 |
| **持久化与扩展** | JSONL、Markdown、SQLite；支持事件回放、记忆、恢复、Skills 与 MCP。 |

## 📊 工程实测

### Core 崩溃后，怎样接着完成任务？

在 24 次 SQL 修复试验中，Loop 新开会话读取保留的工作区，Graph + SQLite 从检查点续跑原任务。两组使用相同的三个任务和 `deepseek-flash`，调用预算从崩溃前累计。任务完成要求运行成功且 SQL 通过隐藏用例。

| Core 退出时机 | Loop 新会话接手工作区 | Graph 从原检查点恢复 |
| --- | --- | --- |
| 文件已写，工具已返回 | 5/6 完成，恢复后额外编辑 2 次 | **6/6 完成**，无需再次写入 |
| 文件已写，工具尚未返回 | **6/6 完成**，每次只读文件并检查公开样例 | 6/6 挂起为 `outcome_unknown`，等待确认写入结果 |

工具已返回时，Graph 的恢复阶段比新 Loop 会话平均少用 **1,463 个 token**（输入与输出合计），少花 **4.44 秒**（含 Core 重启）。工具尚未返回时，新 Loop 会话能用保留下来的 SQL 文件和公开样例重新验证结果。

[实验方法、逐次数据与复跑命令 →](benchmarks/harness_pair/workspace-restart.md)

### Kubernetes 沙箱验收

2026-09-09，在 **单节点 kind / Kubernetes v1.36.4 / Cilium 1.20.1** 环境完成沙箱验收，使用离线 Provider 与预加载镜像。

| 验证项 | 结果 |
| --- | --- |
| **集群验收** | M1 **13/13**，M2 **442/442**，覆盖 12 类实验。 |
| **并发会话隔离** | **20** 个 Session，**200** 次跨会话读写探测，泄漏 **0**。 |
| **创建与回收** | **100/100** 完成，最终资源残留 **0**。 |
| **沙箱冷启动** | 到 Ready 的 p95 为 **3.52 s**，30 个样本、串行采样。 |
| **就绪后执行开销** | p95 **19.26 ms**，100 个样本，按 Core 总耗时减 Worker 命令耗时计算。 |

[查看沙箱配置与验收复现入口 →](docs/kubernetes-sandbox.md#构建渲染与后续验收)

<a id="harness-evolution"></a>

## 从每日小模块优化到 Agent 自进化

**如果明天的改动又引入了昨天的错误，测试能发现吗？** [12 个 PR 合入后](https://github.com/zed123214/kitagent/compare/e57729c...60e96e3)，相关的 159 项测试全部通过。我们从这一版分别复制出 12 份代码，每份只撤掉一个 PR 的运行时改动，保留相同的测试。**12 次回退都触发了对应的回归测试。**

每天，外部 Codex 任务先检查最新 `main` 和待审 PR，再选一个小模块，在独立工作树里复现问题、补测试、验证修复。验证通过才提 PR，找不到有价值的改动就跳过。维护者决定是否合并。**合并后，后续迭代同时继承修复和回归测试。**

| 问题 | 修复方法 | 新旧版本对照 |
| --- | --- | --- |
| [两个工具调用共用同一个 ID](https://github.com/zed123214/kitagent/pull/43)，结果无法配对 | 执行前检查本次回复中各调用的 ID，冲突就拒绝整批调用 | 用模拟响应测试 Loop 和 Graph。ID 冲突时，每个引擎启动的工具数从 **2 降到 0**。ID 不同时仍各启动 2 个 |
| [断线重连只差最后一条事件](https://github.com/zed123214/kitagent/pull/39)，却把整份日志留在内存里 | 逐行校验整份日志，只保留游标之后的事件 | 32,768 条事件中只补发最后一条，Python 分配峰值从 **118.722 MiB** 降到 **0.508 MiB** |

[查看 12 次回退的结果和离线复现命令 →](benchmarks/harness_regression/README.md)

<details>
<summary><strong>离递归自改进（RSI）还有哪一步？</strong></summary>

这次实验测的是已知问题复发时的检出能力。当前由外部 Codex 改进 KitAgent 的运行时和测试，模型权重保持不变。

借鉴 [STOP](https://arxiv.org/abs/2310.02304) 的思路，下一步可以检验 **KitAgent 能否改进自己的修复方法**。例如，把诊断步骤写成 [Skill](docs/skills-subagents-mcp.md#skills)，让 KitAgent 根据失败记录修改它。固定模型和工具调用预算，让新旧 Skill 在同一批留出任务上分别尝试修复。只有新版解决了更多任务且通过原有回归测试，才让它参与下一轮修复并提出下一版。任务是否解决由隐藏测试判定。

</details>

<a id="quick-start"></a>

## 🚀 快速开始

以下命令在 **Linux / WSL2 的 Bash** 中运行。准备 **Python 3.12**、[uv](https://docs.astral.sh/uv/)；Web 工作台还需要 **Node.js 22.12+** 构建前端。

### 1. 安装并配置模型

```bash
git clone https://github.com/zed123214/kitagent.git
cd kitagent
uv sync --frozen --extra web
cp .env.example .env
```

编辑 `.env`，填写模型服务配置：

```dotenv
ANTHROPIC_API_KEY=your-api-key
AGENTRT_LLM_DEFAULT_MODEL=claude-sonnet-4-6
```

使用 GPT 时，在同一个 `.env` 中选择 OpenAI，并将模型名改为该账号可用的模型。例如：

```dotenv
AGENTRT_LLM_PROVIDER=openai
OPENAI_API_KEY=your-openai-key
AGENTRT_LLM_DEFAULT_MODEL=gpt-4.1-mini
```

官方接口使用默认地址。兼容服务可设置 `OPENAI_BASE_URL`，填写 API 根地址（例如 `https://example.com/v1`）。已启动的 Core 在重启后读取新配置，CLI 和 Web 共用该配置。

### 2. 构建工作台

```bash
cd frontend
npm ci
npm run build
cd ..
```

### 3. 启动 Core 与 Web 网关

在项目根目录打开两个终端。

**终端一 · Core**

```bash
uv run --frozen --extra web agentrt-core
```

**终端二 · Web 网关**

```bash
uv run --frozen --extra web agentrt-web
```

打开网关输出的启动链接（`http://localhost:8765/#bootstrap=…`），新建会话，即可提交第一条任务。默认使用 **Loop + Local**，工具在 Core 的工作目录中执行。

### 也可以从终端开始

Core 启动后，在另一个终端使用 CLI 或 TUI：

```bash
# 检查连接
uv run --frozen --extra web agentrt ping

# 提交任务
uv run --frozen --extra web agentrt run --goal "阅读项目结构，整理主要模块及其职责"

# 打开终端交互界面
uv run --frozen --extra web agentrt-tui
```

### 无需 API Key：体验执行引擎与跨进程恢复

运行模型 → 工具 → 模型的离线示例：

```bash
uv run --frozen --extra graph python examples/graph_offline_demo.py
```

体验 Core 重启后续接任务、复用已完成的工具结果：

```bash
uv run --frozen --extra graph-sqlite python examples/durable_recovery_demo.py
```

浏览器离线演示见[工作台说明](docs/web-workbench.md#无-api-key-的真实工具演示)。

### 选择运行模式

| 模式 | 适用场景 | 使用指南 |
| --- | --- | --- |
| **Loop + Local** | 浏览器工作台、本地开发与日常任务 | [工作台](docs/web-workbench.md) · [运行手册](RUNBOOK.md) |
| **Graph + Memory** | 显式节点编排与进程内会话续接 | [Graph 引擎](docs/graph-engine.md) |
| **Graph + SQLite + Local** | Core 重启恢复与持久化人工审批 | [恢复配置](docs/durable-recovery.md) |
| **Loop / Graph Memory + Kubernetes** | 按会话分配的容器工作区 | [沙箱部署](docs/kubernetes-sandbox.md) |

<a id="docs"></a>

## 📚 文档导航

| 我想…… | 从这里开始 |
| --- | --- |
| 使用浏览器工作台 | [Web 工作台](docs/web-workbench.md) |
| 配置并运行项目 | [运行手册](RUNBOOK.md) |
| 理解任务执行链路 | [系统架构](docs/architecture.md) · [Agent Loop](docs/agent-loop.md) |
| 使用 Graph 与故障恢复 | [Graph 引擎](docs/graph-engine.md) · [持久化恢复](docs/durable-recovery.md) |
| 部署 Kubernetes 沙箱 | [部署指南与验收复现](docs/kubernetes-sandbox.md) |
| 配置权限和会话记忆 | [工具权限](docs/tool-permissions.md) · [会话记忆](docs/session-memory.md) |
| 学习算子优化工作流 | [Equal 与 SparseFlashAttentionGrad 案例](docs/operator-optimization.md) |
| 扩展工作流程与工具 | [Skills / Subagents / MCP](docs/skills-subagents-mcp.md) |
| 开发客户端或参与贡献 | [通信协议](WIRE_PROTOCOL.md) · [贡献指南](CONTRIBUTING.md) |

## 🤝 参与贡献

欢迎通过 [Issues](https://github.com/zed123214/kitagent/issues) 分享使用场景、反馈问题，或提交 Pull Request。开发环境与检查命令见 [CONTRIBUTING.md](CONTRIBUTING.md)。

## 📄 License

[MIT](LICENSE)
