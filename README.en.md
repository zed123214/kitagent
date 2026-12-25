<div align="center">

<h1>KitAgent</h1>

<p><strong>An open-source coding agent harness for kernel development</strong><br />Edit a kernel, check its outputs, and benchmark it against a baseline in one session.</p>

<p>
  <a href="https://github.com/zed123214/kitagent/actions/workflows/ci.yml"><img src="https://github.com/zed123214/kitagent/actions/workflows/ci.yml/badge.svg" alt="CI" /></a>
  <a href="https://www.python.org/"><img src="https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white" alt="Python 3.12" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-F5C542" alt="MIT License" /></a>
  <a href="docs/kubernetes-sandbox.md"><img src="https://img.shields.io/badge/K8s%20M2-442%2F442-326CE5" alt="Kubernetes sandbox M2 acceptance: 442/442" /></a>
  <a href="benchmarks/harness_pair/workspace-restart.md"><img src="https://img.shields.io/badge/Checkpoint%20resume-6%2F6-087F5B" alt="Graph resumed and completed 6/6 runs after the tool returned" /></a>
</p>

[中文](README.md) · **English**

[Quick start](#quick-start) · [Candidate selection](#operator-workflow) · [Ascend C kernels](#operator-demo) · [Runtime architecture](#architecture) · [Harness evolution](#harness-evolution)

</div>

<a id="demo"></a>

## Workbench demo

Follow a Python `Equal` kernel through a scalar-broadcast optimization, 75 correctness checks, and paired CPU benchmarks. Model responses are scripted for this demo. File edits, tests, and timings run locally.

![KitAgent operator demo: implement Equal, approve tests, compare measured performance, and export the report](docs/assets/equal-operator-demo.gif)

[Run locally](docs/web-workbench.md#无-api-key-的真实工具演示) · [Full-resolution screenshot](docs/assets/equal-operator-overview.png) · [Video](https://raw.githubusercontent.com/zed123214/kitagent/main/docs/assets/equal-operator-demo.webm)

<details>
<summary><strong>Tool calls and permissions · inspect an approval request</strong></summary>

![KitAgent approval view: inspect the pending tool and arguments, then approve or reject](docs/assets/equal-operator-approval.png)

Choose Read-only, Ask as needed, or Auto-approve for a session. View and revoke remembered tool grants from the permission menu.

</details>

<details>
<summary><strong>Correctness and benchmarks · inputs, sampling, and raw results</strong></summary>

| Question | What to inspect |
| --- | --- |
| What changed? | The implementation written to `operators/equal_<run_id>.py` handles equal lengths, a left scalar, and a right scalar separately. The reference uses modulo indexing for each element. |
| Are the outputs correct? | `check.py` runs 75 cases covering broadcasting in both directions, empty inputs, NaN, incompatible lengths, and fixed-seed random inputs. |
| Which shapes benefit? | Two equal-length inputs (1,024 and 65,536 elements) and one right-scalar broadcast (65,536 vs. 1) each get three warmups. The script alternates execution order and reports the median of nine samples per implementation, including output list allocation. |
| Can I check the numbers? | `benchmarks/<run_id>.json` stores the environment and raw samples. `reports/<run_id>.md` uses the successful tool output from that run. |

[Candidate, reference, and benchmark code](src/agent_runtime/web/demo_operator.py)

</details>

<a id="operator-workflow"></a>

## Benchmark and select kernel candidates

This runnable example reads two archived SparseFlashAttentionGrad experiments on Ascend 910B3. Each candidate has its own paired baseline. The first partition ran slower in both execution orders, so the graph advances to the next candidate. Redistributing the reductions improved both timings and sent the revised candidate to human review.

![Operator candidate workflow from correctness and benchmarking to review, retry, or baseline retention](docs/assets/operator-workflow-en.png)

[Edit the draw.io source](docs/assets/operator-workflow-en.drawio)

<details>
<summary>Implementation details · routing, checkpoints, and approval</summary>

| Workflow step | Implementation | What you see |
| --- | --- | --- |
| Stateful workflow | `StateGraph` stores phase, candidate index, decision history, and selected version | Results and rejected candidates remain in state |
| Conditional routing | Correctness and performance select the next node | Failed correctness skips timing; regressions trigger diagnosis |
| Iteration and termination | `max_attempts` bounds candidate evaluation | Exhausted attempts retain the baseline and produce a report |
| Review and resume | `interrupt()` pauses; `Command(resume=...)` supplies the decision | Approval delivers the candidate; rejection retains the baseline |
| Checkpointing | `InMemorySaver` holds in-process state by `thread_id` | Resume at review with completed evaluations preserved |
| Tools and observability | The KitAgent Graph engine invokes the workflow tool; the business graph emits node updates | Follow runtime and business stages, then export a JSON report |

</details>

**Run the complete workflow:**

```bash
uv run --frozen --extra graph python examples/operator_workflow_demo.py --review approve --output operator-report.json
```

Use `--review reject` to exercise rejection, or `--max-attempts 1` to exercise early termination and baseline retention. The `--review` option supplies the decision used to resume this demonstration's review checkpoint.

The JSON report records paired timings for each candidate, the source of the measurements, the review decision, and the selected version.

[State machine source](examples/operator_workflow_demo.py) · [Branch and recovery tests](tests/unit/test_operator_workflow_demo.py) · [KitAgent Graph engine](docs/graph-engine.md)

<a id="operator-demo"></a>

## Ascend C engineering cases

These results come from Ascend C acceptance tests and device experiments. Equal illustrates how to validate a broadcast implementation. SparseFlashAttentionGrad shows how a seemingly balanced partition can still delay the pipeline.

### Host tiling and device-side broadcasting in Equal

Equal compares corresponding tensor values and returns BOOL. Inputs shaped `[2,1]` and `[1,3]` produce `[2,3]`. Address mapping lets each output tile read the corresponding values from the original inputs.

**Precompute repeated indexing work.** On the Host, merge adjacent axes with matching broadcast patterns and calculate strides. The kernel locates a contiguous segment, then compares its elements in batches.

**Reuse what you load.** Choose tile sizes from dtype and the UB on-chip memory budget. Account for inputs, outputs, and scratch space. Cache scalars, broadcast planes, and reusable tail rows; assign output regions across cores.

**Test numerical behavior.** Cover NaN, signed zero, and infinities. Compare INT64 through its high and low 32-bit components to retain all integer information. Connect validation, execution, and output handling through ACLNN.

| Stage | Method | Result |
| --- | --- | --- |
| Specification and baseline | Define behavior with broadcast examples and special values. | Input/output contract, CPU reference, and test matrix. |
| Tiling and kernel | Precompute indexing on the Host; compare and reuse tiles on the device. | Axis compression, multicore tiling, vector comparison, and buffer reuse. |
| Validation and delivery | Freeze a version, compare outputs, and collect per-case results. | **306/306 correctness passes**; code merged through [cann/ops-math PR #5425](https://gitcode.com/cann/ops-math/pull/5425/discuss). |

### SparseFlashAttentionGrad: balance the complete pipeline

Sparse Attention backward computes `dQ / dK / dV` alongside index processing, coefficients, and gradient accumulation. Plan when each block becomes ready, which core consumes it, and where reductions finish.

**Batch repeated-index counts.** Indices `[2,0,2,3]` have counts `[1,0,2,1]` for keys `[0,1,2,3]`. Preserve each occurrence in the gradient. Sorting and cumulative-boundary differences provide a batch approach to counting.

**Separate computation and coordination.** AIC matrix cores perform matrix multiplication. AIV vector cores handle counts, coefficients, and readiness aggregation. Plot production, publication, waits, and gradient work on a timeline.

![A repeated key contributes twice as AIC and AIV compute the gradients](docs/assets/sfag-index-flow.en.svg)

<details>
<summary>Device trace across five matrix and ten vector cores</summary>

![Device trace across five matrix and ten vector cores](docs/assets/sfag-device-trace.en.svg)

</details>

**Balance all work assigned to each core.** A 512-row split of `128 / 128 / 128 / 64 / 64` also needs to account for dK / dV reductions. A short-slab core can finish last when it has more reduction work.

<details>
<summary>Inspect the measured exit times for all five cores</summary>

![Inspect the measured exit times for all five cores](docs/assets/sfag-core-exits.en.svg)

In capture 2, cohort 0 of the initial prototype, the last short-slab core exited 36.14 μs after the last long-slab core. The chart uses timestamps from the instrumented run. The timings below compare complete uninstrumented kernels.

</details>

<a id="five-tiling-demo"></a>

![Five-slab tiling animation: partition 512 rows, locate the short-core reduction tail, redistribute reductions, and compare both measurement orders](docs/assets/five-tiling-demo.en.gif)

**Watch the five-slab workflow:** split 512 rows → locate the tail → share reductions with long-slab cores → compare both orders.

[Static results](docs/assets/five-tiling-demo.en.png) · [Animation source](scripts/render_five_tiling.py)

The following 910B3 five-slab prototype experiment shows how measurements guide the next edit:

| Iteration | Observation | Method |
| --- | --- | --- |
| Initial split | Time rose **4.76% / 1.47%** in the two orders, with the dK / dV tail on short-slab cores. | Account for query work and gradient reductions together. |
| Revised ownership | **280.17 → 258.99 μs** forward; **275.31 → 259.71 μs** reverse. | Redistribute reductions; time fell **7.56% / 5.67%**. |
| Integration checks | R5 produced **56 FP16 correctness reports and 112 poison checks** on 910B4 / CANN 8.5.0. | Check complete gradients, output writes, and input immutability. |

Locate the tail, redistribute query and reduction work together, then compare under matching conditions. Start the next iteration from the updated timeline.

### Four optimization steps from these cases

| Step | Question | Action |
| --- | --- | --- |
| **① Measure** | Where does execution spend its time? | Establish a baseline and inspect profiling timelines for compute, transfers, and waits. |
| **② Reduce transfers** | How often is the same data read or written? | Fuse adjacent computation, tile to fit on-chip memory, and reuse inputs and intermediate results. |
| **③ Schedule work** | Which cores are busy, and which are waiting? | Assign matrix and vector work, overlap transfers with computation, and balance the full workload. |
| **④ Compare** | What changed after the edit? | Check reference outputs, repeat matched baseline/candidate measurements, and choose the next experiment. |

For related research, Kernel Forge records candidate validation results and baseline timings. AscendOptimizer removes individual optimizations and measures the device impact to identify reusable changes. [Kernel Forge](https://arxiv.org/abs/2607.24762) · [AscendOptimizer](https://arxiv.org/abs/2603.23566)

Further reading: Xiaolin Coding's [Star Cup operator-optimization walkthrough](https://mp.weixin.qq.com/s/Sr8wVJQw0Pt6xZSOtdHp2w) explains data movement, tiling, reuse, and task allocation.

### Run the workflow in KitAgent

Provide source, specifications, a reference implementation, and test commands. Continue analysis, edits, and validation in one session. Inspect tool output, handle approvals, and export the run report.

| Turn | Agent task | What you review |
| --- | --- | --- |
| **Understand** | Explain inputs, outputs, dependencies, and build/test entry points. | Computation steps, validation commands, and a correct baseline. |
| **Diagnose** | Read profiling and compare algorithms, transfers, and task mappings. | Time distribution, a hypothesis, and candidate changes. |
| **Experiment** | Implement a candidate and run correctness checks and paired timing. | Code diff, per-case results, and before/after times. |
| **Iterate** | Keep or revise the candidate, then run integration checks. | Delivery version, experiment conclusions, and run report. |

<details>
<summary><strong>Copy this task to start an optimization</strong></summary>

```text
Help optimize the operator in this workspace.

Read its specification, source, and reference implementation.
Map inputs, outputs, dependencies, build commands, and tests.
Establish correctness and performance baselines.

Find time spent in computation, transfers, indexing, and waits.
Choose one optimization, explain the overhead it addresses,
preserve the baseline, and implement the candidate.

Check outputs on identical inputs. Repeat measurements in
baseline→candidate and candidate→baseline order.
Summarize the code changes, correctness, and timing differences.
Use the results to choose the next experiment and write a report.
```

For larger tasks, use [Subagents](docs/skills-subagents-mcp.md) to study algorithms, pipelines, and tests. Let the lead task schedule device measurements and integrate the changes. Save repeatable steps as Skills.

</details>

**Ready for your first experiment?** [Launch the workbench](#quick-start) and bring your own task. Give KitAgent a [**⭐ Star**](https://github.com/zed123214/kitagent) to support the project and find it again for your next experiment.

<a id="features"></a>

## ✨ Features

### One Core, three interfaces

Chat, approve calls, and inspect reports in the **Web workbench**. Submit tasks and integrate scripts through the **CLI**, or work in the terminal with the **Textual TUI**. All three interfaces share the runtime protocol, with Core managing task and session state.

The Web gateway maintains its Core connection, so you can refresh the browser and keep following an active task.

### Execution you can inspect

Follow streaming responses and a tool timeline to see which tools ran, their inputs, outputs, and timing. Each run records events in `events.jsonl` for replay; correlation IDs connect parent and child tasks.

Export a run report with the conclusion, tool output, and approval records for review or sharing.

### Collaboration and tool approval

Add requirements and adjust direction through multi-turn conversation. Use approval cards to decide whether a tool should run, remember a tool grant for the session, or revoke it from the permission menu.

Built-in tools and MCP tools share registration, argument validation, permission policies, and execution records.

### Session memory and extensions

Keep conversation history, long-term notes, and compact summaries across turns. Package workflows as Markdown **Skills**, connect external tools through **MCP**, and delegate independent work to **Subagents** with their own contexts.

### Engine choice and durable recovery

The default Loop engine runs the model and tools. The optional Graph engine uses LangGraph for explicit workflows. With **Graph + SQLite + Local**, save checkpoints and approval interrupts, resume after a Core restart, and reuse recorded tool results.

### Kubernetes workspaces per session

Use **Local** tools for development, or enable **Kubernetes Sandbox** to create a Pod on demand for each session. Turns and subagents within a session share the workspace, with resource limits, network policies, idle reclamation, and cleanup on close.

<a id="architecture"></a>

## 🏗️ Architecture

![KitAgent architecture: Web, CLI, and TUI connect to Core, sharing engines, tools, permissions, and events across model providers, Local and Kubernetes environments, and extensions](docs/assets/architecture.en.svg)

<p align="center">
  <a href="docs/assets/architecture.en.png">High-resolution PNG</a> · <a href="docs/assets/architecture.drawio">Editable draw.io source</a> · <a href="docs/architecture.md">Architecture details</a>
</p>

**Follow a task:** submit a goal → Core creates a run → engine calls the model → approve and execute tools → stream events → commit the session result.

| Layer | Technology and responsibility |
| --- | --- |
| **Interfaces** | React 19, TypeScript, assistant-ui, Textual; Web, CLI, and TUI. |
| **Transport** | FastAPI and WebSocket; the gateway connects to Core through JSON-RPC 2.0 / NDJSON TCP. |
| **Runtime** | Python 3.12, asyncio, Pydantic v2; sessions, tasks, permissions, and events. |
| **Engines** | Loop and Graph share the same model, tool, and session interfaces. |
| **Model integration** | Core supports Anthropic Messages and OpenAI Chat Completions with server-side model and API key configuration. |
| **Tool environments** | Local / Kubernetes; command execution and file operations. |
| **Storage and extensions** | JSONL, Markdown, SQLite; replay, memory, recovery, Skills, and MCP. |

## 📊 Measured Results

### How does a task finish after Core crashes?

Across 24 SQL repair trials, a fresh Loop session inspected the retained workspace, while Graph + SQLite resumed the original run from its checkpoint. Both used the same three tasks and `deepseek-flash`, with one call budget spanning the crash. A task counted as complete when the run succeeded and the SQL passed the hidden tests.

| When Core exited | Fresh Loop session with retained files | Graph resuming the original run |
| --- | --- | --- |
| After the file write and tool return | 5/6 completed, with 2 additional edits across the trials | **6/6 completed** with no further writes |
| After the file write, before the tool returned | **6/6 completed** by reading the file and checking the public sample | 6/6 suspended with `outcome_unknown` pending confirmation of the write |

After a confirmed tool return, Graph recovery used **1,463 fewer tokens** (input plus output) and took **4.44 seconds less** on average, including Core restart. When the tool had yet to return, the fresh Loop session could independently verify the saved SQL against the public sample.

[Method, per-trial data, and reproduction commands →](benchmarks/harness_pair/workspace-restart.md)

### Kubernetes sandbox validation

Sandbox validation completed on **September 9, 2026**, using **single-node kind / Kubernetes v1.36.4 / Cilium 1.20.1**, an offline provider, and preloaded images.

| Check | Result |
| --- | --- |
| **Cluster acceptance** | M1 **13/13**, M2 **442/442**, across 12 experiment categories. |
| **Concurrent session isolation** | **20** sessions, **200** cross-session read/write probes, **0** leaks. |
| **Creation and cleanup** | **100/100** completed, **0** resources left at the end. |
| **Sandbox cold start** | **3.52 s** p95 to Ready, 30 serial samples. |
| **Execution overhead after Ready** | **19.26 ms** p95, 100 samples; Core duration minus Worker command duration. |

[Sandbox configuration and validation walkthrough →](docs/kubernetes-sandbox.md#构建渲染与后续验收)

<a id="harness-evolution"></a>

## How daily fixes improve the agent harness

**Would the tests catch yesterday’s bug if a new patch brought it back?** Starting from the same [snapshot after 12 PRs merged](https://github.com/zed123214/kitagent/compare/e57729c...60e96e3), we reversed one PR’s runtime changes at a time while keeping the tests fixed. The intact version passed all **159 relevant tests**. **All 12 reversions triggered the corresponding regression tests.**

A daily Codex task runs outside KitAgent. It checks `main` and open PRs, picks one small module, reproduces a failure in an isolated worktree, adds a regression test, and checks the patch against the baseline. It opens a PR only for a worthwhile change that passes validation. A maintainer decides whether to merge. **Once the PR merges, future runs inherit both the fix and the regression tests.**

| Problem | Change | Before and after |
| --- | --- | --- |
| [Two tool calls shared an ID](https://github.com/zed123214/kitagent/pull/43), making the results ambiguous. | Check call IDs within each response and reject the entire batch on a conflict. | With mocked responses, each engine (Loop and Graph) started **2 tools before the fix and 0 after** for duplicate IDs. Both still started 2 for distinct IDs. |
| [A reconnect needed just the last event](https://github.com/zed123214/kitagent/pull/39), yet replay kept the entire log in memory. | Validate every line and retain only events after the cursor. | Replaying the last of 32,768 events reduced peak Python allocations from **118.722 MiB** to **0.508 MiB**. |

[Per-PR results and offline reproduction →](benchmarks/harness_regression/README.md)

<details>
<summary><strong>What would recursive self-improvement (RSI) require?</strong></summary>

This experiment measures detection of known regressions. Today, Codex updates KitAgent’s runtime and tests while the model weights stay fixed.

An experiment inspired by [STOP](https://arxiv.org/abs/2310.02304) could ask **whether KitAgent can improve its own repair strategy**. Package the diagnostic steps as a [Skill](docs/skills-subagents-mcp.md#skills) and let KitAgent revise it using records of failed repairs. Compare both versions on the same held-out tasks with a fixed model and tool-call budget. If the new Skill solves more tasks as judged by hidden tests and still passes the regression suite, use it in the next round to make repairs and propose its successor.

</details>

<a id="quick-start"></a>

## 🚀 Quick Start

Run these commands in **Bash on Linux / WSL2**. Install **Python 3.12** and [uv](https://docs.astral.sh/uv/). The Web workbench also needs **Node.js 22.12+** to build its frontend.

### 1. Install and configure the model

```bash
git clone https://github.com/zed123214/kitagent.git
cd kitagent
uv sync --frozen --extra web
cp .env.example .env
```

Edit `.env` with your model configuration:

```dotenv
ANTHROPIC_API_KEY=your-api-key
AGENTRT_LLM_DEFAULT_MODEL=claude-sonnet-4-6
```

To use GPT, select OpenAI in the same `.env` and set the model to one available to your account.

```dotenv
AGENTRT_LLM_PROVIDER=openai
OPENAI_API_KEY=your-openai-key
AGENTRT_LLM_DEFAULT_MODEL=gpt-4.1-mini
```

The default endpoint is OpenAI. For a compatible service, set `OPENAI_BASE_URL` to its API root (for example, `https://example.com/v1`). Restart Core to apply changes to both the CLI and the web workbench.

### 2. Build the workbench

```bash
cd frontend
npm ci
npm run build
cd ..
```

### 3. Start Core and the Web gateway

Open two terminals in the repository root.

**Terminal one · Core**

```bash
uv run --frozen --extra web agentrt-core
```

**Terminal two · Web gateway**

```bash
uv run --frozen --extra web agentrt-web
```

Open the gateway's startup link (`http://localhost:8765/#bootstrap=…`), create a session, and submit your first task. The default is **Loop + Local**, with tools running in Core's working directory.

### Prefer the terminal?

With Core running, use the CLI or TUI in another terminal:

```bash
# Check the connection
uv run --frozen --extra web agentrt ping

# Submit a task
uv run --frozen --extra web agentrt run --goal "Read the project structure and summarize the main modules"

# Open the terminal interface
uv run --frozen --extra web agentrt-tui
```

<details>
<summary><strong>No API key needed: try the engine and cross-process recovery</strong></summary>

Run the offline model → tool → model example:

```bash
uv run --frozen --extra graph python examples/graph_offline_demo.py
```

Resume a task after a Core restart and reuse completed tool results:

```bash
uv run --frozen --extra graph-sqlite python examples/durable_recovery_demo.py
```

For an offline browser demo, see the [workbench guide](docs/web-workbench.md#无-api-key-的真实工具演示).

</details>

### Choose a runtime mode

| Mode | Use case | Guide |
| --- | --- | --- |
| **Loop + Local** | Web workbench, local development, and everyday tasks | [Workbench](docs/web-workbench.md) · [Runbook](RUNBOOK.md) |
| **Graph + Memory** | Explicit node orchestration and in-process session continuation | [Graph engine](docs/graph-engine.md) |
| **Graph + SQLite + Local** | Core restart recovery and durable human approval | [Recovery](docs/durable-recovery.md) |
| **Loop / Graph Memory + Kubernetes** | Container workspaces per session | [Sandbox deployment](docs/kubernetes-sandbox.md) |

<a id="docs"></a>

## 📚 Documentation

| I want to… | Start here |
| --- | --- |
| Use the browser workbench | [Web workbench](docs/web-workbench.md) |
| Configure and run the project | [Runbook](RUNBOOK.md) |
| Follow task execution | [Architecture](docs/architecture.md) · [Agent Loop](docs/agent-loop.md) |
| Use Graph and recovery | [Graph engine](docs/graph-engine.md) · [Durable recovery](docs/durable-recovery.md) |
| Deploy Kubernetes sandboxes | [Deployment and validation](docs/kubernetes-sandbox.md) |
| Configure permissions and memory | [Tool permissions](docs/tool-permissions.md) · [Session memory](docs/session-memory.md) |
| Extend workflows and tools | [Skills / Subagents / MCP](docs/skills-subagents-mcp.md) |
| Build a client or contribute | [Wire protocol](WIRE_PROTOCOL.md) · [Contributing](CONTRIBUTING.md) |

## 🤝 Contributing

Share use cases, report bugs through [Issues](https://github.com/zed123214/kitagent/issues), or open a pull request. See [CONTRIBUTING.md](CONTRIBUTING.md) for development setup and checks.

Want an AI agent for your own development tasks? Give KitAgent a [**⭐ Star**](https://github.com/zed123214/kitagent) and share your experiments or use cases in Issues.

## 📄 License

[MIT](LICENSE)
