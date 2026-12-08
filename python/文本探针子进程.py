# -*- coding: utf-8 -*-
"""文本层探针（子进程）：只做一件事——按 hwnd+名字，在窗口控件树里找名字含 needle 的控件框。

为什么单独一个进程：AX 关闭的 Chromium 上单次 UIA 属性访问实测 60,184ms，
Python 线程杀不掉、会一直占着 UIA；子进程可以被 kill，父进程按 900ms 硬超时收手。
输出：一行 JSON（stdout），字段 controls=[{rect,name,type}], ms, nodes_seen, truncated, why。
"""
import argparse
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--hwnd", type=int, required=True)
    ap.add_argument("--name", required=True)
    ap.add_argument("--ms", type=int, default=900)
    a = ap.parse_args(argv)
    t0 = time.perf_counter()
    out = {"ok": False, "controls": [], "ms": 0, "why": None}

    def finish(**kw):
        out.update(kw)
        out["ms"] = int((time.perf_counter() - t0) * 1000)
        sys.stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
        sys.stdout.flush()
        return 0

    try:
        import 目标 as T
    except Exception as e:
        return finish(why="import 目标 失败：%s: %s" % (type(e).__name__, e))
    win = None
    try:
        win, werr = T.pick_window(str(a.hwnd))
    except Exception as e:
        return finish(why="pick_window 异常：%s: %s" % (type(e).__name__, e))
    if not win:
        return finish(why="窗口不在可见列表：%s" % werr)
    # 2026-11-26（Lead 主会话实测）：原来这里直接调 T._name_controls（按 UIA 控件名找）——
    # AX 关闭的 Chromium（DSH）上 UIA 树里没有可读名，生产回执 600 节点、n=0，永远空。
    # 生产真正可用的 structure 源是文本层：DocumentControl.GetText + FindText + _text_anchor
    # （老链 --by text 484ms 能拿到正确控件框）。所以先走文本层，拿不到再退回 UIA 控件名。
    deadline = max(30, a.ms)
    ctrls, diag, cerr = [], {}, None
    tr = None
    anc = None
    adiag = {}
    tr_why = None
    anchor_name = ""
    anchor_exact = None
    try:
        tr = T.text_find(win, a.name, 0, timeout_ms=deadline)
        if tr.get("ok"):
            anc, adiag, aerr = T._text_anchor(win, a.name, tr)
            tr_why = aerr
            if anc and anc.get("r"):
                anchor_name = (anc.get("n") or "")
                # t26：字形命中的那个词，不一定落在同名控件上——把落点名字回出去，
                # 父进程才能说清「命中『插件』但控件名是『插件市场』」。
                anchor_exact = anchor_name.strip() == a.name.strip()
                ctrls = [{"rect": [int(v) for v in anc["r"]],
                          "name": anchor_name, "type": anc.get("t"),
                          "how": "text", "strength": adiag.get("strength")}]
        else:
            tr_why = tr.get("err") or tr.get("kind")
    except Exception as e:
        tr_why = "文本层异常：%s: %s" % (type(e).__name__, e)
    if not ctrls:
        try:
            ctrls, diag, cerr = T._name_controls(win, a.name, deadline_ms=deadline)
        except Exception as e:
            cerr = "_name_controls 异常：%s: %s" % (type(e).__name__, e)
    items = []
    for c in ctrls or []:
        try:
            if isinstance(c, dict):
                r = c.get("rect")
                nm, ty = c.get("name") or c.get("n"), c.get("type") or c.get("t")
            else:
                nm = c.Name or ""
                r = c.BoundingRectangle
                r = [int(r.left), int(r.top), int(r.right - r.left), int(r.bottom - r.top)]
                ty = None
        except Exception:
            continue
        if not r or len(r) != 4:
            continue
        items.append({"rect": [int(v) for v in r], "name": nm or "", "type": ty})
    return finish(ok=True, controls=items,
                  nodes_seen=(diag or {}).get("nodes_seen"),
                  truncated=(diag or {}).get("truncated"),
                  text_chars=(tr or {}).get("chars"),
                  text_matches=(tr or {}).get("text_matches"),
                  range_text=(tr or {}).get("range_text"),
                  anchor_strength=adiag.get("strength"),
                  # t26：查询名 / 字形落点控件名 / 是否精确同名 / 精确同名的全部名字
                  query_name=a.name,
                  anchor_name=anchor_name,
                  anchor_exact=anchor_exact,
                  exact_names=[(x or "").strip() for x in (adiag.get("exact_names") or [])][:6],
                  text_why=tr_why,
                  why=cerr)


if __name__ == "__main__":
    sys.exit(main())
