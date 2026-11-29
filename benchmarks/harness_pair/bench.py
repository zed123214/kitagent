"""Paired live Loop vs SQLite Graph experiment. Run with Python 3.12 on Linux."""

import argparse
import asyncio
import hashlib
import json
import os
import sys
import tempfile
import time
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path

from tasks import TASKS, grade

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]
from recovery_helpers.harness import RecoveryClient, _free_port  # noqa: E402

from agent_runtime.core.app import RECOVERY_REJECTED, CoreApp  # noqa: E402
from agent_runtime.core.llm.provider import AnthropicProvider  # noqa: E402
from agent_runtime.core.tools.base import BaseTool, ToolResult  # noqa: E402
from agent_runtime.core.transport.socket_client import IpcError  # noqa: E402

MODEL = "deepseek-flash"
TOOL_LIMIT = 6
MODEL_LIMIT = 6


def append(path, record):
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(record) + "\n")
        stream.flush()
        os.fsync(stream.fileno())


def records(path):
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


class Workspace(BaseTool):
    name = "sql_workspace"
    description = (
        "Inspect the task's query.sql, replace its entire SQL text, or "
        "check it on the public sample."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["inspect", "edit", "check"]},
            "sql": {"type": "string"},
        },
        "required": ["action"],
    }

    def __init__(self, root, task, fault):
        self.root, self.task, self.fault = root, task, fault

    async def invoke(self, params):
        action = params.get("action")
        path = self.root / "query.sql"
        append(self.root / "tools", {"action": action})
        if action == "edit":
            sql = params.get("sql")
            if not isinstance(sql, str) or len(sql) > 8000:
                return ToolResult("Expected a SQL string of at most 8000 characters", is_error=True)
            path.write_text(sql, encoding="utf-8")
            append(self.root / "writes", {"sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
            crash(self.root, self.fault, "unknown")
            return ToolResult("Saved query.sql")
        if action == "inspect":
            return ToolResult(path.read_text())
        if action == "check":
            return ToolResult(grade(self.task, path.read_text(), sample_only=True))
        return ToolResult("Unknown action", is_error=True)


def crash(root, fault, boundary):
    marker = root / "crashed"
    if fault == boundary and not marker.exists():
        marker.write_text(boundary)
        os._exit(91)


class Meter:
    def __init__(self, root, fault):
        self.provider = AnthropicProvider(MODEL)
        self.root, self.fault = root, fault

    async def chat(self, messages, tool_schemas, bus, run_id, **kwargs):
        if (self.root / "writes").exists():
            crash(self.root, self.fault, "checkpoint")
        previous = records(self.root / "usage")
        if len(previous) >= MODEL_LIMIT:
            raise RuntimeError("model call budget exhausted")
        schemas = [s for s in tool_schemas if s["name"] == Workspace.name]
        assert len(schemas) == 1
        response = await self.provider.chat(messages, schemas, bus, run_id, **kwargs)
        assert response.usage is not None
        used = sum(row["requested"] for row in previous)
        append(
            self.root / "usage", {**asdict(response.usage), "requested": len(response.tool_calls)}
        )
        if used + len(response.tool_calls) > TOOL_LIMIT:
            raise RuntimeError("tool budget exhausted")
        if any(t.name != Workspace.name for t in response.tool_calls):
            raise RuntimeError("unexpected tool")
        return response


@asynccontextmanager
async def daemon(root, task, arm, fault):
    port = _free_port()
    env = {
        **os.environ,
        "AGENTRT_HOST": "127.0.0.1",
        "AGENTRT_PORT": str(port),
        "AGENTRT_ENGINE": arm,
        "AGENTRT_DATA_ROOT": str(root / "data"),
        "AGENTRT_CONFIG": str(root / "empty.toml"),
        "AGENTRT_COMPACT_THRESHOLD": "0",
        "AGENTRT_GRAPH_CHECKPOINT_BACKEND": "sqlite" if arm == "graph" else "memory",
        "AGENTRT_GRAPH_TOOL_CALL_BUDGET": str(TOOL_LIMIT),
        "AGENTRT_MAX_STEPS": str(MODEL_LIMIT),
        "AGENTRT_GRAPH_WALL_TIME_S": "90",
        "AGENTRT_PERMISSION_TIMEOUT_S": "0",
        "AGENTRT_LOG_LEVEL": "WARNING",
    }
    with (root / "daemon.log").open("ab") as log:
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            str(Path(__file__).resolve()),
            "--worker",
            task,
            fault,
            cwd=root,
            env=env,
            stdout=log,
            stderr=log,
        )
        client = RecoveryClient(port)
        try:
            for _ in range(500):
                if proc.returncode is not None:
                    raise RuntimeError(f"daemon exited during startup: {proc.returncode}")
                try:
                    await client.connect()
                    break
                except ConnectionRefusedError:
                    await asyncio.sleep(0.04)
            else:
                raise TimeoutError("daemon startup")
            yield client, proc
        finally:
            if proc.returncode is None:
                proc.kill()
            await proc.wait()
            await client.close()


async def continue_workspace(client, original_sid, schema, spec):
    created = await client.send("session.create", {"mode": "chat"})
    sid = created["session_id"]
    assert sid != original_sid
    prompt = (
        f"Continue the interrupted SQLite repair in the existing workspace. Schema: {schema}. "
        f"Requirement: {spec} Inspect query.sql, determine what remains, "
        "and check the public sample. Finish when correct."
    )
    sent = await client.send(
        "session.send_message", {"session_id": sid, "content": prompt}, timeout=90
    )
    result = await client.send("run.get_result", {"session_id": sid, "run_id": sent["run_id"]})
    return result["status"]


async def trial(root, task, arm, fault):
    schema, spec, broken, _ = TASKS[task]
    (root / "query.sql").write_text(broken)
    (root / "data").mkdir()
    (root / "empty.toml").touch()
    (root / "data/policy.toml").write_text('[always]\nsql_workspace = "allow"\n')
    prompt = (
        f"Repair query.sql in SQLite. Schema: {schema}. Requirement: {spec} "
        "Use sql_workspace to inspect, edit, then check the public sample. Finish when correct."
    )
    engine = "loop" if arm == "loop_restart" else arm
    recovery = None
    async with daemon(root, task, engine, fault) as (client, proc):
        created = await client.send("session.create", {"mode": "chat"})
        sid = created["session_id"]
        start = time.perf_counter()
        send = client.send_task("session.send_message", {"session_id": sid, "content": prompt})
        death = asyncio.create_task(proc.wait())
        try:
            await asyncio.wait({send, death}, timeout=120, return_when=asyncio.FIRST_COMPLETED)
            if (root / "crashed").exists():
                assert await asyncio.wait_for(death, 5) == 91
                recovery_start = time.perf_counter()
                usage_offset = len(records(root / "usage"))
                tool_offset = len(records(root / "tools"))
                writes_before = records(root / "writes")
                status = "interrupted"
            else:
                rid = (await asyncio.wait_for(send, 1))["run_id"]
                result = await client.send("run.get_result", {"session_id": sid, "run_id": rid})
                status = result["status"]
            elapsed = time.perf_counter() - start
        finally:
            for future in (send, death):
                future.cancel()
            await asyncio.gather(send, death, return_exceptions=True)
    restarted = status == "interrupted"
    if restarted:
        async with daemon(root, task, engine, fault) as (client, _):
            if arm == "loop_restart":
                status = await continue_workspace(client, sid, schema, spec)
            else:
                try:
                    resumed = await client.send(
                        "session.resume",
                        {
                            "session_id": sid,
                            "resume_token": created.get("resume_token") or "unsupported",
                        },
                        timeout=90,
                    )
                except IpcError as exc:
                    if arm != "loop" or exc.code != RECOVERY_REJECTED:
                        raise
                    status = "resume_unsupported"
                else:
                    rid = resumed["run_id"]
                    state = await client.send("run.get_state", {"session_id": sid, "run_id": rid})
                    if (
                        state["status"] not in {"success", "failed"}
                        and state.get("suspension_reason") != "outcome_unknown"
                    ):
                        await client.wait_event("run.finished", run_id=rid, timeout=90)
                        state = await client.send(
                            "run.get_state", {"session_id": sid, "run_id": rid}
                        )
                    status = state.get("suspension_reason") or state["status"]
            elapsed = time.perf_counter() - start
            recovery_seconds = time.perf_counter() - recovery_start
        writes_after = records(root / "writes")[len(writes_before) :]
        prior_hashes = {w["sha256"] for w in writes_before}
        duplicates = 0
        for write in writes_after:
            duplicates += write["sha256"] in prior_hashes
            prior_hashes.add(write["sha256"])
        recovery = dict(
            seconds=round(recovery_seconds, 3),
            usage_offset=usage_offset,
            actions=[r["action"] for r in records(root / "tools")[tool_offset:]],
            writes=len(writes_after),
            duplicate_writes=duplicates,
        )
    usage = records(root / "usage")
    correct = grade(task, (root / "query.sql").read_text()) == "pass"
    return dict(
        task=task,
        arm=arm,
        fault=fault,
        injected=restarted,
        status=status,
        passed=status == "success" and correct,
        hidden_pass=correct,
        seconds=round(elapsed, 3),
        model_calls=len(usage),
        tools=len(records(root / "tools")),
        writes=len(records(root / "writes")),
        usage=usage,
        recovery=recovery,
    )


async def main(args):
    if args.worker:
        task, fault = args.worker
        root = Path.cwd()
        await CoreApp(
            provider_factory=lambda _: Meter(root, fault),
            extra_tools_factory=lambda: [Workspace(root, task, fault)],
        ).run()
        return
    if args.env_file:
        from dotenv import load_dotenv

        load_dotenv(args.env_file)
    if (
        not os.getenv("ANTHROPIC_API_KEY")
        or os.getenv("ANTHROPIC_BASE_URL", "").rstrip("/") != "https://api.deepseek.com/anthropic"
    ):
        raise SystemExit("Configure DeepSeek Anthropic-compatible credentials (see README).")
    if args.repeats < 1:
        raise SystemExit("repeats must be positive")
    context = Path("~/.agentrt/context.md").expanduser()
    if context.is_file() and context.read_text(encoding="utf-8").strip():
        raise SystemExit("Use a clean benchmark account without global context.md")
    args.out.touch(exist_ok=False)
    for fault in args.faults:
        for repeat in range(args.repeats):
            for i, task in enumerate(args.tasks):
                arms = ["loop_restart" if args.workspace_restart else "loop", "graph"]
                if (repeat + i) % 2:
                    arms.reverse()
                for arm in arms:
                    with tempfile.TemporaryDirectory(prefix="kitagent-bench-") as temp:
                        row = await trial(Path(temp), task, arm, fault)
                    row.update(repeat=repeat + 1, model=MODEL)
                    append(args.out, row)
                    print(
                        task, arm, fault, row["status"], row["passed"], row["seconds"], flush=True
                    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--worker", nargs=2, help=argparse.SUPPRESS)
    parser.add_argument("--env-file", type=Path)
    parser.add_argument("--tasks", nargs="+", choices=TASKS, default=list(TASKS))
    parser.add_argument(
        "--faults",
        nargs="+",
        choices=["none", "unknown", "checkpoint"],
        default=["none", "unknown", "checkpoint"],
    )
    parser.add_argument(
        "--workspace-restart",
        action="store_true",
        help="Compare a fresh Loop session retaining query.sql against same-run Graph resume",
    )
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--out", type=Path, default=Path("paired-results.jsonl"))
    asyncio.run(main(parser.parse_args()))
