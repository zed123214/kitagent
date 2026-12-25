# 每日优化留下的测试能抓住哪些旧问题？

[返回 KitAgent](../../README.md#harness-evolution) · [English overview](../../README.en.md#harness-evolution)

**12 次单独回退，12 次都触发了对应的回归测试。** 实验覆盖 [PR #32 至 #43](https://github.com/zed123214/kitagent/compare/e57729c...60e96e3) 涉及的 10 个单元测试文件。每次从同一份合并后代码出发，在临时副本里只撤掉一个 PR 对 `src/` 的改动，保留其余修复和全部测试。

这里的分母是 12 个已知补丁。测试用例随修复一起开发，结果只说明这些已知问题再次出现时能被发现。要判断 Agent 能否解决更多新任务，还需要独立的留出任务和相同的调用预算。

## 先看一个会影响工具执行的例子

同一条模型回复要求调用 `task_list` 和 `task_get`，两次调用的 ID 却都是 `a`。旧版执行了两个工具，下一次请求中两份结果都标着 `a`。[#43](https://github.com/zed123214/kitagent/pull/43) 在拼完流式分片后检查 ID 是否唯一。这样，同一次调用的多个分片可以重复声明同一个 ID，两个独立调用却不能共用一个 ID。

用模拟的 Chat Completions 响应驱动 `AgentRunner`，在 Loop 和 Graph 上各跑两种输入、两个版本，共 8 次。下表的计数以单个引擎、单次运行为单位。

| 输入 ID | 修复前 `fd144c0` | 修复后 `60e96e3` |
| --- | --- | --- |
| `a, a` | 启动 2 个工具，结果均标为 `a` | 在执行前拒绝这一批，启动 0 个工具 |
| `a, b` | 启动 2 个工具，结果分别标为 `a, b` | 启动 2 个工具，配对保持正确 |

下面的命令单独跑[适配器的 4 项回归用例](../../tests/unit/test_openai_provider.py)，覆盖 ID 冲突、跨分片变更和合法的重复声明。完整适配器文件共 11 项，用同一套测试比较，旧版通过 8 项，修复后通过 11 项。

```bash
uv run --frozen --all-extras --dev pytest -q tests/unit/test_openai_provider.py \
  -k 'parallel_calls_reject_duplicate_ids or streamed_tool_call_id_may_repeat_but_not_change'
```

## 保持代码不变，换一套测试

旧版 `e57729c` 是 #32 合入前的主线。新版 `60e96e3` 已包含全部 12 项修复。先换测试，再换运行时，三次都只运行这批 PR 改过的 10 个测试文件。

| 运行时代码 | 测试版本 | 通过 | 失败 |
| --- | --- | ---: | ---: |
| 旧版 | 旧版 | 116 | 0 |
| 旧版 | 新版 | 125 | 34 |
| 新版 | 新版 | 159 | 0 |

## 固定新测试，每次撤掉一项修复

| PR | 合并提交 | 模块 | 回退后触发测试的情形 | 失败用例数 |
| --- | --- | --- | --- | ---: |
| [#32](https://github.com/zed123214/kitagent/pull/32) | `2d8ae69` | [会话历史](../../tests/unit/test_session_store.py) | 消息内的 Unicode 分隔符被误当成 JSONL 换行 | 3 |
| [#33](https://github.com/zed123214/kitagent/pull/33) | `e42d205` | [上下文占用](../../tests/unit/test_llm_provider.py) | 漏算缓存读写的 token，示例中的 90% 被报成 5% | 1 |
| [#34](https://github.com/zed123214/kitagent/pull/34) | `b0659a4` | [任务记录](../../tests/unit/test_task_manager.py) | 损坏记录干扰任务列表、状态更新或依赖清理 | 7 |
| [#35](https://github.com/zed123214/kitagent/pull/35) | `2b5d005` | [Skill 补全](../../tests/unit/test_skill_loader.py) | 斜杠补全的命令名或说明与实际执行文件不符 | 3 |
| [#36](https://github.com/zed123214/kitagent/pull/36) | `74c4728` | [日志写入](../../tests/unit/test_trace_writer.py) | 写入器未启动或打开、写入失败时，停止操作一直等待 | 3 |
| [#37](https://github.com/zed123214/kitagent/pull/37) | `609b3d8` | [Web 输出](../../tests/unit/test_web_projection.py) | 截断后的 UTF-8 前缀又拼上了后续片段 | 2 |
| [#38](https://github.com/zed123214/kitagent/pull/38) | `2541fe2` | [文件预览](../../tests/unit/test_sandbox_local.py) | 只需展示文件前缀，却读完整个文件 | 1 |
| [#39](https://github.com/zed123214/kitagent/pull/39) | `af70d4d` | [事件回放](../../tests/unit/test_recovery_event_contract.py) | 保留已确认事件，或修复尾行时截掉并发追加的内容 | 2 |
| [#40](https://github.com/zed123214/kitagent/pull/40) | `ded4c62` | [会话恢复](../../tests/unit/test_recovery_event_contract.py) | 将交错写入的历史误判为同一批连续记录 | 4 |
| [#41](https://github.com/zed123214/kitagent/pull/41) | `fd144c0` | [命令输出](../../tests/unit/test_sandbox_local.py) | 读取大段命令输出时没有限制单次读取量 | 1 |
| [#42](https://github.com/zed123214/kitagent/pull/42) | `7854ff3` | [CLI 日志](../../tests/unit/test_cli_trace.py) | 记录或 UTF-8 字符跨次写入时，跟踪输出丢失或解码失败 | 4（含下述 1 项） |
| [#43](https://github.com/zed123214/kitagent/pull/43) | `60e96e3` | [工具调用](../../tests/unit/test_openai_provider.py) | 同一回复内的调用 ID 冲突，或同一调用中途更换 ID | 3 |

每次回退触发的失败用例互不重叠，合起来正好是旧版代码在新版测试中失败的 34 项。**其中 1 项来自测试模拟方式变化。** #42 把模拟文件从文本流改成了字节流。旧实现收到新版模拟数据时，`test_trace_follow_keeps_records_appended_after_backlog` 的输出多了字节串标记。即便排除这项，#42 仍有 3 项失败，12 次回退的检出结论不变。

[#39 的性能对照](https://github.com/zed123214/kitagent/pull/39) 单独测量了 Python 分配峰值。日志含 32,768 行，每行是紧凑 JSON，字段为递增的 `event_seq`、`type="token.delta"`、`run_id="test"` 和 1,024 个 ASCII 字符 `x` 构成的 `text`。调用 `replay_events(path, after_event_seq=32767)`，核对只返回最后一条。预热一次后用 `tracemalloc` 测 3 次取中位数，`74c4728` 为 118.722 MiB，`60e96e3` 为 0.508 MiB。两版都扫描整份日志。这个数字仅覆盖回放调用期间的 Python 分配，不包含进程总内存或文件生成开销。

## 离线复现 12 次回退

在 Linux 或 WSL2 的完整 Git 仓库根目录运行，需要 Git、tar、uv 和 Python 3.12。本次环境为 Ubuntu 20.04、Python 3.12.13。首次安装依赖可能需要联网，测试无需模型密钥。脚本从 Git 导出临时副本，保持当前工作树不变。每行依次输出代码版本、测试版本、撤回的合并提交和失败数。出现预期的测试失败时脚本会继续，最后核对失败集合。

```bash
uv run --frozen --all-extras --dev python - <<'PY'
import os
import subprocess as sp
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

def git(*args):
    return sp.check_output(["git", *args])

old, new = "e57729c", "60e96e3"
files = git("diff", "--name-only", old, new, "--", "tests/unit").decode().splitlines()
merges = git("rev-list", "--first-parent", "--reverse", f"{old}..{new}").decode().splitlines()
assert len(files) == 10 and len(merges) == 12

def trial(code, tests, undo=None):
    with tempfile.TemporaryDirectory() as tmp:
        for archive in (git("archive", code, "src", "pyproject.toml"), git("archive", tests, "tests")):
            sp.run(["tar", "-x"], input=archive, cwd=tmp, check=True)
        if undo:
            patch = git("diff", undo + "^1", undo, "--", "src")
            sp.run(["git", "apply", "-R"], input=patch, cwd=tmp, check=True)
        run = sp.run(
            [sys.executable, "-m", "pytest", "-q", "--tb=line", "--junitxml=report.xml", *files],
            cwd=tmp, env={**os.environ, "PYTHONPATH": str(Path(tmp) / "src")},
            stdout=sp.PIPE, stderr=sp.STDOUT, text=True,
        )
        if run.returncode not in (0, 1):
            raise RuntimeError(run.stdout)
        cases = ET.parse(Path(tmp) / "report.xml").findall(".//testcase")
        assert len(cases) == (116 if tests == old else 159), run.stdout
        assert all(c.find("error") is None and c.find("skipped") is None for c in cases), run.stdout
        failed = {(c.get("classname"), c.get("name")) for c in cases if c.find("failure") is not None}
        assert run.returncode == int(bool(failed)), run.stdout
        print(code, tests, undo[:7] if undo else "intact", len(failed), "failed", flush=True)
        return failed

assert not trial(old, old)
known = trial(old, new)
assert not trial(new, new)
seen = set()
for merge in merges:
    failed = trial(new, new, merge)
    assert failed and not (failed & seen), merge
    seen.update(failed)
assert seen == known and len(known) == 34
print("12/12 reversions detected")
PY
```
