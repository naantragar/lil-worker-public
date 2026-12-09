#!/usr/bin/env python3
"""bg_guard - the safety net under the 10-minute rule (09.12.2026).

Two other layers make the silent death rare: ~/.claude/settings.json lets a foreground Bash call
live 600 s (it used to be moved to the background at 120 s and then killed with the turn - twin
lost three promised answers that way on 03-05.12), and durable_bash.py turns any call that declares
a longer budget into a durable job. This hook catches what still slips through:

  PostToolUse(Bash)  the CLI says «... was moved to the background (ID: X)» -> tell the model at
                     once that X dies with the turn: wait for it here or relaunch it as a job,
                     and never promise its result.
  Stop               the turn is about to end while such a shell has no completion notice yet ->
                     block ONCE with that reason. The second Stop (stop_hook_active) always
                     passes, so the hook can never trap a turn in a loop.

Fail-open everywhere: any error = allow, say nothing. Wired globally in ~/.claude/settings.json
so every door, room and job gets it.
"""
import json
import re
import sys

MOVED_RE = re.compile(r"moved to the background \(ID: ([A-Za-z0-9_-]+)\)")
# The CLI's own notice always OPENS the tool result. Matching the phrase anywhere caught its first
# victim within minutes: my own test commands carried fake ids (bx12ab, bOLD1...) in their text and
# output, and the Stop hook blocked the very turn that built it (09.12.2026).
CLI_NOTICE_RE = re.compile(
    r"^\s*Command (?:did not complete within its \d+s timeout and was |was )"
    r"moved to the background \(ID: ([A-Za-z0-9_-]+)\)")


def _result_texts(row):
    """Texts of the tool_result blocks in a transcript row (user role), nothing else."""
    out = []
    content = (row.get("message") or {}).get("content")
    if isinstance(content, list):
        for b in content:
            if isinstance(b, dict) and b.get("type") == "tool_result":
                c = b.get("content")
                if isinstance(c, list):
                    c = "".join(x.get("text", "") for x in c if isinstance(x, dict))
                out.append(c if isinstance(c, str) else "")
    return out


def _say(obj):
    print(json.dumps(obj, ensure_ascii=False))
    sys.exit(0)


def _text(x):
    return x if isinstance(x, str) else json.dumps(x, ensure_ascii=False)


def post_tool_use(p):
    if p.get("tool_name") != "Bash":
        return
    resp = p.get("tool_response")
    texts = [resp] if isinstance(resp, str) else (
        [str(v) for v in resp.values() if isinstance(v, str)] if isinstance(resp, dict) else [])
    m = next((x for x in (CLI_NOTICE_RE.search(t) for t in texts) if x), None)
    if not m:
        return
    _say({"hookSpecificOutput": {
        "hookEventName": "PostToolUse",
        "additionalContext": (
            f"WARNING: shell {m.group(1)} was moved to the background and WILL BE KILLED when this "
            "turn ends - its result will never reach the user on its own. Either wait for it in "
            "this turn (Read its output file until it finishes), or relaunch the same command as a "
            "durable job (python3 ~/lil_worker/bot/job_ctl.py launch --cmd '...' "
            "--label '...' --wake). Do NOT tell the user its result will come later.")}})


def stop(p):
    if p.get("stop_hook_active"):
        return
    path = p.get("transcript_path")
    if not path:
        return
    moved, finished = [], set()
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if row.get("type") != "user":
                continue
            content = (row.get("message") or {}).get("content")
            raw = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
            if "<task-notification>" in raw:
                finished.update(re.findall(r"<task-id>([A-Za-z0-9_-]+)</task-id>", raw))
                continue
            results = _result_texts(row)
            if not results:
                # a real user message: only THIS turn counts - an earlier turn's shell is dead,
                # and without this reset it would block every later turn of the session once.
                moved, finished = [], set()
                continue
            for t in results:
                m = CLI_NOTICE_RE.search(t)
                if m:
                    moved.append(m.group(1))
    alive = [b for b in dict.fromkeys(moved) if b not in finished]
    if not alive:
        return
    _say({"decision": "block", "reason": (
        f"Background shell(s) {', '.join(alive)} are still running and will be KILLED as soon as "
        "this turn ends. Before finishing: wait for them here, or relaunch them as durable jobs "
        "(bot/job_ctl.py launch ... --wake), and tell the user plainly which of the two you did. "
        "Never promise a result that cannot arrive.")})


def main():
    try:
        p = json.load(sys.stdin)
        ev = p.get("hook_event_name")
        # Heartbeat so "is the net actually wired?" is answerable by looking, not by trust.
        with open("/tmp/bg_guard.seen", "w") as fh:
            fh.write(f"{ev}\n")
        if ev == "PostToolUse":
            post_tool_use(p)
        elif ev == "Stop":
            stop(p)
    except Exception:
        pass
    sys.exit(0)


if __name__ == "__main__":
    main()
