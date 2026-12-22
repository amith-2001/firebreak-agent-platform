"""Run one Claude call through the locally installed Claude Code, under your own login.

For personal, local use: it lets the person who owns the machine try the live agents on their
own Claude plan, without an API key. It is not a way to serve other people. Anyone else running
this repo, and any deployment, should use the `claude` provider with an Anthropic API key.

The app never sees a credential: it starts the `claude` command, which signs in as it always does.
Each call is isolated: no built-in tools, user or project settings, saved session or skills, and
only the MCP server (if any) that the caller passes.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .runtime import ProviderUnavailable

NOT_INSTALLED = ("Claude Code was not found. Install it and run `claude` once to sign in, or use an API key "
                 "(FIREBREAK_VISION=claude and ANTHROPIC_API_KEY in .env).")


@dataclass
class Reply:
    data: dict | None  # validated structured output, when a schema was given
    text: str
    model: str
    input_tokens: int
    output_tokens: int


def _binary() -> str:
    """The real executable. npm's Windows .cmd shim would re-parse our JSON arguments through cmd.exe."""
    found = shutil.which("claude")
    if not found:
        raise ProviderUnavailable(NOT_INSTALLED)
    if found.lower().endswith((".cmd", ".bat", ".ps1")):
        exe = Path(found).parent / "node_modules" / "@anthropic-ai" / "claude-code" / "bin" / "claude.exe"
        if not exe.exists():
            raise ProviderUnavailable(NOT_INSTALLED)
        return str(exe)
    return found


def _env(extra: dict | None) -> dict:
    # Drop inherited Claude settings: an API key would be billed instead of the plan, and a parent
    # Claude Code session's variables would tie this call to that session.
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("ANTHROPIC_", "CLAUDE"))}
    return {**env, **(extra or {})}


def ask(content: str | list, *, model: str, effort: str, system: str, schema: dict | None = None,
        mcp: dict | None = None, allowed_tools: list[str] | None = None, env: dict | None = None,
        timeout: float = 110) -> Reply:
    cmd = [_binary(), "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
           "--model", model, "--effort", effort, "--system-prompt", system, "--tools", "",
           "--setting-sources", "", "--strict-mcp-config", "--disable-slash-commands",
           "--no-session-persistence", "--permission-mode", "dontAsk"]
    if schema:
        cmd += ["--json-schema", json.dumps(schema)]
    if mcp:
        cmd += ["--mcp-config", json.dumps({"mcpServers": mcp})]
    if allowed_tools:
        cmd += ["--allowedTools", ",".join(allowed_tools)]
    message = json.dumps({"type": "user", "message": {"role": "user", "content": content}}) + "\n"
    with tempfile.TemporaryDirectory(prefix="firebreak-") as cwd:  # an empty folder: no project files to pick up
        try:
            p = subprocess.run(cmd, input=message, capture_output=True, text=True, encoding="utf-8",
                               errors="replace", env=_env(env), cwd=cwd, timeout=timeout)
        except subprocess.TimeoutExpired as e:
            raise ProviderUnavailable(f"Claude Code did not answer within {timeout:.0f} s") from e
        except OSError as e:
            raise ProviderUnavailable(f"could not start Claude Code: {e}") from e
    result = None
    for line in p.stdout.splitlines():
        try:
            m = json.loads(line)
        except ValueError:
            continue
        if isinstance(m, dict) and m.get("type") == "result":
            result = m
    if result is None:
        raise ProviderUnavailable(f"Claude Code returned no result (exit {p.returncode}): {p.stderr.strip()[-300:]}")
    if result.get("is_error"):
        why = result.get("result") or result.get("errors") or result.get("subtype")
        raise ProviderUnavailable(f"Claude Code: {str(why)[:300]}")
    u = result.get("usage") or {}
    used = result.get("modelUsage") or {}
    served = max(used, key=lambda k: used[k].get("outputTokens", 0)) if used else model
    if schema and not isinstance(result.get("structured_output"), dict):
        raise ValueError("model returned no structured output")
    return Reply(data=result.get("structured_output"), text=str(result.get("result") or ""), model=served,
                 input_tokens=sum(u.get(k) or 0 for k in ("input_tokens", "cache_creation_input_tokens",
                                                          "cache_read_input_tokens")),
                 output_tokens=u.get("output_tokens") or 0)
