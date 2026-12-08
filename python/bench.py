# -*- coding: utf-8 -*-
"""bench.py —— 脊髓热路径 p50/p95（她 2026-11-29：「迅捷——热路径 p50 要报数字，200ms 以内算快」）。

跑法：
  python bench.py                          # 默认：status / find 计算器七 / verify 计算器七 / click(dry)
  python bench.py --n 7 --only find
  python bench.py --window DSH --name 对话 --verb find

判据：每次调用都是一个完整进程（和真实调用一致），数字直接取自回执里的 ms；
没有 ms 的回执按墙钟补（不静默丢样）。
"""
import argparse, json, os, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
SP = os.path.join(HERE, "脊髓统.py")
PY = sys.executable


def run_once(args):
    t0 = time.time()
    p = subprocess.run([PY, SP] + args, cwd=HERE, capture_output=True, timeout=180)
    wall = int((time.time() - t0) * 1000)
    out = (p.stdout or b"").decode("utf-8", "replace")
    rec = {}
    for line in reversed(out.splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                rec = json.loads(line)
                break
            except Exception:
                continue
    ms = rec.get("ms")
    return {"rc": p.returncode, "ms": int(ms) if isinstance(ms, int) else wall,
            "ms_src": "receipt" if isinstance(ms, int) else "wall", "ok": bool(rec.get("ok"))}


def pct(vals, q):
    if not vals:
        return None
    s = sorted(vals)
    i = min(len(s) - 1, max(0, int(round((len(s) - 1) * q))))
    return s[i]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=5)
    ap.add_argument("--only", default="")
    ap.add_argument("--window", default="计算器")
    ap.add_argument("--name", default="七")
    ap.add_argument("--verb", default="find")
    a = ap.parse_args()

    cases = [
        ("status", ["status"]),
        ("find", [a.verb, "--name", a.name, "--window", a.window]),
        ("verify", ["verify", a.name, "--window", a.window]),
        ("click(dry)", ["click", "--name", a.name, "--window", a.window, "--dry"]),
    ]
    rows = []
    for name, args in cases:
        if a.only and a.only != name:
            continue
        samples = []
        for i in range(a.n):
            r = run_once(args)
            samples.append(r)
            time.sleep(0.15)
        vals = [s["ms"] for s in samples]
        rows.append({
            "case": name, "n": len(vals),
            "p50": pct(vals, 0.5), "p95": pct(vals, 0.95),
            "min": min(vals) if vals else None, "max": max(vals) if vals else None,
            "all_ok": all(s["ok"] for s in samples),
            "ms_src": sorted({s["ms_src"] for s in samples}),
            "samples": vals,
        })
    print(json.dumps({"window": a.window, "n": a.n, "rows": rows}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
