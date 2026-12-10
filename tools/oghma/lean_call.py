#!/usr/bin/env python3
"""lean_call — one self-contained model question with no agent harness around it.

`report_audit.py` and `report_cleanup.py` ask a model about ONE report line at a time, ~250 calls a
day. Until 10.12.2026 every call was a plain `claude -p <prompt>` started in the repo, so each one
loaded the whole agent: Claude Code's own system prompt and tool definitions, this repo's
CLAUDE.md, the memory index and the skill list — ~57k tokens of context, ~47k of them written to the
prompt cache afresh on every call, around a question of 1-3k tokens. The instruction audit of
09.12.2026 measured those two passes at roughly two thirds of all model spend.

The question needs none of it: the prompt is self-contained (its own rules, its own jargon list,
its own answer format) and the model must not use tools. So the lean call does what
`tools/analytics2/run.py` already does for the report itself: a bare working directory (no
CLAUDE.md, no project memory), a minimal system prompt from a file, no MCP servers, every tool
disallowed. The prompt text itself is passed unchanged, on stdin.

**Switch:** `tools/upstream/lean_config.json` -> `{"lean": true}`. `false` (or a broken/missing file)
returns both passes to the exact legacy call, byte for byte; `--invoke legacy|lean` on either script
overrides the file for one run. Measured before switching on: see knowledge/upstream/lean-calls-ab.md.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

CONFIG = Path(__file__).with_name("lean_config.json")
BARE_CWD = Path("/tmp/upstream_lean_cwd")
NO_TOOLS = ["Read", "Write", "Edit", "Bash", "Glob", "Grep", "WebFetch", "WebSearch",
            "Task", "Agent", "Workflow", "Skill", "NotebookEdit"]
SYSTEM = ("You answer one self-contained question about one line of an intelligence report. "
          "Everything you need is in the user's message. Follow its rules and its answer format "
          "exactly, in the language it asks for, and write nothing before or after the requested "
          "lines.")


def lean_enabled() -> bool:
    """Missing or unreadable config = legacy: the rollback state must be the default state."""
    try:
        return bool(json.loads(CONFIG.read_text(encoding="utf-8")).get("lean", False))
    except Exception:                                   # noqa: BLE001
        return False


def _env() -> dict:
    return {k: v for k, v in os.environ.items() if k not in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT")}


def ask_lean(model: str, prompt: str, *, effort: str = "medium", timeout: int = 180) -> tuple[str, dict]:
    """(answer text, usage dict). Raises subprocess.TimeoutExpired like the legacy call did."""
    BARE_CWD.mkdir(parents=True, exist_ok=True)
    sp = tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".md", dir=str(BARE_CWD),
                                     delete=False)
    try:
        sp.write(SYSTEM)
        sp.close()
        cmd = ["claude", "-p", "--model", model, "--effort", effort,
               "--system-prompt-file", sp.name,
               "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
               "--disallowedTools", *NO_TOOLS, "--output-format", "json"]
        p = subprocess.run(cmd, input=prompt, capture_output=True, text=True, timeout=timeout,
                           cwd=str(BARE_CWD), env=_env())
    finally:
        try:
            os.unlink(sp.name)
        except OSError:
            pass
    try:
        data = json.loads(p.stdout)
        return _last_block(str(data.get("result") or "").strip()), dict(data.get("usage") or {})
    except Exception:                                   # noqa: BLE001 — never lose an answer to parsing
        return (p.stdout or p.stderr or "").strip(), {}


def _last_block(text: str) -> str:
    """Keep only the model's final, corrected answer block.

    Without the agent harness about 1% of answers (8 of ~700 cleanup answers in the 10.12 A/B, none of
    the audit's) restated themselves mid-answer — «ВЕРДИКТ: чисто / ЗАЗАЙВЕ: - / Wait, must be
    exact. / ВЕРДИКТ: чисто / ЗАЙВЕ: - / ЧОМУ: …». The callers read the FIRST «ВЕРДИКТ:», which is the
    uncorrected one, and print the whole text into the report file. Both answer formats start with
    «ВЕРДИКТ:», so the last occurrence starts the block the model settled on.

    Only a «ВЕРДИКТ:» at the START of a line counts (verify 10.12.2026): a reason that quotes one
    («ЧОМУ: попередній ВЕРДИКТ: чисто був хибний») must not become the answer — it flipped a flag
    into a pass in a test, though none of the 2314 recorded answers hit it.
    """
    starts = [m.start() for m in re.finditer(r"(?m)^[ \t]*ВЕРДИКТ:", text)]
    return text[starts[-1]:].strip() if len(starts) > 1 else text
