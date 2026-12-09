# Cases for the declared-budget rule of durable_bash.py (09.12.2026). Run after any change there.
import sys
sys.path.insert(0, "~/lil_worker/tools/hooks")
import durable_bash as d

HD = "python3 - <<'EOF'\nx = 'cd a && timeout 2h ./run.sh'\nprint(x)\nEOF"
cases = [
    ("timeout 900 python3 x.py", {}, 900),
    ("cd a && timeout 2h ./run.sh", {}, 7200),
    ("timeout 280 python3 y.py", {}, 280),
    ("python3 z.py", {"timeout": 600000}, 600),
    ("timeout 601 python3 w.py", {}, 601),
    ("ls -la", {}, 0),
    ("grep 'timeout 999' file", {}, 0),
    ("echo \"timeout 3000 foo\"", {}, 0),
    (HD, {}, 0),
    ("timeout 30 cat <<EOF\ntimeout 9999 x\nEOF", {}, 30),
]
bad = 0
for c, ti, exp in cases:
    b = d._declared_budget(c, ti)
    ok = b == exp
    bad += not ok
    print("ok  " if ok else "FAIL", repr(c[:50]), "->", b, "job" if b > d.INLINE_BUDGET_S else "inline")
print("all good" if not bad else f"{bad} FAILED")
