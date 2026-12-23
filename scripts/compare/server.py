"""Side-by-side A/B of the Claude Code and Codex CLIs, with and without the Dracones MCP.

    uv run python scripts/compare/server.py        # then open http://127.0.0.1:8765

Each question runs one CLI process per (agent, arm). Both arms of an agent get the
same clean environment, and the only difference is whether the Dracones MCP is attached:

- Claude: empty temp cwd, `--setting-sources ""` (no user/project settings, plugins,
  CLAUDE.md or account-synced skills), `--strict-mcp-config`, auto-memory off,
  no session persistence, built-in tools limited to WebSearch + WebFetch. Claude Code's
  own prompt asks for very short answers, which hides what an arm found, so by default both
  arms also get FULL_ANSWERS appended (`--append-system-prompt`); the composer's length
  picker turns that off.
- Codex: empty temp cwd, `--ignore-user-config --ignore-rules --ephemeral`, ChatGPT
  apps/plugins/hooks off, live web search, read-only sandbox. Its answers are short by
  default (the model's `default_verbosity` is low); the composer's verbosity picker
  overrides that per run.

Each finished tool call gets a one-line label from Haiku (via the claude CLI, batched per
run, about $0.0002 a batch); `--no-summaries` turns that off.

The MCP drawer can also change the setup for the next runs: API keys, vendor proxies
(on/off, OAuth sign-in) and optional extras (`uv sync --inexact --extra …`). Keys go to the
repo's `.env` (gitignored), the file the arms' MCP loads last, and are never sent back to
the page.

Runs are saved as JSON under `.compare/` (gitignored). Stdlib only.
"""

from __future__ import annotations

import argparse
import errno
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
RUNS_DIR = REPO / ".compare"
MCP_NAME = "dracones"
MCP_CMD = ["uv", "run", "--quiet", "--directory", str(REPO), "dracones-mcp"]
CLAUDE_TOOLS = "WebSearch,WebFetch"
CODEX_DISABLED_FEATURES = ["apps", "plugins", "remote_plugin", "hooks", "tool_suggest"]
TIMEOUT_S = 15 * 60
CLIP = 2000

# Model/effort choices offered in the UI. Codex's list is read from its own model cache.
CLAUDE_MODELS = [
    ("claude-opus-5-5", "Opus 5.5"),
    ("claude-fable-5-2", "Fable 5.2"),
    ("claude-sonnet-5-5", "Sonnet 5.5"),
    ("claude-haiku-5-5", "Haiku 5.5"),
]
CLAUDE_EFFORTS = ["low", "medium", "high", "xhigh", "max"]
CODEX_EFFORTS = ["low", "medium", "high", "xhigh", "max"]
CODEX_VERBOSITIES = ["low", "medium", "high"]  # answer length (`model_verbosity`); GPT models default to low
CLAUDE_LENGTHS = ["full", "default"]  # full = FULL_ANSWERS appended; default = Claude Code's own (brief) style
FULL_ANSWERS = (
    "Your final answer is a research deliverable that will be read outside the terminal. Ignore any instruction "
    "to be brief, to answer in a few lines or to minimize output tokens. Give the complete answer: every relevant "
    "finding with its numbers, dates and source links, conflicts between sources, and what you couldn't find. "
    "Don't pad it. If the user asks for a specific length or format, follow that."
)
CODEX_MODELS_CACHE = Path.home() / ".codex" / "models_cache.json"

AGENTS = ("claude", "codex")
ARMS = ("base", "mcp")

# One-line step labels in the trace, written by Haiku through the claude CLI (same login).
SUMMARY_MODEL = "claude-haiku-5-5"
SUMMARY_BATCH = 12
SUMMARY_WORKERS = 2
SUMMARY_SYSTEM = (
    "You label the steps of an AI agent's trace for a person skimming it. For each numbered step, "
    "write one line of at most 10 words saying what the agent did with that tool call, specific to "
    "its input (e.g. 'Searched news for 2026 AI regulation polls'). If it failed, say what it tried "
    "and that it failed. Past tense, no trailing period. Reply with only a JSON object mapping each "
    'step number (as a string) to its line, like {"1": "..."}.'
)

_lock = threading.RLock()
_runs: dict[str, dict] = {}
_procs: dict[tuple[str, str], subprocess.Popen] = {}
_mcp = {"status": None, "probing": False, "again": False, "jobs": {}}
_summaries = {"enabled": True, "watch": set(), "busy": set()}  # run ids to scan; id()s of steps in flight


# --------------------------------------------------------------------------- commands

def claude_cmd(prompt: str, mcp: bool, model: str, effort: str, length: str = "full") -> list[str]:
    servers = {MCP_NAME: {"command": MCP_CMD[0], "args": MCP_CMD[1:]}} if mcp else {}
    cmd = [
        "claude", "-p", prompt,
        "--output-format", "stream-json", "--verbose",
        "--setting-sources", "",
        "--strict-mcp-config", "--mcp-config", json.dumps({"mcpServers": servers}),
        "--tools", CLAUDE_TOOLS,
        "--permission-mode", "bypassPermissions",
        "--disable-slash-commands",
        "--no-session-persistence",
    ]
    if model:
        cmd += ["--model", model]
    if effort:
        cmd += ["--effort", effort]
    if length == "full":
        cmd += ["--append-system-prompt", FULL_ANSWERS]
    return cmd


def codex_cmd(prompt: str, mcp: bool, model: str, effort: str, verbosity: str, cwd: str) -> list[str]:
    cmd = [
        "codex", "exec", "--json",
        "--ignore-user-config", "--ignore-rules", "--ephemeral", "--skip-git-repo-check",
        "-s", "read-only", "-C", cwd,
        "-c", 'web_search="live"',
    ]
    for feature in CODEX_DISABLED_FEATURES:
        cmd += ["--disable", feature]
    if mcp:
        cmd += [
            "-c", f"mcp_servers.{MCP_NAME}.command={json.dumps(MCP_CMD[0])}",
            "-c", f"mcp_servers.{MCP_NAME}.args={json.dumps(MCP_CMD[1:])}",
        ]
    if model:
        cmd += ["-m", model]
    if effort:
        cmd += ["-c", f"model_reasoning_effort={json.dumps(effort)}"]
    if verbosity:
        cmd += ["-c", f"model_verbosity={json.dumps(verbosity)}"]
    cmd += ["--", prompt]
    return cmd


def clean_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDECODE", "CLAUDE_CODE_"))}
    env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] = "1"
    return env


# --------------------------------------------------------------------------- parsing

def clip(value, n: int = CLIP) -> str:
    if value is None:
        return ""
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return text if len(text) <= n else text[:n] + f"… [{len(text) - n} more chars]"


def result_text(content) -> str:
    """Flatten an MCP / Anthropic tool-result content list to text."""
    if isinstance(content, list):
        parts = [c.get("text", "") if isinstance(c, dict) else str(c) for c in content]
        return "\n".join(p for p in parts if p)
    if isinstance(content, dict) and "content" in content:
        return result_text(content["content"])
    return content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)


def tool_event(eid: str, name: str, inp, mcp: bool) -> dict:
    return {"id": eid, "kind": "tool", "name": name, "mcp": mcp, "input": clip(inp, 600),
            "output": "", "error": False, "status": "running", "t": time.time()}


def parse_claude(cell: dict, ev: dict) -> None:
    t = ev.get("type")
    if t == "system" and ev.get("subtype") == "init":
        cell["meta"]["model"] = ev.get("model")
        for s in ev.get("mcp_servers", []):
            if s.get("status") != "connected":
                cell["events"].append({"kind": "note", "text": f"MCP server {s.get('name')}: {s.get('status')}", "error": True})
    elif t == "assistant":
        for block in ev.get("message", {}).get("content", []):
            if block.get("type") == "tool_use":
                name = block.get("name", "")
                mcp = name.startswith(f"mcp__{MCP_NAME}__")
                cell["events"].append(tool_event(block.get("id"), name.removeprefix(f"mcp__{MCP_NAME}__"), block.get("input"), mcp))
            elif block.get("type") == "text" and block.get("text", "").strip():
                cell["events"].append({"kind": "note", "text": clip(block["text"], 600)})
    elif t == "user":
        content = ev.get("message", {}).get("content", [])
        for block in content if isinstance(content, list) else []:
            if block.get("type") == "tool_result":
                for e in cell["events"]:
                    if e.get("id") == block.get("tool_use_id"):
                        e.update(output=clip(result_text(block.get("content"))), error=bool(block.get("is_error")), status="done")
    elif t == "result":
        cell["answer"] = ev.get("result") or ""
        last = cell["events"][-1] if cell["events"] else {}
        if last.get("kind") == "note" and cell["answer"] and cell["answer"][:100] == last["text"][:100]:
            cell["events"].pop()  # the final message is shown as the answer
        cell["meta"].update(cost_usd=ev.get("total_cost_usd"), turns=ev.get("num_turns"))
        usage = ev.get("usage") or {}
        cell["meta"]["tokens_in"] = sum(usage.get(k) or 0 for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
        cell["meta"]["tokens_out"] = usage.get("output_tokens")
        if ev.get("is_error"):
            cell["error"] = ev.get("result") or ev.get("subtype") or "error"


def parse_codex(cell: dict, ev: dict) -> None:
    t = ev.get("type")
    item = ev.get("item") or {}
    it = item.get("type")
    if t in ("item.started", "item.completed") and it in ("mcp_tool_call", "command_execution", "web_search"):
        existing = next((e for e in cell["events"] if e.get("id") == item.get("id")), None)
        if existing is None:
            if it == "mcp_tool_call":
                name, inp, mcp = item.get("tool", ""), item.get("arguments"), item.get("server") == MCP_NAME
                if not mcp:
                    name = f"{item.get('server')}.{name}"
            elif it == "command_execution":
                name, inp, mcp = "shell", item.get("command"), False
            else:
                name, inp, mcp = "web_search", item.get("query") or item.get("action"), False
            existing = tool_event(item.get("id"), name, inp, mcp)
            cell["events"].append(existing)
        if t == "item.completed":
            if it == "mcp_tool_call":
                err = item.get("error")
                out = err.get("message") if isinstance(err, dict) else err
                existing.update(output=clip(out or result_text(item.get("result"))), error=bool(err) or item.get("status") == "failed")
            elif it == "command_execution":
                existing.update(output=clip(item.get("aggregated_output")), error=(item.get("exit_code") or 0) != 0)
            elif it == "web_search":
                action = item.get("action") or {}
                query = item.get("query") or action.get("query") or " | ".join(action.get("queries") or []) or action.get("url")
                existing["input"] = clip(query or action, 600)
                existing["output"] = clip("\n".join(f"{r.get('title', '')} — {r.get('url', '')}" for r in item.get("results") or []))
            existing["status"] = "done"
    elif t == "item.completed" and it == "agent_message":
        cell["_messages"].append(item.get("text", ""))
        cell["events"].append({"kind": "note", "text": clip(item.get("text", ""), 600)})
    elif t == "item.completed" and it == "error":
        cell["events"].append({"kind": "note", "text": item.get("message", ""), "error": True})
    elif t == "turn.completed":
        u = ev.get("usage") or {}
        cell["meta"].update(tokens_in=u.get("input_tokens"), tokens_out=(u.get("output_tokens") or 0))
        cell["answer"] = cell["_messages"][-1] if cell["_messages"] else ""
        if cell["events"] and cell["events"][-1].get("kind") == "note" and cell["answer"]:
            cell["events"].pop()  # the final message is shown as the answer
    elif t in ("turn.failed", "error"):
        err = ev.get("error") or {}
        cell["error"] = err.get("message") if isinstance(err, dict) else (ev.get("message") or str(err))


# --------------------------------------------------------------------------- runs

def save(run: dict) -> None:
    RUNS_DIR.mkdir(exist_ok=True)
    data = json.dumps(public(run), ensure_ascii=False, indent=1)
    tmp = RUNS_DIR / f".{run['id']}.tmp"
    tmp.write_text(data)
    tmp.replace(RUNS_DIR / f"{run['id']}.json")


def public(run: dict) -> dict:
    return {**run, "cells": {k: {kk: vv for kk, vv in c.items() if not kk.startswith("_")} for k, c in run["cells"].items()}}


def run_cell(run: dict, agent: str, arm: str) -> None:
    key = f"{agent}:{arm}"
    cell = run["cells"][key]
    workdir = tempfile.mkdtemp(prefix=f"compare-{agent}-")
    model = run["models"].get(agent, "")
    effort = run.get("efforts", {}).get(agent, "")
    if agent == "claude":
        cmd = claude_cmd(run["prompt"], arm == "mcp", model, effort, run.get("length", "default"))
    else:
        cmd = codex_cmd(run["prompt"], arm == "mcp", model, effort, run.get("verbosity", ""), workdir)
    parse = parse_claude if agent == "claude" else parse_codex
    stderr_tail: list[str] = []
    started = time.time()
    with _lock:
        cell.update(status="running", started=started)
    try:
        proc = subprocess.Popen(cmd, cwd=workdir, env=clean_env(), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, bufsize=1, start_new_session=True)
    except FileNotFoundError as e:
        with _lock:
            cell.update(status="error", error=f"{cmd[0]} not found on PATH ({e})", finished=time.time())
            save(run)
        shutil.rmtree(workdir, ignore_errors=True)
        return
    _procs[(run["id"], key)] = proc

    def drain_stderr():
        for line in proc.stderr:
            stderr_tail.append(line.rstrip())
            del stderr_tail[:-40]

    threading.Thread(target=drain_stderr, daemon=True).start()
    killer = threading.Timer(TIMEOUT_S, lambda: _kill(proc))
    killer.start()
    last_save = 0.0
    for line in proc.stdout:
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        with _lock:
            parse(cell, ev)
            if time.time() - last_save > 1:
                save(run)
                last_save = time.time()
    proc.wait()
    killer.cancel()
    _procs.pop((run["id"], key), None)
    with _lock:
        cell["finished"] = time.time()
        cell["meta"]["duration_s"] = round(cell["finished"] - started, 1)
        tools = [e for e in cell["events"] if e.get("kind") == "tool"]
        cell["meta"]["tool_calls"] = len(tools)
        cell["meta"]["mcp_calls"] = sum(1 for e in tools if e.get("mcp"))
        for e in tools:
            if e["status"] == "running":
                e["status"] = "done"
        if cell["status"] == "cancelled":
            pass
        elif proc.returncode != 0 or cell.get("error"):
            cell["status"] = "error"
            if not cell.get("error"):
                if time.time() - started >= TIMEOUT_S:
                    cell["error"] = f"timed out after {TIMEOUT_S // 60} min"
                else:
                    cell["error"] = "\n".join(stderr_tail[-12:]) or f"exit code {proc.returncode}"
        else:
            cell["status"] = "done"
        save(run)
    shutil.rmtree(workdir, ignore_errors=True)


def _kill(proc: subprocess.Popen) -> None:
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass


def start_probe() -> None:
    with _lock:
        if _mcp["probing"]:
            _mcp["again"] = True  # config changed mid-probe: check again when this one ends
            return
        _mcp["probing"] = True
    threading.Thread(target=_probe, daemon=True).start()


def _probe() -> None:
    """Run probe.py (launches the MCP like the arms do) and cache what it reports."""
    try:
        proc = subprocess.run(["uv", "run", "--quiet", "--directory", str(REPO), "python", str(HERE / "probe.py")],
                              env=clean_env(), capture_output=True, text=True, timeout=120)
        status = json.loads(proc.stdout.strip().splitlines()[-1]) if proc.stdout.strip() else None
        if status is None:
            raise RuntimeError(proc.stderr.strip()[-1500:] or f"probe exited {proc.returncode}")
    except Exception as e:
        status = {"ok": False, "error": f"probe failed: {e}", "checked_at": time.time(),
                  "tools": [], "toolsets": [], "services": [], "proxies": [], "extras": []}
    with _lock:
        _mcp.update(status=status, probing=False)
        again, _mcp["again"] = _mcp["again"], False
    if again:
        start_probe()


# --------------------------------------------------------------------------- MCP setup (drawer)

ENV_FILE = REPO / ".env"
# Variables the drawer may write. Values are never returned to the page.
CONFIG_VARS = {"XAI_API_KEY", "SCRAPECREATORS_API_KEY", "EXPECTED_PARROT_API_KEY", "OPENAI_API_KEY",
               "ANTHROPIC_API_KEY", "PQA_LLM", "OPENALEX_API_KEY", "SEMANTIC_SCHOLAR_API_KEY",
               "DRACONES_CONTACT_EMAIL", "APIFY_TOKEN"}
PROXY_NAMES = {"scite", "consensus", "apify", "influencers_club", "playwright", "paper_search", "semantic_scholar"}
OAUTH_PROXIES = {"scite", "consensus", "influencers_club"}
EXTRA_NAMES = {"edsl", "paperqa", "whisper"}


def write_env(updates: dict[str, str | None]) -> None:
    """Set (or with None, remove) variables in the repo .env, keeping every other line."""
    lines = ENV_FILE.read_text().splitlines() if ENV_FILE.exists() else []
    out, done = [], set()
    for line in lines:
        m = re.match(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=", line)
        if m and m.group(1) in updates:
            var = m.group(1)
            if var not in done and updates[var] is not None:
                out.append(f"{var}={updates[var]}")
            done.add(var)
            continue
        out.append(line)
    out += [f"{var}={val}" for var, val in updates.items() if var not in done and val is not None]
    fd = os.open(ENV_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write("\n".join(out) + "\n")
    os.chmod(ENV_FILE, 0o600)


def read_env_var(var: str) -> str:
    if not ENV_FILE.exists():
        return ""
    for line in ENV_FILE.read_text().splitlines():
        m = re.match(rf"^\s*(?:export\s+)?{var}\s*=\s*(.*)$", line)
        if m:
            return m.group(1).strip().strip("'\"")
    return ""


def set_var(var: str, value: str | None) -> str | None:
    """Returns an error message, or None."""
    if var not in CONFIG_VARS:
        return f"{var} can't be set from here"
    if os.environ.get(var):
        return f"{var} is set in the shell that started this UI, which overrides .env. Change it there."
    if value is not None:
        value = value.strip()
        if not value or len(value) > 4096 or re.search(r"[\x00-\x1f\x7f]", value):
            return "empty or invalid value"
        if var.endswith(("_KEY", "_TOKEN")) and re.search(r"\s", value):
            return "keys can't contain spaces"
        if any(c in value for c in "'\"\\"):
            return "quotes and backslashes aren't supported; edit .env by hand"
    write_env({var: value})
    return None


def set_proxy(name: str, on: bool) -> str | None:
    if name not in PROXY_NAMES:
        return "unknown proxy"
    if os.environ.get("DRACONES_PROXIES"):
        return "DRACONES_PROXIES is set in the shell that started this UI, which overrides .env. Change it there."
    cur = {p.strip() for p in read_env_var("DRACONES_PROXIES").split(",") if p.strip()}
    if "all" in cur:
        cur = set(PROXY_NAMES)
    cur = cur | {name} if on else cur - {name}
    write_env({"DRACONES_PROXIES": ",".join(sorted(cur))})
    return None


def start_job(key: str, cmd: list[str]) -> str | None:
    """Run a setup command in the background (OAuth sign-in, extra install); re-probe when it ends."""
    with _lock:
        job = _mcp["jobs"].get(key)
        if job and job["status"] == "running":
            return "already running"
        _mcp["jobs"][key] = {"status": "running", "started": time.time(), "log": ""}

    def go():
        try:
            proc = subprocess.run(cmd, cwd=REPO, env=clean_env(), capture_output=True, text=True, timeout=30 * 60)
            ok, log = proc.returncode == 0, (proc.stdout + proc.stderr).strip()
        except Exception as e:
            ok, log = False, f"{type(e).__name__}: {e}"
        with _lock:
            _mcp["jobs"][key].update(status="done" if ok else "error", log="\n".join(log.splitlines()[-12:]),
                                     finished=time.time())
        start_probe()

    threading.Thread(target=go, daemon=True).start()
    return None


def configure(body: dict) -> str | None:
    kind = body.get("kind")
    if kind == "env":
        err = set_var(str(body.get("var")), None if body.get("remove") else str(body.get("value") or ""))
    elif kind == "proxy":
        err = set_proxy(str(body.get("name")), bool(body.get("on")))
    elif kind == "auth":
        name = str(body.get("name"))
        err = "not an OAuth proxy" if name not in OAUTH_PROXIES else \
            start_job(f"auth:{name}", ["uv", "run", "--quiet", "--directory", str(REPO), "dracones-mcp", "auth", name])
    elif kind == "extra":
        name = str(body.get("name"))
        # --inexact keeps the extras that are already installed.
        err = "unknown extra" if name not in EXTRA_NAMES else \
            start_job(f"extra:{name}", ["uv", "sync", "--inexact", "--extra", name, "--directory", str(REPO)])
    else:
        err = "unknown kind"
    if err is None and kind in ("env", "proxy"):
        start_probe()
    return err


# --------------------------------------------------------------------------- step summaries

def unlabelled(run: dict) -> list[dict]:
    """Finished tool steps that have no label yet (including ones being labelled now)."""
    if not _summaries["enabled"]:
        return []
    return [e for c in run["cells"].values() for e in c["events"]
            if e.get("kind") == "tool" and e.get("status") == "done" and "summary" not in e]


def watch_summaries(run_id: str) -> None:
    """Have the summary workers label this run's steps (new runs, and old runs when opened)."""
    if _summaries["enabled"]:
        with _lock:
            _summaries["watch"].add(run_id)


def _claim_batch() -> tuple[dict, list[dict]] | None:
    with _lock:
        for run_id in list(_summaries["watch"]):
            run = _runs.get(run_id)
            if run is None:
                _summaries["watch"].discard(run_id)
                continue
            pending = [e for e in unlabelled(run) if id(e) not in _summaries["busy"]]
            if pending:
                batch = pending[:SUMMARY_BATCH]
                _summaries["busy"].update(id(e) for e in batch)
                return run, batch
            if not any(c["status"] in ("queued", "running") for c in run["cells"].values()):
                _summaries["watch"].discard(run_id)  # finished and fully labelled
    return None


def _ask_haiku(question: str, steps: list[dict]) -> dict[str, str]:
    lines = [f"User question: {question[:500]}", ""]
    for i, e in enumerate(steps, 1):
        out = ("(error) " if e.get("error") else "") + (e.get("output") or "(empty)")
        lines.append(f"Step {i}: tool={e['name']} input={e.get('input', '')[:400]} output={out[:300]}")
    cmd = ["claude", "-p", "--model", SUMMARY_MODEL, "--effort", "low", "--output-format", "json",
           "--system-prompt", SUMMARY_SYSTEM, "--setting-sources", "",
           "--strict-mcp-config", "--mcp-config", json.dumps({"mcpServers": {}}),
           "--tools", "", "--disable-slash-commands", "--no-session-persistence"]
    proc = subprocess.run(cmd, input="\n".join(lines), capture_output=True, text=True, timeout=120,
                          env=clean_env(), cwd=tempfile.gettempdir())
    text = json.loads(proc.stdout).get("result") or ""
    return json.loads(text[text.index("{"):text.rindex("}") + 1])


def _summary_worker() -> None:
    while True:
        claimed = _claim_batch()
        if claimed is None:
            time.sleep(1)
            continue
        run, steps = claimed
        try:
            labels = _ask_haiku(run["prompt"], steps)
        except Exception as e:  # CLI missing, timeout, unparseable reply: leave the steps unlabelled
            print(f"step summaries failed: {e!r}", file=sys.stderr)
            labels = {}
        with _lock:
            for i, e in enumerate(steps, 1):
                e["summary"] = str(labels.get(str(i)) or "").strip()[:120]
                _summaries["busy"].discard(id(e))
            save(run)


def start_summaries() -> None:
    for _ in range(SUMMARY_WORKERS):
        threading.Thread(target=_summary_worker, daemon=True).start()


def create_run(prompt: str, agents: list[str], models: dict[str, str], efforts: dict[str, str],
               verbosity: str = "", length: str = "full") -> dict:
    run = {
        "id": time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4],
        "created": time.time(),
        "prompt": prompt,
        "agents": agents,
        "models": {a: (models.get(a) or "").strip() for a in agents},
        "efforts": {a: (efforts.get(a) or "").strip() for a in agents},
        "verbosity": verbosity if "codex" in agents and verbosity in CODEX_VERBOSITIES else "",  # Codex only
        "length": (length if length in CLAUDE_LENGTHS else "full") if "claude" in agents else "",  # Claude only
        "mcp": _mcp["status"],  # what the MCP exposed when this run started
        "cells": {f"{a}:{arm}": {"agent": a, "arm": arm, "status": "queued", "events": [], "answer": "",
                                 "error": "", "meta": {}, "_messages": []}
                  for a in agents for arm in ARMS},
    }
    with _lock:
        _runs[run["id"]] = run
        save(run)
    watch_summaries(run["id"])
    for a in agents:
        for arm in ARMS:
            threading.Thread(target=run_cell, args=(run, a, arm), daemon=True).start()
    return run


def cancel_run(run_id: str) -> None:
    with _lock:
        run = _runs.get(run_id)
        if not run:
            return
        for key, cell in run["cells"].items():
            if cell["status"] in ("queued", "running"):
                cell["status"] = "cancelled"
                proc = _procs.get((run_id, key))
                if proc:
                    _kill(proc)
        save(run)


def load_runs() -> None:
    for path in sorted(RUNS_DIR.glob("*.json")):
        try:
            run = json.loads(path.read_text())
        except (OSError, json.JSONDecodeError):
            continue
        for cell in run["cells"].values():
            cell.setdefault("_messages", [])
            if cell["status"] in ("queued", "running"):
                cell["status"], cell["error"] = "error", "interrupted (server restarted)"
        _runs[run["id"]] = run


def options() -> dict:
    """Model and effort choices for the composer. Codex's come from its model cache."""
    codex = []
    try:
        cached = json.loads(CODEX_MODELS_CACHE.read_text()).get("models", [])
        for m in sorted(cached, key=lambda m: m.get("priority", 999)):
            if m.get("visibility") == "list" and m.get("slug"):
                codex.append({"id": m["slug"], "label": m.get("display_name") or m["slug"],
                              "efforts": [e["effort"] for e in m.get("supported_reasoning_levels", []) if e.get("effort")],
                              "default_effort": m.get("default_reasoning_level"),
                              "verbosity": bool(m.get("support_verbosity")),
                              "default_verbosity": m.get("default_verbosity")})
    except (OSError, json.JSONDecodeError, AttributeError, TypeError):
        pass
    return {
        "claude": {"models": [{"id": i, "label": l, "efforts": CLAUDE_EFFORTS} for i, l in CLAUDE_MODELS],
                   "efforts": CLAUDE_EFFORTS, "lengths": CLAUDE_LENGTHS},
        "codex": {"models": codex, "efforts": CODEX_EFFORTS, "verbosities": CODEX_VERBOSITIES},
    }


def summary(run: dict) -> dict:
    return {"id": run["id"], "created": run["created"], "prompt": run["prompt"][:200], "agents": run["agents"],
            "statuses": {k: c["status"] for k, c in run["cells"].items()}}


# --------------------------------------------------------------------------- http

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # quiet
        pass

    def _send(self, body: bytes | str, ctype: str = "application/json", status: int = 200) -> None:
        if isinstance(body, str):
            body = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, status: int = 200) -> None:
        self._send(json.dumps(obj, ensure_ascii=False), status=status)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path in ("/", "/index.html"):
            return self._send((HERE / "index.html").read_bytes(), "text/html; charset=utf-8")
        if path == "/api/mcp":
            with _lock:
                return self._json(_mcp)
        if path == "/api/options":
            return self._json(options())
        if path == "/api/runs":
            with _lock:
                runs = sorted(_runs.values(), key=lambda r: r["created"], reverse=True)
                return self._json([summary(r) for r in runs])
        if path.startswith("/api/runs/"):
            with _lock:
                run = _runs.get(path.rsplit("/", 1)[1])
                if run:
                    labeling = bool(unlabelled(run))
                    if labeling:
                        watch_summaries(run["id"])  # also backfills labels on older runs
                    return self._json({**public(run), "labeling": labeling})
                return self._json({"error": "not found"}, 404)
        self._json({"error": "not found"}, 404)

    def do_POST(self):
        # Only accept same-origin requests to our own loopback address: this endpoint launches
        # local processes and writes keys. The Host check stops DNS rebinding.
        host = self.headers.get("Host", "")
        port = self.server.server_port
        origin = self.headers.get("Origin")
        if host not in (f"127.0.0.1:{port}", f"localhost:{port}") or (origin and origin != f"http://{host}"):
            return self._json({"error": "forbidden"}, HTTPStatus.FORBIDDEN)
        length = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            return self._json({"error": "bad json"}, 400)
        if self.path == "/api/runs":
            prompt = (body.get("prompt") or "").strip()
            agents = [a for a in AGENTS if a in (body.get("agents") or [])]
            if not prompt or not agents:
                return self._json({"error": "prompt and at least one agent required"}, 400)
            return self._json(summary(create_run(prompt, agents, body.get("models") or {}, body.get("efforts") or {},
                                                    (body.get("verbosity") or "").strip(),
                                                    (body.get("length") or "full").strip())))
        if self.path == "/api/mcp/config":
            err = configure(body)
            return self._json({"error": err}, 400) if err else self._json({"ok": True})
        if self.path == "/api/mcp/refresh":
            start_probe()
            return self._json({"ok": True})
        if self.path.startswith("/api/runs/") and self.path.endswith("/cancel"):
            cancel_run(self.path.split("/")[3])
            return self._json({"ok": True})
        self._json({"error": "not found"}, 404)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-open", action="store_true", help="don't open a browser tab")
    ap.add_argument("--no-summaries", action="store_true", help=f"don't label trace steps with {SUMMARY_MODEL}")
    args = ap.parse_args()
    load_runs()
    start_probe()
    if args.no_summaries:
        _summaries["enabled"] = False
    else:
        start_summaries()
    missing = [c for c in ("claude", "codex", "uv") if not shutil.which(c)]
    if missing:
        print(f"warning: not on PATH: {', '.join(missing)}")
    server = None
    for port in range(args.port, args.port + 20):  # step past ports other apps already hold
        try:
            server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
            break
        except OSError as e:
            if e.errno != errno.EADDRINUSE:
                raise
    if server is None:
        raise SystemExit(f"ports {args.port}-{args.port + 19} are all in use; pass --port")
    url = f"http://127.0.0.1:{server.server_port}"
    print(f"MCP A/B compare → {url}  (runs saved in {RUNS_DIR})")
    if not args.no_open:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        with _lock:
            for proc in list(_procs.values()):
                _kill(proc)


if __name__ == "__main__":
    main()
