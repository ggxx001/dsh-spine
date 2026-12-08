# -*- coding: utf-8 -*-
r"""宏.py —— 从真实执行记录里挖「值得编译成宏」的序列，并把弧的动手步骤编译成 ops 批。

    python 宏.py mine   [--min-runs 2] [--out 交接\脊髓-宏候选-YYYYMMDD.md]
    python 宏.py list
    python 宏.py compile --arc "打开计算器（自检用）" [--out 宏\xxx.ops.json] [--dry]
    python 宏.py library list|show|check|add --file|compile --arc|run --id [--dry]

只读：mine 不改任何引擎文件；compile 只写 宏\ 目录下的 ops 文件；
library 只写 宏\ 下的模板/索引，不改引擎文件（弧.py / 脊髓统.py）。
判据来自 PACE（arXiv:2610.02932）：payback 2–16 次复用才值得编译。
"""
import argparse, contextlib, glob, io, json, os, re, statistics, subprocess, sys, tempfile, time

SP = os.path.dirname(os.path.abspath(__file__))
RE = os.path.join(r"D:\嘎嘎大鱼", "训练", "ui-detect", "真实事件")
ARCF = os.path.join(SP, "弧.json")
OUTD = os.path.join(SP, "宏")
ACT_VERBS = ("click", "key", "type", "scroll", "drag", "hover", "rclick", "dbl", "msg")

# ==== 恢复链（2026-11-28 recovery）：失败分类→策略→放弃，失败路径接上 恢复.py ====
try:
    import 恢复 as _恢复
except Exception:
    _恢复 = None


def _recover_receipt(ev, kind, st_text, reason, target=None, step=None, evidence_path=""):
    """宏失败收口：返回一条恢复回执 dict（分类/策略/放弃），由调用方并入打印。"""
    if _恢复 is None:
        return None
    cls = _恢复.classify(ev)
    pol = _恢复.retry_policy(cls, kind, st_text)
    return _恢复.receipt(cls, ok=False, reason=reason, next=" → ".join(pol["plan"]),
                         evidence_path=evidence_path or ev.get("evidence_dir") or "",
                         human_required=pol["human_required"], target=target, step=step, kind=kind, tracker=None)


def _rows():
    out = []
    for f in glob.glob(os.path.join(RE, "**", "events.jsonl"), recursive=True):
        for L in open(f, encoding="utf-8", errors="replace"):
            L = L.strip()
            if not L:
                continue
            try:
                out.append(json.loads(L))
            except Exception:
                pass
    return out


def _chains(rows):
    g = {}
    for r in rows:
        s = r.get("seq") or ""
        if not s:
            continue
        g.setdefault(s, []).append(r)
    chains = []
    for s, rs in g.items():
        rs.sort(key=lambda x: x.get("step") or 0)
        steps = [r for r in rs if r.get("kind") == "arc_step"]
        if not steps:
            continue
        name = s.split("#")[0]
        breaks = [r for r in rs if r.get("kind") == "arc_break"]
        ok_steps = [r for r in steps if r.get("ok")]
        total_ms = sum((r.get("ms") or 0) for r in steps)
        chains.append({"seq": s, "name": name, "steps": len(steps),
                       "ok_all": len(ok_steps) == len(steps) and not breaks,
                       "break_step": (breaks[0].get("step") if breaks else None),
                       "ms": total_ms, "whys": [str(r.get("why") or "")[:40] for r in steps],
                       "phase": steps[0].get("phase")})
    return chains


def _arc_names():
    try:
        d = json.load(open(ARCF, encoding="utf-8"))
        arcs = d.get("arcs", d if isinstance(d, list) else [])
        return {a.get("name"): a for a in arcs}
    except Exception:
        return {}


def mine(min_runs=2, out=None):
    rows = _rows()
    chains = _chains(rows)
    by_name = {}
    for c in chains:
        by_name.setdefault(c["name"], []).append(c)
    arcs = _arc_names()
    lines = ["# 脊髓 · 宏候选（只读挖掘）", "",
             "来源：%s 的 %d 条真实事件、%d 个序列、%d 次弧运行。" % (RE, len(rows), len(chains), len(chains)),
             "判据：PACE（arXiv:2610.02932）payback 2–16 次复用才值得编译；<2 次不编，>16 次优先编。", "",
             "| 序列 | 跑过 | 成功跑完 | 整链成功率 | p50 链耗时 | 断点步 | 已有弧 | 判据 |",
             "| --- | ---: | ---: | ---: | ---: | --- | --- | --- |"]
    verdicts = {"skip": 0, "candidate": 0, "mature": 0, "broken": 0}
    cand = []
    for name, cs in sorted(by_name.items(), key=lambda kv: -len(kv[1])):
        runs = len(cs)
        ok_runs = sum(1 for c in cs if c["ok_all"])
        okr = ok_runs / runs
        p50 = statistics.median([c["ms"] for c in cs]) if cs else 0
        breaks = [c["break_step"] for c in cs if c["break_step"] is not None]
        bstep = ("第 %d 步 ×%d" % (statistics.mode(breaks), breaks.count(statistics.mode(breaks)))) if breaks else "—"
        has_arc = "是" if name in arcs else "**否**"
        # PACE 的 payback 只算「成功跑完」的次数：反复失败的序列不该被编译，
        # 编译只会把失败固化成一个更快失败。所以先判 broken，再看成功次数。
        if ok_runs == 0:
            v = "broken"
        elif ok_runs > 16:
            v = "mature"
        elif ok_runs >= min_runs:
            v = "candidate"
        else:
            v = "skip"
        verdicts[v] += 1
        tag = {"mature": "优先编译", "candidate": "可编", "skip": "成功样本不足",
               "broken": "**别编·先修**"}[v]
        lines.append("| %s | %d | %d | %.0f%% | %dms | %s | %s | %s |" % (
            name, runs, ok_runs, okr * 100, p50, bstep, has_arc, tag))
        if v not in ("skip", "broken"):
            cand.append({"name": name, "runs": runs, "ok_rate": round(okr, 3),
                         "p50_ms": int(p50), "break_step": bstep,
                         "has_arc": name in arcs, "steps": cs[0]["steps"],
                         "ok_runs": ok_runs, "whys": cs[0]["whys"],
                         "payback": ok_runs - 1, "verdict": v})
    lines += [""];
    lines += ["合计：优先编译 %d 条、可编 %d 条、成功样本不足 %d 条、**反复失败该先修 %d 条**。" % (
        verdicts["mature"], verdicts["candidate"], verdicts["skip"], verdicts["broken"]),
              "", "## 下一步", "",
              "0. 表中「跑过很多但成功跑完很少」的是在反复失败——不编，先按断点步修（PACE 的 payback 只算成功复用）。",
        "1. 宏.py compile --arc <名字> --dry 把弧里的动手步骤编成一串 ops（一次进程、一次鉴权）。",
              "2. 只有「已有弧=是」且 verdict=candidate/mature 的才值得编；「已有弧=否」的先补弧定义。",
              "3. 编译产物带身份断言（窗口标题 + 控件名/坐标容差），运行时逐步对身份，对不上的那一步重新解析再点、不再整串失效。"]
    txt = "\n".join(lines) + "\n"
    if out:
        open(out, "w", encoding="utf-8").write(txt)
        print("written", out)
    else:
        print(txt)
    os.makedirs(OUTD, exist_ok=True)
    json.dump({"built_at": time.strftime("%Y-%m-%d %H:%M:%S"), "chains": len(chains), "candidates": cand},
              open(os.path.join(OUTD, "宏候选.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    return 0


def _step_to_op(st):
    do = (st.get("do") or "").lower()
    if do not in ACT_VERBS:
        return None
    op = {"do": do}
    for k in ("window", "name", "x", "y", "keys", "text", "dir", "direction", "amount", "count",
              "by", "rel", "button", "expect", "effect_px", "hwnd"):
        if k in st:
            op[k] = st[k]
    return op


def compile_arc(name, out=None, dry=False, window=None):
    arcs = _arc_names()
    a = arcs.get(name)
    if not a:
        near = [n for n in arcs if name and name[:4] in (n or "")]
        print(json.dumps({"ok": False, "why": "没有这条弧", "near": near}, ensure_ascii=False))
        return 2
    steps = a.get("steps") or []
    ops = [op for op in (_step_to_op(s) for s in steps) if op]
    # 弧里每个动作都跑在「这条弧自己的窗口上下文」里，脊髓统的 CLI 不会继承这个上下文；
    # 编译时必须把窗口显式写进每个动作，否则 scroll/click 会以「缺 --window」被拒。
    if window:
        for op in ops:
            op.setdefault("window", window)
    skipped = [s.get("do") for s in steps if _step_to_op(s) is None]
    payload = {"arc": name, "ops": ops, "skipped": skipped,
               "note": "只编动手步骤；launch/wait_window/verify/close_window 这类等界面的事留在弧里做"}
    p = out or os.path.join(OUTD, ((name.replace("\\", "_").replace("/", "_")[:40]) or "arc") + ".ops.json")
    os.makedirs(OUTD, exist_ok=True)
    open(p, "w", encoding="utf-8").write(json.dumps(payload, ensure_ascii=False, indent=1))
    res = {"ok": True, "arc": name, "n_ops": len(ops), "skipped": skipped, "path": p, "verbs": [o["do"] for o in ops]}
    if not ops:
        res["ok"] = False
        res["why"] = "这条弧全是等界面/校验步骤（launch/wait/verify），没有可编译的动手动作"
        print(json.dumps(res, ensure_ascii=False))
        return 2
    if dry:
        import subprocess
        # key/type 没有 --dry（真发键、真打字），所以含这两类动词时只做静态校验，绝不执行
        unsafe = [o["do"] for o in ops if o["do"] in ("key", "type", "msg", "drag")]
        if unsafe:
            res["dry_run"] = {"mode": "static_only", "why": "含 %s，无 --dry 语义，不执行" % ",".join(sorted(set(unsafe))),
                              "n_ops": len(ops)}
            print(json.dumps(res, ensure_ascii=False))
            return 0
        flat = []
        for o in ops:
            d = dict(o)
            # 注意：_ops_parse 会把键名前面加 "--"，所以这里只能写 dry，不能写 --dry
            d["dry"] = True
            flat.append(d)
        r = subprocess.run([sys.executable, "-X", "utf8", os.path.join(SP, "脊髓统.py"), "ops",
                            "--ops", json.dumps({"ops": flat}, ensure_ascii=False)],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
        tail = (r.stdout or "").strip().splitlines()
        res["dry_run"] = {"rc": r.returncode, "out_tail": tail[-1][:600] if tail else "", "err": (r.stderr or "")[:300]}
        res["ok"] = (r.returncode == 0)
    print(json.dumps(res, ensure_ascii=False))
    return 0 if res["ok"] else 1


# ---------------- 身份断言 + 直接发 ops ----------------
# 为什么：编成 ops 以后就不再「看」了，可窗口换了位置/换了缩放/换了控件，ops 会照着旧坐标点下去。
# 所以产物要带身份（窗口标题 + DPI + 每个动手目标的落点）。v2（逐步身份重定位）：run 逐步对身份，
# 对不上的那一步按名字重新解析改坐标再点，不再整串失效（弧本身还在，极端情况仍可回退跑慢的）。
# v3（句柄快路）：bake 顺带存每步句柄，run 用 click --handle --dry 快校（≈200ms），失效 --refind 1 按名字
# 重解析，再失败退回 resolve（v2 慢路）。SPINE_MACRO_HANDLE=0 可退回 v2 纯逐步重解析。
_CLICKY = ("click", "rclick", "dbl", "hover", "drag")
# 脊髓统里支持 --handle 的点击类动词（drag 不支持 --handle，走 v2 慢路）
_HANDLE_CLICKY = ("click", "rclick", "dbl", "hover")

def _handle_mode():
    return os.environ.get("SPINE_MACRO_HANDLE", "1") != "0"

def _dpi_scale():
    try:
        import ctypes
        u = ctypes.windll.user32
        try:
            v = u.GetDpiForSystem()
        except Exception:
            v = 96
        return round(int(v) / 96.0, 3)
    except Exception:
        return None

def _first_target(ops):
    for i, o in enumerate(ops):
        if o.get("do") in _CLICKY and (o.get("name") or (o.get("x") is not None and o.get("y") is not None)):
            return i, o
    return None, None

def _live_probe(op):
    """只问「它现在在哪」，不动鼠标、不过让位闸。

    有名字的用 目标.py resolve（纯解析，不碰鼠标）；只有坐标的退回 click --dry。
    用 resolve 的原因：窗口被别的窗口盖住时，click --dry 会以 point_on_window 被拒，
    那样身份断言就变成「窗口必须在最前面」——太苛刻，也不是身份问题。
    """
    import subprocess
    if op.get("name") and op.get("window"):
        r = subprocess.run([sys.executable, "-X", "utf8", os.path.join(SP, "目标.py"), "resolve",
                            "--window", str(op["window"]), "--name", str(op["name"])],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
        tail = (r.stdout or "").strip().splitlines()
        d = {}
        for L in reversed(tail):
            try:
                d = json.loads(L); break
            except Exception:
                continue
        cen = d.get("center") or d.get("at")
        return {"rc": r.returncode, "ok": bool(d.get("ok")), "at": cen, "rect": d.get("rect"),
                "why": d.get("why"), "ms": d.get("ms"), "via": "resolve"}
    args = [sys.executable, "-X", "utf8", os.path.join(SP, "脊髓统.py"), op["do"]]
    for k, v in op.items():
        if k == "do":
            continue
        if v is True:
            args.append("--" + k)
        elif v not in (False, None):
            args += ["--" + k, str(v)]
    args.append("--dry")
    r = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
    tail = (r.stdout or "").strip().splitlines()
    d = {}
    for L in reversed(tail):
        try:
            d = json.loads(L)
            break
        except Exception:
            continue
    res = d.get("resolved") or {}
    return {"rc": r.returncode, "ok": bool(d.get("ok")), "at": d.get("at") or res.get("center"),
            "rect": res.get("rect"), "why": d.get("why"), "ms": d.get("ms")}

def _bake_probe(op):
    """bake 用：name+window 走 click --name --dry（只有 click 支持按名解析），顺带把句柄取回来存进身份。
    句柄与动词无关（存的是控件中心），所以硬编码 click 解析没问题。全程 --dry 不动鼠标。"""
    import subprocess
    if op.get("name") and op.get("window"):
        _args = [sys.executable, "-X", "utf8", os.path.join(SP, "脊髓统.py"), "click",
                 "--name", str(op["name"]), "--window", str(op["window"]), "--dry"]
        if op.get("by"):
            _args += ["--by", str(op["by"])]  # 网页/Electron 目标必须显式 --by web，否则 auto 不走网页层
        r = subprocess.run(_args,
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
        tail = (r.stdout or "").strip().splitlines()
        d = {}
        for L in reversed(tail):
            try:
                d = json.loads(L)
                break
            except Exception:
                continue
        res = d.get("resolved") or {}
        return {"rc": r.returncode, "ok": bool(d.get("ok")), "at": d.get("at") or res.get("center"),
                "rect": res.get("rect"), "handle": d.get("handle"), "by": res.get("by"),
                "why": d.get("why"), "ms": d.get("ms"), "via": "click_dry"}
    return _live_probe(op)

def _probe_handle(op, handle, refind=False):
    """run 用句柄快校：<动词> --handle <h> --dry [--refind 1]，全程不动鼠标。
    成功返回 {ok,at,rect,...}；--refind 成功时 at 是新落点、resolved.rehandle="refind"。"""
    import subprocess
    args = [sys.executable, "-X", "utf8", os.path.join(SP, "脊髓统.py"), op["do"],
            "--handle", str(handle), "--dry"]
    if refind:
        args += ["--refind", "1"]
    r = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
    tail = (r.stdout or "").strip().splitlines()
    d = {}
    for L in reversed(tail):
        try:
            d = json.loads(L)
            break
        except Exception:
            continue
    res = d.get("resolved") or {}
    return {"rc": r.returncode, "ok": bool(d.get("ok")), "at": d.get("at") or res.get("center"),
            "rect": res.get("rect"), "why": d.get("why"), "reason": d.get("reason"),
            "rehandle": res.get("rehandle"), "refind_why": d.get("refind_why"),
            "ms": d.get("ms"), "via": ("handle_refind" if refind else "handle")}

def _dist(a, b):
    if not a or not b:
        return None
    return ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5

def bake(path):
    payload = json.load(open(path, encoding="utf-8"))
    ops = payload.get("ops") or []
    # v2 逐步身份：给每个可探的点击类动作各烘一份落点，run 时逐步对上/重定位，不再只看第一个。
    baked_steps = []
    first_ok = None
    for i, op in enumerate(ops):
        if op.get("do") not in _CLICKY:
            continue
        if not (op.get("name") or (op.get("x") is not None and op.get("y") is not None)):
            continue
        live = _bake_probe(op)
        if not live.get("ok"):
            baked_steps.append({"index": i, "name": op.get("name"), "ok": False,
                                "why": (live.get("why") or "探不到落点")[:120]})
            continue
        st = {"index": i, "name": op.get("name"), "window": op.get("window"),
              "at": live.get("at"), "rect": live.get("rect"), "ok": True}
        if live.get("handle"):
            st["handle"] = live["handle"]
        if live.get("by"):
            st["by"] = live["by"]
        baked_steps.append(st)
        if first_ok is None:
            first_ok = st
    if first_ok is None:
        _n_clicky = sum(1 for op in ops if op.get("do") in _CLICKY)
        if _n_clicky:
            print(json.dumps({"ok": False, "why": "这条宏的点击动作都探不到落点（%d 个），无法做身份断言" % _n_clicky},
                             ensure_ascii=False))
            return 2
        # 2026-11-28：只读链（status/wait/verify 这类没有点击步骤）以前在这里被拒，
        # 于是「开工自检」这种最该常跑的链反而跑不了。现在允许：身份记空，run 不做点击断言。
        payload["identity"] = {
            "window": payload.get("window"), "dpi": _dpi_scale(), "steps": [],
            "baked_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "note": "无点击动作：跳过身份断言（只读链）。run 仍会逐步核 expect/回执。",
        }
        open(path, "w", encoding="utf-8").write(json.dumps(payload, ensure_ascii=False, indent=1))
        print(json.dumps({"ok": True, "baked": payload["identity"], "n_steps": 0, "n_ok": 0,
                          "note": "只读链：无点击步骤，identity.steps 为空"}, ensure_ascii=False))
        return 0
    payload["identity"] = {
        "window": first_ok.get("window") or payload.get("window"),
        "dpi": _dpi_scale(),
        "first_index": first_ok["index"], "first_name": first_ok.get("name"),
        "at": first_ok["at"], "rect": first_ok["rect"],
        "steps": baked_steps,
        "baked_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "note": "逐步身份：每个点击类动作各烘一份落点+句柄；run 用句柄快校（click --handle --dry），失效 --refind 1 按名字重解析，再失败退回 resolve。SPINE_MACRO_HANDLE=0 退回纯逐步重解析。DPI 弱校验（非 DPI 感知进程恒 1.0）。",
    }
    open(path, "w", encoding="utf-8").write(json.dumps(payload, ensure_ascii=False, indent=1))
    print(json.dumps({"ok": True, "baked": payload["identity"],
                      "n_steps": len(baked_steps),
                      "n_ok": sum(1 for s in baked_steps if s.get("ok"))}, ensure_ascii=False))
    return 0

def _iou(a, b):
    if not a or not b or len(a) < 4 or len(b) < 4:
        return None
    ax, ay, aw, ah = a[:4]; bx, by, bw, bh = b[:4]
    x1 = max(ax, bx); y1 = max(ay, by); x2 = min(ax + aw, bx + bw); y2 = min(ay + ah, by + bh)
    if x2 <= x1 or y2 <= y1:
        return 0.0
    inter = (x2 - x1) * (y2 - y1)
    return inter / float(aw * ah + bw * bh - inter)

def _ops_chain(c, ops):
    """2026-11-28：整条 ops 先一次发（快路、保持原子性）；失败后按 恢复 策略
    只重发「失败步及其之后」的后缀，不重跑前面的写操作。返回合并后的结果 dict。"""
    r = c.ops(ops)
    d2 = r.get("result") if isinstance(r.get("result"), dict) else r
    if not isinstance(d2, dict):
        return {"ok": False, "why": "ops 返回不是对象", "raw": str(r)[:300]}
    if d2.get("ok") or _恢复 is None:
        return d2
    merged = list(d2.get("steps") or [])
    tr = _恢复.Tracker()
    attempts = 0
    while True:
        if not merged:
            break
        last = merged[-1]
        k = int(last.get("i") or 0)
        if k >= len(ops):
            break
        op = ops[k] if isinstance(ops[k], dict) else {}
        ev = last.get("result") if isinstance(last.get("result"), dict) else {
            "ok": False, "why": last.get("why") or "", "effect": last.get("state")}
        cls = _恢复.classify(ev, kind=str(op.get("do") or ""))
        pol = _恢复.retry_policy(cls, str(op.get("do") or ""), json.dumps(op, ensure_ascii=False))
        tr.on_failure(cls, target=str(op.get("name") or "") or None)
        print("  恢复判定：%s / %s" % (cls, pol.get("why")), flush=True)
        if pol.get("human_required") or tr.should_give_up() or attempts >= int(pol.get("auto_retry") or 0):
            d2["recovery"] = {"cls": cls, "retries": attempts, "next": "give_up",
                              "reason": tr.give_up_reason or pol.get("why"),
                              "policy": pol.get("why"),
                              "tracker": {"consecutive": tr.consecutive, "total": tr.total,
                                          "gave_up": bool(tr.gave_up)}}
            break
        attempts += 1
        print("  第 %d 步失败 → 重发第 %d 步之后的后缀（第 %d 次重试）" % (k, k, attempts), flush=True)
        r2 = c.ops(ops[k:])
        d2b = r2.get("result") if isinstance(r2.get("result"), dict) else r2
        if not isinstance(d2b, dict):
            break
        # 这次重试会把第 k 步重跑：旧的失败记录换成新结果，别在 steps 里留两条 i=k
        while merged and int(merged[-1].get("i") or 0) == k and not merged[-1].get("ok"):
            merged.pop()
        for s in (d2b.get("steps") or []):
            if isinstance(s, dict):
                s["i"] = k + int(s.get("i") or 0)
            merged.append(s)
        d2["steps"] = merged
        d2["ok_n"] = sum(1 for s in merged if isinstance(s, dict) and s.get("ok"))
        d2["n"] = len(merged)
        d2["remaining"] = max(0, len(ops) - len(merged))
        if d2b.get("ok"):
            d2["ok"] = True
            d2["retries"] = attempts
            break
    return d2


def _ops_local(ops):
    """本进程直接起一个 脊髓统.py ops 子进程（服务内跑宏时用，避免服务调自己死等）。"""
    r = subprocess.run([sys.executable, "-X", "utf8", os.path.join(SP, "脊髓统.py"), "ops",
                        "--ops", json.dumps({"ops": ops}, ensure_ascii=False), "--allow-write"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
    lines = (r.stdout or "").strip().splitlines()
    for ln in reversed(lines):
        if ln.startswith("{"):
            try:
                return json.loads(ln)
            except Exception:
                continue
    return {"ok": False, "rc": r.returncode, "why": "ops 子进程没有回 JSON：%s" % (r.stderr or "")[:300]}


def run(path, owner="macrorun"):
    payload = json.load(open(path, encoding="utf-8"))
    ops = payload.get("ops") or []
    ident = payload.get("identity")
    baked_now = False
    if not ident or not ident.get("steps"):
        # 没有身份，或老文件只有 first_target 单点身份 → 重新烘焙成逐步
        r = bake(path)
        if r != 0:
            return 2
        payload = json.load(open(path, encoding="utf-8"))
        ident = payload.get("identity")
        baked_now = True
    dpi_now = _dpi_scale()
    checks = []
    if ident.get("dpi") is not None and dpi_now is not None:
        checks.append({"name": "dpi", "ok": abs(ident["dpi"] - dpi_now) < 0.01,
                       "baked": ident["dpi"], "now": dpi_now})
    # v2 逐步身份重定位：每个点击类动作对上就照旧，对不上按名字重新解析改坐标，不再整串失效。
    relocated = []
    bad = []
    for st in (ident.get("steps") or []):
        i = st.get("index")
        if i is None or i >= len(ops):
            continue
        op = ops[i]
        if not st.get("ok"):
            bad.append({"i": i, "name": op.get("name"),
                        "why": (st.get("why") or "bake 时这步没探到落点")[:160]})
            continue
        live = None
        how = "resolve"
        # v3 句柄快路：bake 存了句柄 + 这动词支持 --handle → <动词> --handle --dry 快校（≈200ms）
        if _handle_mode() and st.get("handle") and op.get("do") in _HANDLE_CLICKY:
            live = _probe_handle(op, st["handle"])
            if live.get("ok"):
                how = "handle"
            else:
                r2 = _probe_handle(op, st["handle"], refind=True)
                if r2.get("ok"):
                    live = r2
                    how = "refind"
                else:
                    live = None
        if live is None:
            live = _live_probe(op)
        if not live.get("ok"):
            bad.append({"i": i, "name": op.get("name"),
                        "why": (live.get("why") or "重新解析失败")[:160]})
            continue
        d = _dist(st.get("at"), live.get("at"))
        iou = _iou(st.get("rect"), live.get("rect"))
        geo_ok = (d is not None and d <= 24) or (iou is not None and iou >= 0.8)
        if geo_ok:
            relocated.append({"i": i, "name": op.get("name"), "relocated": False, "how": how,
                              "dist_px": round(d, 1) if d is not None else None,
                              "iou": round(iou, 3) if iou is not None else None})
            continue
        # 对不上 → 重新解析：把这一步坐标改到当前落点，别照旧坐标点
        if op.get("name") and live.get("at") and len(live.get("at")) >= 2:
            op["x"] = int(live["at"][0])
            op["y"] = int(live["at"][1])
            relocated.append({"i": i, "name": op.get("name"), "relocated": True, "how": how,
                              "baked_at": st.get("at"), "now_at": live.get("at"),
                              "dist_px": round(d, 1) if d is not None else None,
                              "iou": round(iou, 3) if iou is not None else None})
        else:
            bad.append({"i": i, "name": op.get("name"),
                        "why": "对不上且无名字/新落点，无法重新解析",
                        "dist_px": round(d, 1) if d is not None else None,
                        "iou": round(iou, 3) if iou is not None else None})
    # 安全闸（verifier 2026-11-27 抓到）：任何一步身份无法确认/无法重定位，一律不发 ops。
    # 旧行为是「保留原坐标继续发」，窗口关了/换了页面就会点到旧坐标上，还报 identity=ok。
    if bad and os.environ.get("SPINE_MACRO_FORCE", "0") != "1":
        _rec = _recover_receipt({"ok": False, "reason": "identity_changed",
                                 "why": "有 %d 步身份无法确认或重定位" % len(bad)},
                                "ops", "", "identity_changed：%d 步身份无法确认或重定位" % len(bad))
        _body = {"ok": False, "rc": 3, "reason": "identity_changed",
                 "why": "有 %d 步身份无法确认或重定位，已拒绝发送 ops（不点旧坐标）。确认要强行跑设 SPINE_MACRO_FORCE=1" % len(bad),
                 "bad_steps": bad, "relocated": relocated, "checks": checks,
                 "path": path}
        if _rec:
            _body["recovery"] = _rec
        print(json.dumps(_body, ensure_ascii=False))
        return 3
    try:
        sys.path.insert(0, SP)
        if os.environ.get("SPINE_OPS_INPROC") == "1":
            # 从 8814 服务里调进来时，服务是单线程：再走 Client 等于让服务等它自己，必失败。
            # 所以在本进程里另起一个 python 跑 ops（跟 dry-run 同一条路），结果形状对齐 Client。
            r = {"result": _ops_local(ops)}
        else:
            from 客户端 import Client
            c = Client(owner=owner)
            r = {"result": _ops_chain(c, ops)}
            c.close()
    except Exception as e:
        _rec = _recover_receipt({"ok": False, "why": "发 ops 失败：%s" % e}, "ops", "",
                                "发 ops 失败：%s" % e)
        _body = {"ok": False, "why": "发 ops 失败：%s" % e, "checks": checks,
                 "relocated": relocated}
        if _rec:
            _body["recovery"] = _rec
        print(json.dumps(_body, ensure_ascii=False))
        return 2
    d2 = r.get("result") if isinstance(r.get("result"), dict) else r
    n_relocated = sum(1 for x in relocated if x.get("relocated"))
    out = {"ok": bool(d2.get("ok")), "checks": checks, "baked_now": baked_now,
           "relocated": relocated, "n_relocated": n_relocated,
           "n": d2.get("n"), "ok_n": d2.get("ok_n"), "total_ms": d2.get("total_ms"),
           "identity": ("relocated" if n_relocated else "ok"), "path": path}
    if not out["ok"]:
        # 跨步重试已经给过判定就沿用，别再盖一条 unknown
        _rec = d2.get("recovery") if isinstance(d2.get("recovery"), dict) else _recover_receipt(
            {"ok": False, "why": d2.get("why") or d2.get("note") or "ops 不 ok"},
            "ops", json.dumps(ops, ensure_ascii=False)[:2000],
            d2.get("why") or d2.get("note") or "ops 不 ok")
        if _rec:
            out["recovery"] = _rec
    print(json.dumps(out, ensure_ascii=False))
    return 0 if out["ok"] else 1


# ---------------- 宏库：业务链模板 ----------------
# 为什么要有这一层：宏.py 原来只会把「一条弧」编成一串 ops，解决的是「动手」；
# 真实业务是「起浏览器→验登录→门禁→截图→关掉」这种多段链，其中只有一段能编译成 ops。
# 宏库把这种链登记成模板，按步骤类型交回现有执行器，不复制执行器本身：
#   arc  → 弧.py（launch/wait/verify/gate/close 都留在弧里）
#   ops  → 现有 run()（身份断言 + bake + 三档句柄校验原样复用）
#   call → 脊髓统只读动词（只看不改：status/elements/find/see/selfcheck/...）
#   wait → 本进程等；human → 停链交回人
# 风险闸：read 默认可跑；write 要 --allow-write；publish 永不执行（发布只能人/Lead 走弧.py）。
LIBF = os.path.join(OUTD, "宏库.json")
LIB_SCHEMA = 1
CHAIN_GLOB = os.path.join(OUTD, "*.chain.json")
RISK_ORDER = {"read": 0, "write": 1, "publish": 2}
STEP_KINDS = ("arc", "ops", "wait", "call", "human")
CALL_VERBS = ("status", "elements", "find", "see", "selfcheck", "preflight", "vitals", "icons")
CALL_WRITE_VERBS = ("click", "type", "key")  # 2026-11-28.34：write-risk 链可用，跑时仍要 --allow-write
POST_KINDS = ("all_ok", "window", "find", "expect")
DEMO_DIR = os.path.join(OUTD, "演示")
_PH = re.compile(r"\{\{([A-Za-z0-9_\-]{1,40})\}\}")


def _read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _write_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def _ts():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _ph_walk(obj, out):
    if isinstance(obj, str):
        out.update(_PH.findall(obj))
    elif isinstance(obj, dict):
        for v in obj.values():
            _ph_walk(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _ph_walk(v, out)
    return out


def _ph_fill(obj, params):
    if isinstance(obj, str):
        return _PH.sub(lambda m: str(params.get(m.group(1), m.group(0))), obj)
    if isinstance(obj, list):
        return [_ph_fill(v, params) for v in obj]
    if isinstance(obj, dict):
        return {k: _ph_fill(v, params) for k, v in obj.items()}
    return obj


def _template_errors(t, arcs=None):
    """模板校验：只做静态检查，不碰窗口、不跑脚本。返回 (errors, warnings)。"""
    errs, warns = [], []
    if not isinstance(t, dict):
        return ["模板必须是 JSON 对象"], []
    for k in ("schema", "id", "title", "business", "risk", "steps"):
        if k not in t:
            errs.append("缺字段 %s" % k)
    if t.get("schema") != 1:
        errs.append("schema 必须是 1")
    cid = str(t.get("id") or "")
    if not re.match(r"^[a-z0-9][a-z0-9._-]{1,63}$", cid):
        errs.append("id 只能小写字母/数字/._-，2–64 字")
    if t.get("risk") not in RISK_ORDER:
        errs.append("risk 只能是 read/write/publish")
    params = t.get("params") or {}
    if not isinstance(params, dict):
        errs.append("params 必须是对象")
        params = {}
    for k, v in params.items():
        if not isinstance(v, dict):
            errs.append("params.%s 必须是对象（可放 default/required/desc）" % k)
    steps = t.get("steps")
    if not isinstance(steps, list) or not steps:
        errs.append("steps 必须是非空数组")
        return errs, warns
    if arcs is None:
        arcs = _arc_names()
    used = set()
    for i, st in enumerate(steps, 1):
        if not isinstance(st, dict):
            errs.append("第 %d 步不是对象" % i)
            continue
        do = st.get("do")
        if do not in STEP_KINDS:
            errs.append("第 %d 步 do=%r 不认（只认 %s）" % (i, do, "/".join(STEP_KINDS)))
            continue
        if do == "arc":
            if not st.get("arc"):
                errs.append("第 %d 步 arc 缺弧名" % i)
            elif st["arc"] not in arcs:
                errs.append("第 %d 步弧不存在：%s" % (i, st["arc"]))
        elif do == "ops":
            ops = st.get("ops")
            if not isinstance(ops, list) or not ops:
                errs.append("第 %d 步 ops 必须是非空数组" % i)
            else:
                for j, op in enumerate(ops, 1):
                    if not isinstance(op, dict) or not op.get("do"):
                        errs.append("第 %d 步第 %d 个 op 缺 do" % (i, j))
        elif do == "wait":
            sec = st.get("seconds")
            if not isinstance(sec, (int, float)) or sec < 0 or sec > 600:
                errs.append("第 %d 步 wait.seconds 要 0–600" % i)
        elif do == "call":
            _v = st.get("verb")
            _risk = t.get("risk") or "read"
            if _v not in CALL_VERBS and not (_v in CALL_WRITE_VERBS and _risk in ("write", "publish")):
                errs.append("第 %d 步 call.verb 不认识：%s（只读动词 %s；write 链另可用 %s）"
                            % (i, _v, "/".join(CALL_VERBS), "/".join(CALL_WRITE_VERBS)))
            args = st.get("args", [])
            if not isinstance(args, list) or not all(isinstance(x, str) for x in args):
                errs.append("第 %d 步 call.args 必须是字符串数组" % i)
        elif do == "human":
            if not st.get("text"):
                errs.append("第 %d 步 human 要写 text（交回人要做什么）" % i)
        for ph in _ph_walk(st, set()):
            used.add(ph)
            if ph not in params:
                errs.append("第 %d 步用了未声明参数 {{%s}}" % (i, ph))
    if t.get("risk") == "publish" and not any(
            isinstance(s, dict) and s.get("do") == "human" for s in steps):
        errs.append("publish 链必须含 human 步骤：发布只由人确认")
    for k in params:
        if k not in used:
            warns.append("参数 %s 没在 steps 里用" % k)
    for i, st in enumerate(steps, 1):
        if isinstance(st, dict) and st.get("do") == "ops" and not st.get("identity"):
            if any(isinstance(o, dict) and o.get("do") in _CLICKY for o in (st.get("ops") or [])):
                warns.append("第 %d 步 ops 还没有 identity（首跑会自动 bake）" % i)
    if t.get("risk") == "read":
        for i, st in enumerate(steps, 1):
            if not isinstance(st, dict):
                continue
            if st.get("do") == "arc":
                warns.append("第 %d 步是 arc：read 链里要确认这条弧只读，否则把 risk 改 write" % i)
            if st.get("do") == "ops":
                bad_ops = [o.get("do") for o in (st.get("ops") or [])
                           if isinstance(o, dict) and o.get("do") in ACT_VERBS]
                if bad_ops:
                    errs.append("第 %d 步 read 链不能含动手 ops（%s）；要动界面把 risk 改 write"
                                % (i, "/".join(sorted(set(bad_ops)))))
    post = t.get("post")
    if post is not None:
        if not isinstance(post, list):
            errs.append("post 必须是数组")
        else:
            for j, p in enumerate(post, 1):
                if not isinstance(p, dict) or p.get("kind") not in POST_KINDS:
                    errs.append("post 第 %d 条 kind 只能是 %s" % (j, "/".join(POST_KINDS)))
                    continue
                if p.get("kind") == "window":
                    if not str(p.get("title") or "").strip():
                        errs.append("post 第 %d 条 window 缺 title" % j)
                    if p.get("mode") not in ("exists", "absent", "fg"):
                        errs.append("post 第 %d 条 window.mode 只能是 exists/absent/fg" % j)
                elif p.get("kind") == "find":
                    if not str(p.get("name") or "").strip():
                        errs.append("post 第 %d 条 find 缺 name（要找回的控件名/可见文本）" % j)
    return errs, warns


def lib_reindex(write=True):
    """扫 宏\\*.chain.json 重建索引；统计数从旧索引按 id 继承。"""
    old = _read_json(LIBF, {}) or {}
    stats = {}
    for r in old.get("templates", []):
        if isinstance(r, dict) and r.get("id"):
            stats[r["id"]] = r.get("stats") or {}
    recs = []
    for p in sorted(glob.glob(CHAIN_GLOB)):
        t = _read_json(p, None)
        errs, warns = _template_errors(t)
        cid = (t or {}).get("id")
        recs.append({
            "id": cid,
            "title": (t or {}).get("title"),
            "business": (t or {}).get("business"),
            "risk": (t or {}).get("risk"),
            "n_steps": len(((t or {}).get("steps") or [])),
            "file": os.path.basename(p),
            "updated": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(os.path.getmtime(p))),
            "valid": not errs,
            "errors": errs,
            "warnings": warns,
            "stats": stats.get(cid) or {"runs": 0, "ok": 0, "fail": 0, "ms": []},
        })
    seen = {}
    for r in recs:
        if not r["id"]:
            continue
        if r["id"] in seen:
            for rr in (r, seen[r["id"]]):
                rr["valid"] = False
                rr["errors"] = list(rr["errors"]) + ["id 重复：%s" % r["id"]]
        else:
            seen[r["id"]] = r
    biz = {}
    for r in recs:
        if r.get("business"):
            biz[r["business"]] = biz.get(r["business"], 0) + 1
    d = {"schema": LIB_SCHEMA, "updated": _ts(), "dir": OUTD,
         "n": len(recs), "businesses": biz, "templates": recs}
    if write:
        os.makedirs(OUTD, exist_ok=True)
        _write_json(LIBF, d)
    return d


def _chain_rec(ref):
    d = lib_reindex(write=True)
    for r in d["templates"]:
        if ref and r.get("id") == ref:
            return r, d
    for r in d["templates"]:
        if ref and (ref in (r.get("title") or "") or ref in (r.get("id") or "")):
            return r, d
    return None, d


def _lib_list(a):
    d = lib_reindex(write=True)
    recs = d["templates"]
    if a.business:
        recs = [r for r in recs if a.business in (r.get("business") or "")]
    if a.risk:
        recs = [r for r in recs if r.get("risk") == a.risk]
    if a.json:
        print(json.dumps({"n": len(recs), "templates": recs}, ensure_ascii=False, indent=1))
        return 0
    print("宏库 %s  共 %d 条（筛选后 %d）  %s" % (OUTD, d["n"], len(recs), d["updated"]))
    print("%-26s %-12s %-7s %-4s %-7s %-3s %s" % ("id", "业务", "风险", "步", "跑/成", "坏", "标题"))
    for r in recs:
        s = r.get("stats") or {}
        print("%-26s %-12s %-7s %-4d %-7s %-3s %s" % (
            r.get("id") or "?", r.get("business") or "-", r.get("risk") or "?",
            r.get("n_steps") or 0, "%s/%s" % (s.get("runs", 0), s.get("ok", 0)),
            "" if r.get("valid") else "!", r.get("title") or ""))
    bad = [r for r in recs if not r.get("valid")]
    if bad:
        print("校验不过 %d 条：%s（用 library check 看原因）" % (
            len(bad), ", ".join(str(r.get("id")) for r in bad)))
    return 0


def _lib_show(a):
    ref = a.id or a.ref
    rec, _ = _chain_rec(ref)
    if not rec:
        print(json.dumps({"ok": False, "why": "没有这条模板", "id": ref}, ensure_ascii=False))
        return 2
    t = _read_json(os.path.join(OUTD, rec["file"]), None)
    errs, warns = _template_errors(t)
    out = {"ok": not errs, "template": t, "errors": errs, "warnings": warns,
           "params_default": {k: v.get("default") for k, v in ((t or {}).get("params") or {}).items()
                              if isinstance(v, dict) and "default" in v}}
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0 if not errs else 1


def _lib_add(a):
    if not a.file:
        print(json.dumps({"ok": False, "why": "要 --file 模板 JSON"}, ensure_ascii=False))
        return 2
    t = _read_json(a.file, None)
    errs, warns = _template_errors(t)
    if errs:
        print(json.dumps({"ok": False, "why": "模板校验不过", "errors": errs}, ensure_ascii=False))
        return 2
    cid = t["id"]
    dst = os.path.join(OUTD, cid + ".chain.json")
    if os.path.exists(dst) and not a.force:
        print(json.dumps({"ok": False, "why": "已有同名模板；要覆盖加 --force（会先备份）",
                          "path": dst}, ensure_ascii=False))
        return 2
    os.makedirs(OUTD, exist_ok=True)
    if os.path.exists(dst):
        bak = dst + ".bak-before-library-20261127"
        n = 1
        while os.path.exists(bak):
            bak = dst + ".bak-before-library-20261127.%d" % n
            n += 1
        os.replace(dst, bak)
        print("backup", bak)
    _write_json(dst, t)
    d = lib_reindex(write=True)
    print(json.dumps({"ok": True, "id": cid, "path": dst, "n": d["n"],
                      "warnings": warns}, ensure_ascii=False))
    return 0


def _lib_check(a):
    d = lib_reindex(write=True)
    bad = [r for r in d["templates"] if not r.get("valid")]
    warns = [r for r in d["templates"] if r.get("warnings")]
    out = {"ok": not bad, "n": d["n"],
           "bad": [{"id": r.get("id"), "errors": r.get("errors")} for r in bad],
           "warn": [{"id": r.get("id"), "warnings": r.get("warnings")} for r in warns]}
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0 if not bad else 1


def _lib_compile(a):
    if not a.arc or not a.id:
        print(json.dumps({"ok": False, "why": "compile 要 --arc 和 --id"}, ensure_ascii=False))
        return 2
    arcs = _arc_names()
    arc = arcs.get(a.arc)
    if not arc:
        near = [n for n in arcs if a.arc and a.arc[:4] in (n or "")]
        print(json.dumps({"ok": False, "why": "没有这条弧", "near": near}, ensure_ascii=False))
        return 2
    steps = arc.get("steps") or []
    ops = [op for op in (_step_to_op(s) for s in steps) if op]
    skipped = [s.get("do") for s in steps if _step_to_op(s) is None]
    if a.window:
        for op in ops:
            op.setdefault("window", a.window)
    risk = a.risk or ("write" if ops else "read")
    t = {"schema": 1, "id": a.id, "title": a.title or ("宏库·" + a.arc),
         "business": a.business or "未分类", "risk": risk, "source_arc": a.arc,
         "params": {}, "steps": [], "notes": ""}
    if ops and not skipped:
        t["steps"] = [{"do": "ops", "ops": ops}]
        t["notes"] = "由纯动手弧编译；首跑 bake 身份，之后逐步对身份/重定位。"
    elif ops and skipped:
        t["steps"] = [{"do": "arc", "arc": a.arc}]
        t["notes"] = ("这条弧混了动手与等界面步骤（%s），按顺序只能整条交给 弧.py 跑；"
                      "宏库负责登记、参数、风险闸与统计。" % "/".join(str(x) for x in skipped))
    else:
        t["steps"] = [{"do": "arc", "arc": a.arc}]
        t["notes"] = "纯等界面/校验弧，整条交给 弧.py。"
    errs, warns = _template_errors(t, arcs=arcs)
    out = {"ok": not errs, "dry": bool(a.dry), "template": t, "errors": errs, "warnings": warns,
           "n_ops": len(ops), "skipped": skipped, "path": None}
    if a.dry:
        print(json.dumps(out, ensure_ascii=False, indent=1))
        return 0 if not errs else 1
    if errs:
        print(json.dumps(out, ensure_ascii=False))
        return 2
    dst = os.path.join(OUTD, a.id + ".chain.json")
    if os.path.exists(dst) and not a.force:
        print(json.dumps({"ok": False, "why": "已有同名模板；要覆盖加 --force", "path": dst},
                         ensure_ascii=False))
        return 2
    _write_json(dst, t)
    d = lib_reindex(write=True)
    out.update({"path": dst, "n": d["n"]})
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


def _arc_cmd(name):
    return [sys.executable, "-X", "utf8", os.path.join(SP, "弧.py"), name]


def _spine_cmd(verb, args):
    return [sys.executable, "-X", "utf8", os.path.join(SP, "脊髓统.py"), verb] + list(args)


def _run_sub(cmd, timeout):
    import subprocess as _sp
    r = _sp.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    lines = [L for L in (r.stdout or "").strip().splitlines() if L.strip()]
    tail = lines[-3:]
    d = {}
    for L in reversed(tail):
        try:
            d = json.loads(L)
            break
        except Exception:
            continue
    return r, d, tail


def _merge_params(t, sets):
    spec = t.get("params") or {}
    out = {k: v.get("default") for k, v in spec.items()
           if isinstance(v, dict) and "default" in v}
    bad = []
    for s in sets or []:
        if "=" not in s:
            bad.append("--set %r 不是 k=v" % s)
            continue
        k, v = s.split("=", 1)
        if k not in spec:
            bad.append("未知参数 %s（模板只有 %s）" % (k, ", ".join(spec) or "无"))
            continue
        out[k] = v
    for k, v in spec.items():
        if isinstance(v, dict) and v.get("required") and k not in out:
            bad.append("缺必填参数 %s" % k)
    return out, bad


def _ops_inline(ops, identity, owner):
    """ops 段复用现有 run()：临时文件保留 identity/bake/三档校验语义，跑完把新身份带回来。"""
    os.makedirs(OUTD, exist_ok=True)
    fd, p = tempfile.mkstemp(prefix="chain_", suffix=".ops.json", dir=OUTD)
    os.close(fd)
    try:
        payload = {"ops": ops, "chain": True}
        if identity:
            payload["identity"] = identity
        with open(p, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=1)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = run(p, owner)
        txt = buf.getvalue().strip()
        d = {}
        for L in reversed(txt.splitlines()):
            try:
                d = json.loads(L)
                break
            except Exception:
                continue
        after = _read_json(p, {}) or {}
        return {"rc": rc, "ok": bool(d.get("ok")), "out": d,
                "identity": after.get("identity"), "tail": txt[-400:]}
    finally:
        try:
            os.remove(p)
        except Exception:
            pass


def _stats_bump(cid, ok, ms, paused=False):
    d = _read_json(LIBF, None)
    if not isinstance(d, dict):
        d = lib_reindex(write=False)
    for rec in d.get("templates", []):
        if rec.get("id") != cid:
            continue
        s = rec.setdefault("stats", {"runs": 0, "ok": 0, "fail": 0, "ms": []})
        s["runs"] = int(s.get("runs") or 0) + 1
        if paused:
            s["paused"] = int(s.get("paused") or 0) + 1
        else:
            s["ok" if ok else "fail"] = int(s.get("ok" if ok else "fail") or 0) + 1
        s["ms"] = (list(s.get("ms") or []) + [int(ms)])[-20:]
        s["p50_ms"] = int(statistics.median(s["ms"])) if s["ms"] else None
        s["last"] = _ts()
        s["last_ok"] = (None if paused else bool(ok))
    d["updated"] = _ts()
    _write_json(LIBF, d)


def _check_requires(reqs):
    """返回 (缺失清单, 提示清单)。optional:true 的条件没满足只算提示，不拦（2026-11-28.32）。

    场景：链第一步自己开浏览器，但 requires 写的是「浏览器窗口在」——那是跑完才有的状态。
    """
    try:
        import 目标 as _T
    except Exception as e:
        return [{"kind": "self", "why": "导入 目标.py 失败：%s" % e}], []
    miss, warns = [], []

    def _add(bucket, item, r):
        (warns if (r or {}).get("optional") else bucket).append(item)

    for r in reqs or []:
        k = (r or {}).get("kind")
        if k == "window":
            w, why = _T.pick_window(r.get("title") or "")
            if not w:
                _add(miss, {"kind": "window", "title": r.get("title"), "why": str(why)[:120]}, r)
        elif k == "process":
            exe = (r.get("exe") or "").lower()
            hit = any(exe in (w.get("_exe") or "").lower() for w in _T.enum_windows())
            if not hit:
                _add(miss, {"kind": "process", "exe": r.get("exe"), "why": "没有这个进程的窗口"}, r)
        elif k == "cdp":
            _w, _why = _T.pick_window(r.get("title") or "")
            if not _w:
                _add(miss, {"kind": "cdp", "title": r.get("title"), "why": str(_why)[:120]}, r)
            else:
                _p, _pwhy = _T.web_page_for_window(_w)
                if not _p:
                    _add(miss, {"kind": "cdp", "title": r.get("title"), "why": str(_pwhy)[:120]}, r)
        else:
            _add(miss, {"kind": k or "?", "why": "未知的前置条件类型（只认 window/process/cdp）"}, r)
    return miss, warns


def _lib_run(a):
    ref = a.id or a.ref
    if not ref:
        print(json.dumps({"ok": False, "why": "run 要 --id（或标题片段）"}, ensure_ascii=False))
        return 2
    lib_reindex(write=True)
    rec, _ = _chain_rec(ref)
    if not rec:
        print(json.dumps({"ok": False, "why": "没有这条模板", "id": ref}, ensure_ascii=False))
        return 2
    t = _read_json(os.path.join(OUTD, rec["file"]), None)
    errs, warns = _template_errors(t)
    if errs:
        print(json.dumps({"ok": False, "why": "模板校验不过，拒绝运行", "errors": errs},
                         ensure_ascii=False))
        return 2
    risk = t.get("risk")
    if risk == "publish" and not a.dry:
        print(json.dumps({"ok": False, "rc": 2, "reason": "publish_forbidden",
                          "why": "发布类业务链不由宏库执行：发布/上传只能人确认，走 弧.py 或人工。--dry 只用于看计划。",
                          "id": t["id"]}, ensure_ascii=False))
        return 2
    if risk == "write" and not a.allow_write and not a.dry:
        print(json.dumps({"ok": False, "rc": 2, "reason": "write_needs_allow",
                          "why": "这条链会改界面（开窗/滚动/点击/打字）。确认要跑加 --allow-write；只看计划用 --dry。",
                          "id": t["id"]}, ensure_ascii=False))
        return 2
    if not a.dry:
        _miss, _warns = _check_requires(t.get("requires"))
        if _miss:
            print(json.dumps({"ok": False, "rc": 4, "reason": "missing_requirement",
                              "why": "前置条件没满足，没开始跑（缺什么见 missing）",
                              "missing": _miss, "id": t["id"],
                              "hint": "先把窗口/进程/调试端口准备好；或加 --dry 只看计划"},
                             ensure_ascii=False))
            return 4
        if _warns:
            print("[requires] 只提示不拦：%s" % json.dumps(_warns, ensure_ascii=False), file=sys.stderr)
    # 2026-11-28.41：控制闸——步骤上限 / 时间预算 / 写链没有 post 要出声
    _steps = t.get("steps") or []
    if len(_steps) > int(getattr(a, "max_steps", 40) or 40):
        print(json.dumps({"ok": False, "rc": 2, "reason": "too_many_steps",
                          "why": "链有 %d 步，超过上限 %d；太长就拆成两条" % (len(_steps), a.max_steps),
                          "id": t["id"]}, ensure_ascii=False))
        return 2
    if risk == "write" and not t.get("post"):
        print("[control] 这条写链没有 post 断言：步骤 ok 只能说发得出去，不能证明结果对不对", file=sys.stderr)
    params, perr = _merge_params(t, a.set)
    if perr:
        print(json.dumps({"ok": False, "why": "参数不对", "errors": perr}, ensure_ascii=False))
        return 2
    steps = _ph_fill(t["steps"], params)
    t0 = time.time()
    res, ok_all, paused = [], True, False
    stop = not a.keep_going
    n = len(steps)
    _t0 = time.time()
    _budget = int(getattr(a, "budget_ms", 180000) or 180000)
    for i, st in enumerate(steps, 1):
        # 2026-11-28.41：时间预算——超了就在这一步之前停，不带着跑
        _used = int((time.time() - _t0) * 1000)
        if not a.dry and _used > _budget:
            print(json.dumps({"ok": False, "rc": 3, "reason": "over_budget",
                              "why": "用到 %dms，超过预算 %dms；停在整步边界（已完成 %d/%d）" % (_used, _budget, i - 1, n),
                              "id": t["id"], "steps_done": i - 1, "budget_ms": _budget,
                              "total_ms": _used}, ensure_ascii=False))
            return 3
        do = st.get("do")
        item = {"i": i, "do": do}
        if do == "arc":
            item["arc"] = st.get("arc")
            if a.dry:
                item.update({"ok": True, "would": _arc_cmd(st.get("arc"))})
            else:
                r, d, tail = _run_sub(_arc_cmd(st.get("arc")), 900)
                item.update({"ok": r.returncode == 0, "rc": r.returncode, "tail": tail,
                             "err": (r.stderr or "")[-300:]})
        elif do == "ops":
            ops = st.get("ops") or []
            item.update({"n": len(ops), "verbs": [o.get("do") for o in ops]})
            if a.dry:
                item.update({"ok": True, "would": {"ops": ops,
                                                   "identity": "有" if st.get("identity") else "无（首跑 bake）"}})
            else:
                r = _ops_inline(ops, st.get("identity"), a.owner)
                if r.get("identity"):
                    st["identity"] = r["identity"]
                o = r.get("out") or {}
                item.update({"ok": bool(r.get("ok")), "rc": r.get("rc"), "ms": o.get("total_ms"),
                             "relocated": o.get("n_relocated"), "why": o.get("why"),
                             "identity": "relocated" if o.get("n_relocated") else "ok"})
        elif do == "wait":
            sec = float(st.get("seconds") or 0)
            item["seconds"] = sec
            if a.dry:
                item.update({"ok": True, "would": "sleep %.1fs" % sec})
            else:
                time.sleep(sec)
                item["ok"] = True
        elif do == "call":
            verb = st.get("verb")
            args = [str(x) for x in (st.get("args") or [])]
            cmd = _spine_cmd(verb, args)
            item.update({"verb": verb, "args": args})
            if a.dry:
                item.update({"ok": True, "would": cmd})
            else:
                r, d, tail = _run_sub(cmd, 180)
                ok, why = r.returncode == 0, None
                if st.get("expect_ok") and not d.get("ok"):
                    ok, why = False, "JSON 里 ok 不为真"
                exp = st.get("expect")
                if exp and exp not in (r.stdout or ""):
                    ok, why = False, "输出缺「%s」" % exp
                item.update({"ok": ok, "rc": r.returncode, "json": d or None,
                             "tail": tail, "why": why})
        elif do == "human":
            if a.dry:
                item.update({"ok": True, "would": "停链交回人：" + str(st.get("text"))})
            else:
                item.update({"ok": False, "paused": True, "text": st.get("text")})
                paused = True
        res.append(item)
        if paused:
            break
        if not item.get("ok"):
            ok_all = False
            if stop:
                break
    if len(res) < n:
        for j in range(len(res) + 1, n + 1):
            res.append({"i": j, "do": (steps[j - 1] or {}).get("do"), "ok": None,
                        "skipped": "前一步失败/要人"})
    post = _ph_fill(t.get("post") or [], params)
    post_res, post_fail = [], False
    if post:
        if a.dry:
            post_res = [{"kind": p.get("kind"), "ok": None, "would": p} for p in post]
        elif not paused:
            post_res = _post_check(post, res)
            post_fail = any(x.get("ok") is False for x in post_res)
            if post_fail:
                ok_all = False
    total = int((time.time() - t0) * 1000)
    executed = (not a.dry) and any(x.get("ok") is not None and not x.get("skipped") for x in res)
    if executed:
        _stats_bump(t["id"], bool(ok_all and not paused), total, paused=paused)
    out = {"ok": bool(ok_all and not paused), "dry": bool(a.dry), "id": t["id"], "risk": risk,
           "params": params, "n": n, "ok_n": sum(1 for x in res if x.get("ok") is True),
           "paused": paused, "total_ms": total, "steps": res, "warnings": warns,
           "post": post_res, "post_fail": post_fail}
    if a.dry:
        out["note"] = "dry：只出计划，没有执行任何脚本/动作"
    if not out["ok"]:
        _why = ""
        if post_fail:
            _p = next((x for x in post_res if x.get("ok") is False), None)
            _why = ((_p or {}).get("why") or "后置条件不过")
        elif paused:
            _p = next((x for x in res if x.get("paused")), None)
            _why = "链停：交回人（%s）" % str((_p or {}).get("text", ""))[:80]
        else:
            _p = next((x for x in res if x.get("ok") is False), None)
            _why = ((_p or {}).get("why") or (_p or {}).get("note") or "有步骤失败")
        _rec = _recover_receipt({"ok": False, "why": _why}, "library",
                                json.dumps(steps, ensure_ascii=False)[:2000] if steps else "", _why)
        if _rec:
            out["recovery"] = _rec
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0 if out["ok"] else (4 if paused else (5 if post_fail else 1))


def _post_check(posts, res):
    """后置条件：只读检查，不动界面。all_ok 看各步结果，window 列可见窗口。"""
    out = []
    for p in posts:
        kind = p.get("kind")
        if kind == "all_ok":
            bad = [x for x in res if x.get("skipped") or x.get("ok") is not True]
            out.append({"kind": kind, "ok": not bad,
                        "why": "全步成功" if not bad else "有 %d 步没成" % len(bad)})
        elif kind == "window":
            title = str(p.get("title") or "")
            mode = p.get("mode") or "exists"
            try:
                import 目标 as TG
                wins = [str(w.get("title") or "") for w in TG.enum_windows()]
            except Exception as e:
                out.append({"kind": kind, "ok": None, "why": "列窗口失败：%s" % e})
                continue
            hit = any(title.lower() in w.lower() for w in wins)
            if mode == "fg":
                try:
                    import 目标 as TG
                    w, _ = TG.pick_window("")
                    hit = bool(w and title.lower() in str(w.get("title") or "").lower())
                except Exception:
                    hit = False
            ok = hit if mode in ("exists", "fg") else (not hit)
            out.append({"kind": kind, "ok": ok, "mode": mode, "title": title,
                        "why": ("找到窗口" if hit else "没有窗口")})
        elif kind == "find":
            # 只读：用 find 的同一套层去找一个控件/可见文本（例如计算器「显示为 7」）
            nm = str(p.get("name") or "")
            win = str(p.get("window") or "")
            cmd = [sys.executable, os.path.join(SP, "脊髓统.py"), "find", "--name", nm]
            if win:
                cmd += ["--window", win]
            try:
                r = subprocess.run(cmd, capture_output=True, text=True, timeout=60,
                                   encoding="utf-8", errors="replace")
                d = {}
                try:
                    d = json.loads((r.stdout or "").strip().splitlines()[-1])
                except Exception:
                    d = {}
                out.append({"kind": kind, "ok": r.returncode == 0 and bool(d.get("ok")),
                            "name": nm, "window": win,
                            "why": d.get("why") or ((r.stdout or "")[-120:] if r.returncode else "ok")})
            except Exception as e:
                out.append({"kind": kind, "ok": None, "why": "find 后置检查失败：%s" % e})
        elif kind == "expect":
            # 2026-11-28.19：后置断言——链自己证明「结果对不对」。
            # 写法：{"kind":"expect","window":"计算器","text":"7"} 或 {"kind":"expect","window":"计算器","title":"计算器"}
            txt = str(p.get("text") or "")
            win = str(p.get("window") or "")
            if txt:
                cmd = [sys.executable, os.path.join(SP, "脊髓统.py"), "verify", "--text", txt]
                if win:
                    cmd += ["--window", win]
                if p.get("exact"):
                    cmd += ["--exact"]
                if p.get("by"):
                    cmd += ["--by", str(p["by"])]
                try:
                    r = subprocess.run(cmd, capture_output=True, text=True, timeout=180,
                                       encoding="utf-8", errors="replace")
                    d = {}
                    try:
                        d = json.loads((r.stdout or "").strip().splitlines()[-1])
                    except Exception:
                        d = {}
                    out.append({"kind": kind, "ok": r.returncode == 0 and bool(d.get("ok")),
                                "text": txt, "window": win, "engine": d.get("engine"),
                                "why": d.get("why") or ((r.stdout or "")[-120:] if r.returncode else "看到期望串")})
                except Exception as e:
                    out.append({"kind": kind, "ok": None, "why": "expect 后置检查失败：%s" % e})
            elif win:
                try:
                    import 目标 as TG
                    w, why = TG.pick_window(win)
                    out.append({"kind": kind, "ok": bool(w), "window": win,
                                "why": "窗口在" if w else why})
                except Exception as e:
                    out.append({"kind": kind, "ok": None, "why": "窗口层不可用：%s" % e})
            else:
                out.append({"kind": kind, "ok": None, "why": "expect 需要 text 或 window"})
        else:
            out.append({"kind": kind, "ok": None, "why": "未知后置条件"})
    return out


def _why_parse(why):
    """把 真实事件 的 why 文本还原成 (op, args)。文本是 弧.py 写的自然语言，不是协议。"""
    w = str(why or "").strip()
    if w.startswith("launch "):
        return "launch", {"path": w[7:].strip()}
    if w.startswith("window "):
        m = re.match(r"window (.+?)\s+->", w)
        raw = m.group(1) if m else ""
        try:
            ts = json.loads(raw.replace("'", '"'))
        except Exception:
            ts = [x.strip().strip("'\"") for x in raw.strip("[]").split(",") if x.strip()]
        return "wait_window", {"titles": ts if isinstance(ts, list) else [raw]}
    if w.startswith("process "):
        m = re.match(r"process (\S+)\s+->\s*(.*)$", w)
        if m:
            return "wait_process", {"exe": m.group(1), "title": m.group(2).strip()}
        return "wait_process", {"exe": w[8:].strip()}
    if w.startswith("key "):
        k = re.split(r"[｜|]", w[4:], 1)[0].strip()
        return "key", {"key": k}
    if w.startswith("type "):
        m = re.match(r"type (\d+)", w)
        return "type", {"chars": int(m.group(1)) if m else None}
    if w.startswith("click "):
        m = re.match(r"click \((\d+),(\d+)\)", w)
        return "click", ({"x": int(m.group(1)), "y": int(m.group(2))} if m else {})
    if w.startswith("scroll"):
        m = re.search(r"scroll\s+(\w+)\s+(\d+)", w)
        return "scroll", ({"dir": m.group(1), "amount": int(m.group(2))} if m else {})
    if w.startswith("verify "):
        body = w[7:]
        m = re.match(r"(.*?)\s+(OK|FAIL)\b", body)
        return "verify", {"expect": (m.group(1) if m else body).strip()}
    if w.startswith("close_own "):
        return "close_own", {"title": w[10:].split("[")[0].strip()}
    if w.startswith("close "):
        return "close_window", {"title": w[6:].split("[")[0].strip()}
    if w.startswith("shot "):
        return "snapshot", {"file": os.path.basename(w[5:].strip())}
    if w in ("waited", "wait", "waiting"):
        return "wait", {}
    if w.startswith("msg "):
        return "msg", {"text": w[4:]}
    return "raw", {"text": w[:100]}


def _canon_step(st):
    st = dict(st or {})
    do = str(st.get("do") or "")
    if isinstance(st.get("args"), dict):
        args = dict(st["args"])
    else:
        args = {k: v for k, v in st.items()
                if k not in ("do", "window", "ok", "ms", "id", "demo", "title", "post")}
    return {"do": do, "args": args, "window": str(st.get("window") or ""),
            "ok": st.get("ok"), "ms": st.get("ms")}


def _norm_demos(ds, group):
    out = []
    for i, d in enumerate(ds or [], 1):
        if not isinstance(d, dict):
            continue
        if isinstance(d.get("steps"), list):
            out.append({"id": str(d.get("id") or d.get("demo") or "%s-%d" % (group, i)),
                        "steps": [_canon_step(s) for s in d["steps"] if isinstance(s, dict)],
                        "post": d.get("post")})
        elif d.get("do"):
            out.append({"id": "%s-%d" % (group, i), "steps": [_canon_step(d)]})
    return [d for d in out if d["steps"]]


def _event_groups(files=None):
    g = {}
    paths = files if files else glob.glob(os.path.join(RE, "**", "events.jsonl"), recursive=True)
    for p in paths:
        if not str(p).lower().endswith((".jsonl", ".json")):
            continue
        try:
            fh = open(p, encoding="utf-8", errors="replace")
        except Exception:
            continue
        with fh:
            for L in fh:
                L = L.strip()
                if not L:
                    continue
                try:
                    r = json.loads(L)
                except Exception:
                    continue
                if not isinstance(r, dict):
                    continue
                seq = r.get("seq") or ""
                if not seq or r.get("kind") not in ("arc_step", None):
                    continue
                g.setdefault(seq.split("#")[0], {}).setdefault(seq, []).append(r)
    out = {}
    for name, runs in g.items():
        demos = []
        for seq, rs in sorted(runs.items()):
            rs.sort(key=lambda x: x.get("step") or 0)
            steps = []
            for r in rs:
                why = str(r.get("why") or "")
                if not why:
                    continue
                op, args = _why_parse(why)
                steps.append(_canon_step({"do": op, "args": args, "window": r.get("window"),
                                          "ok": r.get("ok"), "ms": r.get("ms")}))
            if steps:
                demos.append({"id": seq, "steps": steps})
        if demos:
            out[name] = demos
    return out


def _struct_groups(files):
    out = {}
    for p in files or []:
        base = os.path.splitext(os.path.basename(str(p)))[0]
        try:
            raw = open(p, encoding="utf-8", errors="replace").read().strip()
        except Exception:
            continue
        if not raw:
            continue
        try:
            obj = json.loads(raw)
        except Exception:
            obj = []
            for L in raw.splitlines():
                try:
                    obj.append(json.loads(L))
                except Exception:
                    pass
        if isinstance(obj, dict) and isinstance(obj.get("demos"), list):
            g = obj.get("group") or base
            out.setdefault(g, []).extend(_norm_demos(obj["demos"], g))
        elif isinstance(obj, dict) and isinstance(obj.get("steps"), list):
            g = obj.get("group") or base
            out.setdefault(g, []).extend(_norm_demos([obj], g))
        elif isinstance(obj, list):
            for rec in obj:
                if not isinstance(rec, dict):
                    continue
                g = rec.get("group") or base
                if isinstance(rec.get("steps"), list) or rec.get("do"):
                    out.setdefault(g, []).extend(_norm_demos([rec], g))
    return out


def _load_demo_groups(files=None):
    groups = {}
    for g, ds in _event_groups(files).items():
        groups.setdefault(g, []).extend(ds)
    for g, ds in _struct_groups(files).items():
        groups.setdefault(g, []).extend(ds)
    return {g: ds for g, ds in groups.items() if ds}


def _pick_group(ref, groups):
    if ref and ref in groups:
        return ref, groups[ref]
    hits = [k for k in groups if ref and (ref in k or k in ref)]
    if len(hits) == 1:
        return hits[0], groups[hits[0]]
    return None, [{"group": k, "demos": len(groups[k])} for k in sorted(hits)[:12]]


def _vkey(v):
    try:
        return json.dumps(v, ensure_ascii=False, sort_keys=True)
    except Exception:
        return repr(v)


_FIELD_PARAM = {"titles": "window", "title": "title", "expect": "expect", "key": "key",
                "text": "text", "keyword": "keyword", "url": "url", "path": "path",
                "exe": "exe", "x": "x", "y": "y", "chars": "chars", "amount": "amount",
                "seconds": "seconds", "name": "name", "dir": "dir"}
_VOLATILE = {"file", "png", "shot", "raw", "ms", "effect", "handle", "seconds"}
_MISS = "<缺>"


def _diff_demos(demos):
    lens = [len(d.get("steps") or []) for d in demos]
    target = max(set(lens), key=lens.count) if lens else 0
    full = [d for d in demos if len(d.get("steps") or []) == target]
    excluded = [d.get("id") for d in demos if len(d.get("steps") or []) != target]
    demos = full or demos
    k = target if full else (min(lens) if lens else 0)
    out = {"demos": len(demos), "steps": k, "lens": lens, "excluded": excluded,
           "aligned": not excluded, "params": [], "constants": [],
           "unstable": [], "ok": [], "post": []}
    if k == 0:
        return out
    params, sig_by_field, name_by_sig = [], {}, {}
    for i in range(k):
        ops, wins = [], []
        for d in demos:
            st = (d.get("steps") or [])[i] if i < len(d.get("steps") or []) else {}
            ops.append(st.get("do"))
            wins.append(st.get("window") or "")
        if len(set(ops)) > 1:
            out["unstable"].append({"step": i + 1, "ops": ops,
                                    "why": "同一步动词不一致，演示不是同一条链"})
            continue
        keys = set()
        for d in demos:
            st = (d.get("steps") or [])[i]
            keys.update((st.get("args") or {}).keys())
        for field in sorted(keys):
            if field in _VOLATILE:
                continue
            vals = []
            for d in demos:
                st = (d.get("steps") or [])[i]
                vals.append((st.get("args") or {}).get(field, _MISS))
            sig = tuple(_vkey(v) for v in vals)
            distinct = set(sig)
            if len(distinct) == 1:
                if _MISS not in distinct and len(out["constants"]) < 12:
                    out["constants"].append({"step": i + 1, "field": field, "value": vals[0]})
                continue
            base = _FIELD_PARAM.get(field, field)
            if field in sig_by_field and sig_by_field[field][0] == sig:
                name = sig_by_field[field][1]
            elif sig in name_by_sig:
                name = name_by_sig[sig]
            else:
                name = base
                n = 2
                while name in name_by_sig.values() and name_by_sig.get(name) != sig:
                    name = "%s%d" % (base, n)
                    n += 1
            sig_by_field[field] = (sig, name)
            name_by_sig.setdefault(name, sig)
            uni = []
            for v in vals:
                if _vkey(v) not in [_vkey(x) for x in uni]:
                    uni.append(v)
            typ = "int" if all(isinstance(v, int) and not isinstance(v, bool) for v in uni) else "str"
            out["params"].append({"name": name, "field": "step%d.%s" % (i + 1, field),
                                  "step": i + 1, "values": uni[:8], "type": typ,
                                  "default": uni[0] if uni else None})
        if len(set(wins)) > 1:
            base = "window"
            sig = tuple(wins)
            if sig not in name_by_sig:
                name = base
                n = 2
                while name in name_by_sig:
                    name = "%s%d" % (base, n)
                    n += 1
                name_by_sig[name] = sig
                out["params"].append({"name": name, "field": "step%d.window" % (i + 1),
                                      "step": i + 1, "values": list(dict.fromkeys(wins))[:8],
                                      "type": "str", "default": wins[0]})
        known = [st.get("ok") for d in demos
                 for st in [(d.get("steps") or [])[i]] if st and st.get("ok") is not None]
        if known:
            out["ok"].append({"step": i + 1, "n": len(known),
                              "rate": round(sum(1 for x in known if x) / float(len(known)), 3)})
    out["post"] = _mine_post(demos)
    out["params"] = _dedupe_params(out["params"])
    return out


def _dedupe_params(ps):
    seen, out = set(), []
    for p in ps:
        k = (p.get("field"), p.get("name"))
        if k in seen:
            continue
        seen.add(k)
        out.append(p)
    return out


def _mine_post(demos):
    posts = []
    flags = [s.get("ok") for d in demos for s in (d.get("steps") or [])]
    if flags and all(x is True for x in flags):
        posts.append({"kind": "all_ok"})
    evid = []
    for d in demos:
        sts = [s for s in (d.get("steps") or [])
               if s.get("do") not in ("snapshot", "artifact", "raw", "wait", "msg")]
        if not sts:
            continue
        s = sts[-1]
        op, a = s.get("do"), s.get("args") or {}
        if op == "verify":
            e = str(a.get("expect") or "")
            m = re.match(r"bgone[:：]\s*(.+)$", e)
            if m:
                evid.append(("absent", m.group(1).strip()))
                continue
            m = re.match(r"(?:title|contains|exists)[:：]\s*(.+)$", e)
            if m:
                evid.append(("exists", m.group(1).strip()))
        elif op in ("close_window", "close_own"):
            t = str(a.get("title") or s.get("window") or "").strip()
            if t:
                evid.append(("absent", t))
        elif op == "wait_window":
            ts = a.get("titles") or []
            if ts:
                evid.append(("exists", str(ts[0]).strip()))
    if evid and len({_vkey(x) for x in evid}) == 1:
        mode, title = evid[0]
        if title and "{{" not in title:
            posts.append({"kind": "window", "title": title, "mode": mode})
    return posts


def _demo_list(a):
    groups = _load_demo_groups(a.file)
    rows = []
    for g, ds in groups.items():
        steps = [len(d.get("steps") or []) for d in ds]
        ok = sum(1 for d in ds if all(s.get("ok") is not False for s in (d.get("steps") or [])))
        rows.append({"group": g, "demos": len(ds),
                     "steps": max(set(steps), key=steps.count) if steps else 0,
                     "ok": ok})
    if a.group:
        rows = [r for r in rows if a.group in r["group"] or r["group"] in a.group]
    rows.sort(key=lambda r: (-r["demos"], r["group"]))
    if a.json:
        print(json.dumps({"ok": True, "n": len(rows), "groups": rows}, ensure_ascii=False, indent=1))
        return 0
    print("演示库 %s  共 %d 组  %s" % (RE, len(rows), _ts()))
    print("%-40s %6s %6s %8s" % ("组（同一条链的多次演示）", "演示", "步", "全成"))
    for r in rows[:max(1, int(a.limit or 30))]:
        print("%-40s %6d %6d %8s" % (r["group"][:40], r["demos"], r["steps"],
                                     "%d/%d" % (r["ok"], r["demos"])))
    if len(rows) > int(a.limit or 30):
        print("…另有 %d 组（--json 看全部）" % (len(rows) - int(a.limit or 30)))
    return 0


def _demo_diff(a):
    groups = _load_demo_groups(a.file)
    if not a.group:
        print(json.dumps({"ok": False, "why": "diff 要 --group（先 demo list）",
                          "groups": sorted(groups)[:10]}, ensure_ascii=False))
        return 2
    g, ds = _pick_group(a.group, groups)
    if not g:
        print(json.dumps({"ok": False, "why": "没有这组演示", "candidates": ds},
                         ensure_ascii=False))
        return 2
    if len(ds) < int(a.min_demos or 2):
        print(json.dumps({"ok": False, "why": "至少 %s 次演示才能差分" % (a.min_demos or 2),
                          "group": g, "demos": len(ds)}, ensure_ascii=False))
        return 2
    d = _diff_demos(ds)
    d.update({"ok": True, "group": g})
    if a.json:
        print(json.dumps(d, ensure_ascii=False, indent=1))
        return 0
    print("演示差分：%s ｜ %d 次演示 × %d 步 ｜ %s" % (
        g, d["demos"], d["steps"], "对齐" if d["aligned"] else "长度不齐 %s" % d["lens"]))
    print("可变输入（参数候选）：")
    for p in d["params"]:
        print("  {{%s}}  %-16s 观测 %s  %s" % (p["name"], p["field"],
                                             [str(x)[:24] for x in p["values"]], p["type"]))
    if not d["params"]:
        print("  （没有可变字段：输入恒定，只有时间/结果在变）")
    print("后置条件候选：")
    for p in d["post"]:
        print("  " + json.dumps(p, ensure_ascii=False))
    if d["unstable"]:
        print("不稳：%s" % json.dumps(d["unstable"], ensure_ascii=False))
    return 0


def _demo_learn(a):
    if not a.group or not a.id:
        print(json.dumps({"ok": False, "why": "learn 要 --group 和 --id"}, ensure_ascii=False))
        return 2
    groups = _load_demo_groups(a.file)
    g, ds = _pick_group(a.group, groups)
    if not g:
        print(json.dumps({"ok": False, "why": "没有这组演示", "candidates": ds},
                         ensure_ascii=False))
        return 2
    if len(ds) < int(a.min_demos or 2):
        print(json.dumps({"ok": False, "why": "至少 %s 次演示才能学" % (a.min_demos or 2),
                          "demos": len(ds)}, ensure_ascii=False))
        return 2
    d = _diff_demos(ds)
    arcs = _arc_names()
    notes = []
    params = {}
    steps = []
    if a.arc:
        if a.arc not in arcs and not any(a.arc in n for n in arcs):
            print(json.dumps({"ok": False, "why": "没有这条弧", "arc": a.arc,
                              "near": [n for n in arcs if a.arc[:4] in (n or "")]},
                             ensure_ascii=False))
            return 2
        steps = [{"do": "arc", "arc": a.arc}]
        if d["params"]:
            notes.append("演示里发现 %d 个可变输入，弧.py 不吃参数，已记在 demo.params 供改弧用"
                         % len(d["params"]))
    else:
        pmap = {(p["step"], p["field"].split(".", 1)[-1]): p for p in d["params"]}
        used = set()

        def pv(idx, field, val):
            p = pmap.get((idx, field))
            if not p or not isinstance(val, (str, int, float)):
                return val
            used.add(p["name"])
            return "{{%s}}" % p["name"]

        def win_for(idx):
            p = pmap.get((idx, "window"))
            if p:
                used.add(p["name"])
                return "{{%s}}" % p["name"]
            return (ds[0]["steps"][idx - 1].get("window") or "")

        cur = None
        for idx, st in enumerate(ds[0]["steps"], 1):
            op, args = st.get("do"), dict(st.get("args") or {})
            if op == "wait":
                if cur and cur["ops"]:
                    steps.append(cur)
                    cur = None
                sec = args.get("seconds", 0)
                if isinstance(sec, (int, float)) and sec >= 0:
                    steps.append({"do": "wait", "seconds": sec})
                continue
            if op in ("snapshot", "artifact", "raw", "verify"):
                continue
            if op == "click":
                o = {"do": "click"}
                for k in ("name", "x", "y", "button"):
                    if k in args:
                        o[k] = pv(idx, k, args[k])
            elif op == "type":
                if "text" not in args:
                    notes.append("第 %d 步只记了位数没有文本，跳过" % idx)
                    continue
                o = {"do": "type", "text": pv(idx, "text", args["text"])}
            elif op == "key":
                o = {"do": "key", "key": pv(idx, "key", args.get("key"))}
            elif op in ("scroll", "drag", "hover", "rclick", "dbl", "msg"):
                o = {"do": op}
                for k, v in args.items():
                    if k not in _VOLATILE and isinstance(v, (str, int, float)):
                        o[k] = pv(idx, k, v)
            else:
                notes.append("第 %d 步 %s 不能直接重放，跳过" % (idx, op))
                continue
            w = win_for(idx)
            if cur is None or cur.get("window") != w:
                if cur and cur["ops"]:
                    steps.append(cur)
                cur = {"do": "ops", "window": w, "ops": []}
            cur["ops"].append(o)
        if cur and cur["ops"]:
            steps.append(cur)
        if not steps:
            print(json.dumps({"ok": False, "why": "演示里没有可直接重放的动手段",
                              "params": d["params"]}, ensure_ascii=False))
            return 2
        for p in d["params"]:
            if p["name"] in used and p.get("default") is not None:
                params[p["name"]] = {"default": p["default"],
                                     "desc": "从 %d 次演示差分得到（%s）" % (d["demos"], p["field"])}
    post = [p for p in d["post"] if p.get("kind") in POST_KINDS]
    risk = "write" if any(
        isinstance(s, dict) and s.get("do") == "ops" and
        any(o.get("do") in ACT_VERBS for o in (s.get("ops") or []))
        for s in steps) else "read"
    if a.risk:
        risk = a.risk
    t = {"schema": 1, "id": a.id,
         "title": a.title or ("演示·" + g),
         "business": a.business or "演示",
         "risk": risk, "params": params, "steps": steps, "post": post,
         "demo": {"group": g, "demos": d["demos"], "aligned": d["aligned"],
                  "param_candidates": d["params"], "generated_at": _ts(),
                  "source": "demo-diff"}}
    errs, warns = _template_errors(t, arcs=arcs)
    out = {"ok": not errs, "id": a.id, "template": t, "errors": errs,
           "warnings": warns + notes, "path": None, "dry": bool(a.dry)}
    if errs:
        print(json.dumps(out, ensure_ascii=False, indent=1))
        return 2
    if a.dry:
        print(json.dumps(out, ensure_ascii=False, indent=1))
        return 0
    dst = os.path.join(OUTD, a.id + ".chain.json")
    if os.path.exists(dst) and not a.force:
        print(json.dumps({"ok": False, "why": "已有同名模板；要覆盖加 --force（会先备份）",
                          "path": dst}, ensure_ascii=False))
        return 2
    os.makedirs(OUTD, exist_ok=True)
    if os.path.exists(dst):
        bak = dst + ".bak-before-demo-20261127"
        n = 1
        while os.path.exists(bak):
            bak = dst + ".bak-before-demo-20261127.%d" % n
            n += 1
        os.replace(dst, bak)
        print("backup", bak)
    _write_json(dst, t)
    libd = lib_reindex(write=True)
    out.update({"path": dst, "n": libd["n"]})
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


def demo_main(a):
    if a.action == "list":
        return _demo_list(a)
    if a.action == "diff":
        return _demo_diff(a)
    if a.action == "learn":
        return _demo_learn(a)
    print(json.dumps({"ok": False, "why": "不认的 demo action", "action": a.action},
                     ensure_ascii=False))
    return 2


def lib_main(a):
    if a.action == "list":
        return _lib_list(a)
    if a.action == "show":
        return _lib_show(a)
    if a.action == "add":
        return _lib_add(a)
    if a.action == "check":
        return _lib_check(a)
    if a.action == "compile":
        return _lib_compile(a)
    if a.action == "run":
        return _lib_run(a)
    if a.action == "reindex":
        d = lib_reindex(write=True)
        print(json.dumps({"ok": True, "n": d["n"], "path": LIBF,
                          "businesses": d["businesses"]}, ensure_ascii=False))
        return 0
    print(json.dumps({"ok": False, "why": "不认的 action", "action": a.action}, ensure_ascii=False))
    return 2


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd")
    m = sub.add_parser("mine"); m.add_argument("--min-runs", type=int, default=2); m.add_argument("--out")
    c = sub.add_parser("compile"); c.add_argument("--arc", required=True); c.add_argument("--out")
    c.add_argument("--window", help="把弧的窗口上下文写进每个动作（弧.py 内部会继承，ops 不会）")
    c.add_argument("--dry", action="store_true")
    sub.add_parser("list")
    b = sub.add_parser("bake"); b.add_argument("--file", required=True)
    ru = sub.add_parser("run"); ru.add_argument("--file", required=True); ru.add_argument("--owner", default="macrorun")
    lb = sub.add_parser("library")
    lb.add_argument("action", choices=["list", "show", "add", "check", "compile", "run", "reindex"])
    lb.add_argument("ref", nargs="?", help="模板 id / 标题片段（show/run 可直接给）")
    lb.add_argument("--id"); lb.add_argument("--file"); lb.add_argument("--arc")
    lb.add_argument("--title"); lb.add_argument("--business"); lb.add_argument("--risk")
    lb.add_argument("--window"); lb.add_argument("--set", action="append", default=[])
    lb.add_argument("--dry", action="store_true"); lb.add_argument("--allow-write", action="store_true")
    lb.add_argument("--owner", default="macrochain"); lb.add_argument("--force", action="store_true")
    lb.add_argument("--max-steps", type=int, default=40, help="一条链最多几步（默认 40）")
    lb.add_argument("--budget-ms", type=int, default=180000, help="整条链时间预算（毫秒，默认 180000）")
    lb.add_argument("--json", action="store_true"); lb.add_argument("--keep-going", action="store_true")
    dm = sub.add_parser("demo")
    dm.add_argument("action", choices=["list", "diff", "learn"])
    dm.add_argument("--group"); dm.add_argument("--file", action="append", default=[])
    dm.add_argument("--id"); dm.add_argument("--arc"); dm.add_argument("--title")
    dm.add_argument("--business"); dm.add_argument("--risk"); dm.add_argument("--force", action="store_true")
    dm.add_argument("--dry", action="store_true"); dm.add_argument("--json", action="store_true")
    dm.add_argument("--min-demos", type=int, default=2); dm.add_argument("--limit", type=int, default=30)
    a = ap.parse_args()
    if a.cmd == "mine":
        return mine(a.min_runs, a.out)
    if a.cmd == "compile":
        return compile_arc(a.arc, a.out, a.dry, a.window)
    if a.cmd == "bake":
        return bake(a.file)
    if a.cmd == "run":
        return run(a.file, a.owner)
    if a.cmd == "library":
        return lib_main(a)
    if a.cmd == "demo":
        return demo_main(a)
    if a.cmd == "list":
        print(json.dumps(sorted(_arc_names()), ensure_ascii=False, indent=1))
        return 0
    ap.print_help()
    return 0


if __name__ == "__main__":
    # 2026-11-25.43 整段宏（run/library run/demo）持续亮；mine/compile 这类只读不算「动手」
    _H = None
    try:
        _c0 = sys.argv[1] if len(sys.argv) > 1 else ""
        if _c0 in ("run", "library", "demo"):
            import 提示 as _H
            _H.begin("脊髓·宏", _c0)
    except Exception:
        _H = None
    try:
        sys.exit(main())
    finally:
        try:
            if _H is not None:
                _H.end()
        except Exception:
            pass