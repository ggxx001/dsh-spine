# -*- coding: utf-8 -*-
"""解析器v0.py —— 脊髓「多源投票」目标解析器 v0.1（默认关闭，只在新入口生效）

开关：SPINE_RESOLVER=1 → 目标.py resolve 走这里；默认 0 → 完全走老链（L0/L1/L2/L3 不变）。
另有一条独立入口（不受开关影响，便于 dry 采样）：python 目标.py resolve0 --window .. --name ..

v0.1 相对 v0 的改动（依据 交接\\脊髓-融合设计-Kimi意见-20261126.md 的六条风险）：
  ① 票按「组」算：structure={uia,text,web,l0}，vision={template,yolo,icon,ocr}；
     vision 组内 template/yolo 同吃一张截图 → 合并算 1 票；CLIP(icon) 只在矩形不与前者重叠时独立计票。
  ② 硬闸门 = 一致性门（t20 口径）：所有可用源之间不得互相矛盾（同一目标被指到 IoU<0.5 的不同矩形即 conflict）；
     「票数≥2」不再是开关——票数只进 confidence_hint。structure 是否可用只决定「要不要点后校验/允许重感知」。
  ③ 名字只做否决：与查询名相似度低于阈值直接剔除候选，不加票。
  ④ 有界重感知：单源通过或两簇分歧时，重跑 1 次（重截屏由各探针内部完成）；两轮不一致 → persistent_disagreement。
  ⑤ stage2 默认 400ms（env SPINE_STAGE2_MS 可覆盖），stage1 仍 60ms。
  ⑥ 回执新增 source_groups / single_source / verify_after / reperceive_count / correlation_note / confidence_hint / conflict。

rc：0 可点；1 拒点；2 用法；3 STOP。
"""
import difflib
import subprocess
import json
import os
import sys
import threading
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
STOPF = os.path.join(HERE, "STOP")
SERVICE = "http://127.0.0.1:8811"

STAGE1_MS = int(os.environ.get("SPINE_STAGE1_MS") or 250)   # 兼容旧参数：仅在显式传 --stage1-ms 时压 uia/web
UIA_MS = int(os.environ.get("SPINE_UIA_MS") or 600)         # uia 探针独立预算（生产实测 496ms，不能再被共享池挤掉）
WEB_MS = int(os.environ.get("SPINE_WEB_MS") or 300)         # web 探针独立预算
TEXT_MS = int(os.environ.get("SPINE_TEXT_MS") or 900)       # 文本层独立硬超时（跑在子进程，超时可硬杀）
STAGE2_MS = int(os.environ.get("SPINE_STAGE2_MS") or 400)
TRUTHY = ("1", "on", "true", "yes")
# 文本层默认开：生产会话实测 484ms 就能拿到正确 rect，它才是这台机器上真正的 structure 源
#（Chromium AX 关时 uia n=0）。沙盒里 UIA 访问会卡 60s，靠 900ms 硬超时+子进程杀掉，不拖穿 stage1。
# 要关：SPINE_TEXT=0。
TEXT_ON = (os.environ.get("SPINE_TEXT", "1") or "").strip().lower() not in ("0", "off", "false", "no")
STAGE1_PLAN = [("uia", UIA_MS), ("web", WEB_MS)] + ([("text", TEXT_MS)] if TEXT_ON else [])
SOURCES1 = tuple(_n for _n, _b in STAGE1_PLAN)
SOURCES2 = ("template", "yolo", "icon", "ocr")
# t28：检测器实测 421–600ms，共用 400ms 时常常「刚到就超时」；yolo 单独给 800ms，其余仍按 STAGE2_MS。
YOLO_MS = int(os.environ.get("SPINE_YOLO_MS") or 800)
STAGE2_PLAN = [("template", STAGE2_MS), ("yolo", YOLO_MS),
               ("icon", STAGE2_MS), ("ocr", STAGE2_MS)]

# 源分组：票按组算，不按层算（同一张截图的视觉源强相关，并成一票）
GROUP = {"l0": "structure", "uia": "structure", "text": "structure", "web": "structure",
         "template": "vision", "yolo": "vision", "icon": "vision", "ocr": "vision"}
TRUSTED_STRUCTURE = ("uia", "text", "web")   # l0 是缓存先验，不算活证据
NAME_VETO = float(os.environ.get("SPINE_NAME_VETO") or 0.45)      # 名字相似度低于此值 → 剔除
SINGLE_MIN_SCORE = float(os.environ.get("SPINE_SINGLE_MIN_SCORE") or 0.75)  # 单组通过的最低分


# ==== 基础 ====
def _now():
    return time.perf_counter()


def _ms(t0):
    return int((_now() - t0) * 1000)


def _short(s, n=48):
    s = "" if s is None else str(s).replace("\r", " ").replace("\n", " ")
    return s if len(s) <= n else s[:n] + "…"


def _cand(rect, name, role, source, score, ms, meta=None):
    l, t, w, h = [int(v) for v in rect]
    return {"rect": [l, t, w, h], "center": [l + w // 2, t + h // 2],
            "name": _short(name), "role": role, "source": source,
            "score": round(float(score), 3), "ms": ms, "meta": meta or {}}


def _node_rect(n):
    r = n.get("r") or n.get("rect") or n.get("box")
    if not r or len(r) < 4:
        return None
    return [int(v) for v in r[:4]]


def group_of(src):
    return GROUP.get(src, "other")


def _names_of(g, limit=3):
    """簇里出现过的控件名（回执用：不一致时要说清是哪个名字）。"""
    ns = sorted({m.get("name") for m in (g.get("members") or []) if m.get("name")})
    return "、".join("'%s'" % _short(n, 24) for n in ns[:limit]) if ns else ""


def _norm_name(a):
    """名字规范化（只做空白/大小写/省略号）：用于判「精确同名」。"""
    s = " ".join((a or "").split()).strip().lower()
    return s.rstrip("….")


def _name_sim(a, b):
    """名字相似度（只用于否决，不用于加票）。"""
    a = (a or "").strip().lower()
    b = (b or "").strip().lower()
    if not a or not b:
        return 1.0                      # 一方无名 → 不否决
    if a == b:
        return 1.0
    if a in b or b in a:
        return 0.9
    return round(difflib.SequenceMatcher(None, a, b).ratio(), 3)


def veto_names(q, cands):
    """名字层只做否决：明显不符直接剔除（Kimi 风险 5：名字「相等」未校准 → 不当赞成票）。"""
    want = (q.get("name") or "").strip()
    if not want:
        return cands, []
    keep, vetoed = [], []
    for c in cands:
        sim = _name_sim(c.get("name"), want)
        if c.get("name") and sim < NAME_VETO:
            vetoed.append({"source": c["source"], "name": c["name"], "rect": c["rect"], "sim": sim})
        else:
            keep.append(c)
    return keep, vetoed


def iou(a, b):
    if not a or not b:
        return 0.0
    ax, ay, aw, ah = a[:4]
    bx, by, bw, bh = b[:4]
    x1, y1 = max(ax, bx), max(ay, by)
    x2, y2 = min(ax + aw, bx + bw), min(ay + ah, by + bh)
    if x2 <= x1 or y2 <= y1:
        return 0.0
    inter = (x2 - x1) * (y2 - y1)
    union = aw * ah + bw * bh - inter
    return round(inter / float(union or 1), 3)


def snapshot(T, win, rect, label=None):
    """点前基线：前台窗口 + 矩形像素哈希 + 控件名（由候选带入）。供 verify_after_click 回读。"""
    base = {"fg": None, "hash": None, "name": _short(label) if label else None, "why": None}
    try:
        import ctypes
        base["fg"] = int(ctypes.windll.user32.GetForegroundWindow())
    except Exception as e:
        base["why"] = "fg 取不到：%s" % type(e).__name__
    try:
        from PIL import ImageGrab
        l, t, w, h = rect
        img = ImageGrab.grab(bbox=(l, t, l + max(1, w), t + max(1, h)))
        base["hash"] = "%08x" % (hash(img.tobytes()) & 0xFFFFFFFF)
    except Exception as e:
        base["why"] = (base["why"] or "") + " 像素取不到：%s" % type(e).__name__
    return base


def verify_after_click(T, win, rect, base):
    """点后回读：焦点 / 矩形哈希 / 控件名，三者之一变化即算生效。v0 自己不做点击。"""
    now = snapshot(T, win, rect, base.get("name"))
    changed = []
    if base.get("fg") and now.get("fg") and now["fg"] != base["fg"]:
        changed.append("fg")
    if base.get("hash") and now.get("hash") and now["hash"] != base["hash"]:
        changed.append("hash")
    if base.get("name"):
        # 控件名回读：同名节点消失或明显移位 → 视为变了
        nodes = []
        try:
            nodes, _, _ = T.uia_find(win, base["name"], limit=1, budget_ms=120)
        except Exception:
            nodes = []
        if not nodes or iou(_node_rect(nodes[0]), rect) < 0.5:
            changed.append("name")
    return {"ok": bool(changed), "changed": changed, "before": base, "after": now}


def _name_ok(a, b):
    """名字一致性：任一为空算兼容；否则互含（大小写/空白归一）算一致。"""
    a = " ".join((a or "").split()).lower()
    b = " ".join((b or "").split()).lower()
    if not a or not b:
        return True
    return a == b or a in b or b in a


def _role_ok(a, b):
    """角色一致性。检测器给的 icon-shape/空角色是「无角色语义」的通配票——
    它只说明"这里有块像图标"，不该因为角色名不同就被踢出簇。"""
    a = str(a or "").lower()
    b = str(b or "").lower()
    if not a or not b or a == b:
        return True
    wild = ("icon-shape", "glyph")
    if a in wild or b in wild:
        return True
    return False


# ==== 探针（每个都返回 candidates 列表；异常不外抛，进 probes 段）====
def probe_l0(T, win, q, budget):
    t0 = _now()
    if not getattr(T, "_l0_enabled", lambda: False)():
        return [], {"ran": False, "why": "L0 关闭"}
    why, degraded = [], []
    hit = T.l0_lookup(win, q.get("name") or "", q.get("cls") or "", q.get("type"),
                      q.get("nth"), bool(q.get("fuzzy")), why, degraded)
    if not hit:
        return [], {"ran": True, "ms": _ms(t0), "why": "；".join(why) or "未命中", "degraded": degraded}
    e = hit["entry"]
    rect = e.get("rect") or (e.get("box") if isinstance(e.get("box"), list) else None)
    if not rect:
        return [], {"ran": True, "ms": _ms(t0), "why": "L0 条目没有 rect"}
    c = _cand(rect, e.get("name") or q.get("name"), e.get("type") or q.get("type"), "l0", 0.9, _ms(t0),
              {"validator": hit.get("validator"), "vms": hit.get("vms"), "age_ms": int((time.time() - float(e.get("ts") or 0)) * 1000)})
    return [c], {"ran": True, "ms": _ms(t0), "why": hit.get("why")}


DESKTOP_CLASSES = ("Progman", "WorkerW", "SHELLDLL_DefView", "SysListView32")


def _uia_cands(nodes, name, t0, engine, mode, extra=None):
    """UIA 节点 → 候选（两引擎共用；名字全等给 1.0，否则 0.7）。"""
    out = []
    want = " ".join((name or "").split()).lower()
    for n in nodes or []:
        r = _node_rect(n)
        if not r:
            continue
        nm = n.get("n") or ""
        exact = bool(want) and " ".join(nm.split()).lower() == want
        meta = {"engine": engine, "mode": mode, "exact": exact}
        meta.update(extra or {})
        out.append(_cand(r, nm, n.get("t"), "uia", 1.0 if exact else 0.7, _ms(t0), meta))
    return out


def probe_uia(T, win, q, budget):
    """structure 探针：默认 uia_helper.exe（FindFirst，快）；它 0 命中时回退 python UIA 客户端。

    t31：桌面图标（Progman/DefView/SysListView32）的 ListItem 挂在**桌面根**上，helper 的
    FromHandle 子树只看到 native 壳（Program Manager 窗口自身），永远 0 命中；回退用
    T.py_uia_find(..., from_desktop=True) 从桌面根 BFS。Low IL 会话里两条引擎都看不到桌面
    子节点（t29 实测 root children=0），回退只对 Medium IL 有效——回执如实带 fallback 段，
    不把「回退跑了」写成「回退成功了」。
    """
    t0 = _now()
    name = q.get("name") or ""
    if not name and not q.get("cls"):
        return [], {"ran": False, "why": "没名字也没 class，UIA 不查"}
    # 桌面根 BFS 要扫 150+ 个 ListItem（生产实测 600ms 不够），单独放预算。
    _wcls = str((win or {}).get("cls") or "")
    _wttl = str((win or {}).get("title") or "").strip()
    is_desktop = (_wcls in DESKTOP_CLASSES) or (_wttl in ("Program Manager", "桌面")) or (
        bool((win or {}).get("hwnd")) and _wcls == "" and _wttl == "")
    if is_desktop:
        budget = max(int(budget or 0), 1500)
    nodes, diag, err = T.uia_find(win, name, type_=q.get("type"), cls=q.get("cls"),
                                  fuzzy=bool(q.get("fuzzy")), limit=8, budget_ms=max(30, budget),
                                  nth=q.get("nth"))
    out = _uia_cands(nodes, name, t0, diag.get("engine"), diag.get("mode"),
                     {"nodes_scanned": diag.get("nodes_scanned")})
    meta = {"ran": True, "ms": _ms(t0), "n": len(out), "why": err,
            "timed_out": diag.get("timed_out"), "budget_ms": diag.get("budget_ms")}
    if out:
        return out, meta
    pf = getattr(T, "py_uia_find", None)
    if not callable(pf):
        return out, meta
    fb = max(400 if is_desktop else 120,
             min(1500 if is_desktop else 800, int(budget) - _ms(t0))) if budget else (900 if is_desktop else 800)
    t1 = _now()
    try:
        try:
            # from_desktop=False 才行：桌面根 BFS 在这台机器上每个子节点约 7s（实测 8 个节点 60s、
            # 直接超时），而 FromHandle(Progman) 子树走 explorer 的 clientside provider，341ms 就能拿到
            # 「此电脑」[1,8,114,85]（老链 L1b 实测）。2026-11-26 Lead 改。
            nodes2, diag2, err2 = pf(win, name, type_=q.get("type"), cls=q.get("cls"),
                                     budget_ms=fb, from_desktop=False)
        except TypeError:      # 旧签名（没有 from_desktop）
            nodes2, diag2, err2 = pf(win, name, type_=q.get("type"), cls=q.get("cls"),
                                     budget_ms=fb)
    except Exception as e:
        meta["fallback"] = {"ran": True, "engine": "uia-py", "ms": _ms(t1),
                            "why": "%s: %s" % (type(e).__name__, e), "from_desktop": is_desktop}
        return out, meta
    d2 = diag2 or {}
    _src = d2.get("engine") or "uia-py"       # 25.26：桌面走 LVM 时这里会是 desktop-lvm
    out2 = _uia_cands(nodes2, name, t1, _src, "fallback",
                      {"root": d2.get("root"), "nodes_scanned": d2.get("nodes_scanned"),
                       "from_desktop": is_desktop})
    meta["fallback"] = {"ran": True, "engine": _src, "n": len(out2), "ms": _ms(t1),
                        "why": err2, "root": d2.get("root"),
                        "nodes_scanned": d2.get("nodes_scanned"),
                        "truncated": d2.get("truncated"), "from_desktop": is_desktop}
    return (out2 or out), meta


TEXT_CHILD = os.path.join(HERE, "文本探针子进程.py")


def probe_text(T, win, q, budget):
    """文本层（structure 组）：跑在独立子进程里，硬超时到了直接杀。
    为什么不用线程：AX 关闭的 Chromium 上单次 UIA 属性访问实测 60,184ms，Python 线程杀不掉，
    会一直占着 UIA；子进程可以 kill，且跨进程 COM 是 UIA 的正常用法（不触发并发 access violation）。"""
    t0 = _now()
    name = q.get("name") or ""
    if not name:
        return [], {"ran": False, "why": "没名字，文本层不查"}
    if not os.path.exists(TEXT_CHILD):
        return [], {"ran": False, "why": "文本探针子进程缺失：%s" % TEXT_CHILD}
    hwnd = win.get("hwnd")
    if not hwnd:
        return [], {"ran": False, "why": "窗口没有 hwnd，文本层不查"}
    ms = int(budget or TEXT_MS)
    cmd = [sys.executable, TEXT_CHILD, "--hwnd", str(hwnd), "--name", name, "--ms", str(ms)]
    try:
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, encoding="utf-8", errors="replace", cwd=HERE)
    except Exception as e:
        return [], {"ran": True, "ms": _ms(t0), "why": "起子进程失败：%s: %s" % (type(e).__name__, e)}
    timed_out = False
    try:
        out, err = p.communicate(timeout=max(0.05, ms / 1000.0))
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            p.kill()
        except Exception:
            pass
        try:
            out, err = p.communicate(timeout=2.0)
        except Exception:
            out, err = "", ""
    data = None
    for line in (out or "").splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                data = json.loads(line)
            except Exception:
                continue
    meta = {"ran": True, "ms": _ms(t0), "budget_ms": ms, "timed_out": timed_out,
            "child_pid": p.pid}
    if timed_out or not data:
        meta["why"] = ("超出 %dms 硬超时，已杀子进程（沙盒/ AX 卡住时正常）" % ms) if timed_out \
            else ("子进程没吐 JSON（exit=%s）：%s" % (p.returncode, _short((err or "").strip(), 160)))
        meta["n"] = 0
        meta.setdefault("n_exact", 0)
        meta.setdefault("names", [])
        return [], meta
    ctrls = data.get("controls") or []
    rows = []
    for c in ctrls:
        r = c.get("rect")
        if not r or len(r) != 4 or not r[2] or not r[3]:
            continue
        rows.append({"rect": [int(v) for v in r], "name": c.get("name") or "", "type": c.get("type")})
    out_c, tmeta = text_filter(rows, name, data.get("ms") or _ms(t0))
    meta.update(tmeta)
    meta.update({"child_ms": data.get("ms"), "nodes_seen": data.get("nodes_seen"),
                 "truncated": data.get("truncated"), "why": data.get("why")})
    return out_c, meta


def text_filter(rows, qname, ms):
    """t26 精确名优先：文本层「包含」匹配常命中同前缀的兄弟控件（插件 / 插件设置 / 插件市场）。
    只要有一个规范化后与查询名完全相等的控件，就只用精确的（分 1.0）；一个都没有才退回包含匹配，
    并统一降分（0.6）——包含匹配只能当弱证据。返回 (cands, meta)。"""
    norm_q = _norm_name(qname)
    for r in rows:
        r["name"] = " ".join((r.get("name") or "").split())
        r["exact"] = bool(norm_q) and _norm_name(r["name"]) == norm_q
    n_exact = sum(1 for r in rows if r["exact"])
    use = [r for r in rows if r["exact"]] if n_exact else rows
    dropped = sorted({r["name"] for r in rows if r["name"] and not r["exact"]}) if n_exact else []
    out = []
    for r in use:
        strength = ("strong" if (r["exact"] and n_exact == 1)
                    else ("exact_multi" if r["exact"] else "partial"))
        out.append(_cand(r["rect"], r["name"] or qname, r.get("type") or "text", "text",
                         1.0 if r["exact"] else 0.6, ms,
                         {"kind": "control", "child": True, "exact": r["exact"],
                          "strength": strength}))
    return out, {"n": len(out), "n_exact": n_exact, "n_raw": len(rows),
                 "strength": ("strong" if n_exact == 1 else ("exact_multi" if n_exact else "partial")),
                 "names": sorted({r["name"] for r in rows if r["name"]})[:6],
                 "dropped_names": dropped[:6]}


def probe_web(T, win, q, budget):
    t0 = _now()
    name = q.get("name") or ""
    if not name or not getattr(T, "web_enabled", lambda: False)():
        return [], {"ran": False, "why": "非网页窗口或网页层关闭"}
    try:
        page, perr = T.web_page_for_window(win)
    except Exception as e:
        return [], {"ran": True, "ms": _ms(t0), "why": "CDP 探测异常：%s: %s" % (type(e).__name__, e)}
    if not page:
        return [], {"ran": True, "ms": _ms(t0), "why": perr}
    pick, werr = T._web_pick(win, name, q.get("nth") or 0, bool(q.get("fuzzy")))
    if not pick:
        return [], {"ran": True, "ms": _ms(t0), "why": (werr or {}).get("why")}
    el = pick.get("element") or {}
    c = _cand(pick["rect"], el.get("text") or name, el.get("role") or el.get("tag"), "web", 0.95,
              _ms(t0), {"port": page.get("port"), "tag": el.get("tag"), "how": el.get("how")})
    return [c], {"ran": True, "ms": _ms(t0), "port": page.get("port")}


def probe_template(T, win, q, budget):
    """元素库同名条目 → 模板视觉定位（慢路，只在第二段跑）。"""
    t0 = _now()
    name = q.get("name") or ""
    if not name:
        return [], {"ran": False, "why": "没名字，模板线索不查"}
    try:
        hint = T.lib_hint(name)
    except Exception as e:
        return [], {"ran": True, "ms": _ms(t0), "why": "元素库查询异常：%s: %s" % (type(e).__name__, e)}
    if not hint or not hint.get("template"):
        return [], {"ran": True, "ms": _ms(t0), "why": "元素库里没有同名模板"}
    tpl = hint["template"]
    if not os.path.isabs(tpl):
        tpl = os.path.join(HERE, tpl)
    if _ms(t0) >= budget:
        return [], {"ran": True, "ms": _ms(t0), "why": "预算用尽，模板未跑"}
    try:
        r, err, ms = T.vision_find_template(tpl)
    except Exception as e:
        return [], {"ran": True, "ms": _ms(t0), "why": "模板异常：%s: %s" % (type(e).__name__, e)}
    if not r:
        return [], {"ran": True, "ms": _ms(t0), "why": err}
    box = r.get("box") or r.get("rect")
    if not box:
        return [], {"ran": True, "ms": _ms(t0), "why": "模板命中但没有 box"}
    c = _cand(box, hint.get("ui_text") or name, hint.get("class"), "template", float(r.get("score") or 0.8),
              _ms(t0), {"tpl": os.path.basename(tpl), "match_ms": r.get("ms")})
    return [c], {"ran": True, "ms": _ms(t0), "tpl": os.path.basename(tpl)}


def probe_yolo(T, win, q, budget):
    """检测器候选框（反射服务 /icons，全屏坐标）→ 裁到目标窗口内。"""
    t0 = _now()
    body = json.dumps({"conf": 0.25, "want": 40}).encode()
    try:
        req = urllib.request.Request(SERVICE + "/icons", data=body,
                                     headers={"Content-Type": "application/json"})
        data = json.loads(urllib.request.urlopen(req, timeout=max(0.05, budget / 1000.0)).read().decode("utf-8"))
    except Exception as e:
        return [], {"ran": True, "ms": _ms(t0), "why": "检测服务不可用：%s: %s" % (type(e).__name__, e)}
    if not data.get("ok"):
        return [], {"ran": True, "ms": _ms(t0), "why": data.get("error")}
    wr = win.get("rect") or [0, 0, 10 ** 6, 10 ** 6]
    out = []
    for b in data.get("icons") or []:
        x, y, w, h = [int(v) for v in b["box"]]
        if not (wr[0] - 4 <= x <= wr[0] + wr[2] and wr[1] - 4 <= y <= wr[1] + wr[3]):
            continue
        out.append(_cand([x, y, w, h], "", "icon-shape", "yolo", float(b.get("score") or 0.3), _ms(t0),
                         {"det": "ui3"}))
    out.sort(key=lambda c: -c["score"])
    return out[:12], {"ran": True, "ms": _ms(t0), "n": len(out)}


def probe_icon(T, win, q, budget):
    """图标检索：只对「无名」查询有意义，且 v0 还没有图标嵌入索引（第一轮评测已证明不可用）。"""
    t0 = _now()
    if q.get("name"):
        return [], {"ran": False, "why": "有名字，图标检索不需要"}
    return [], {"ran": False, "why": "v0 未接图标索引（评测见 交接\\脊髓-图标嵌入评测-20261126.md）"}


def probe_ocr(T, win, q, budget):
    t0 = _now()
    return [], {"ran": False, "why": "v0 不带 OCR 依赖（任务禁止新增第三方依赖）"}


PROBES = {"l0": probe_l0, "uia": probe_uia, "text": probe_text, "web": probe_web,
          "template": probe_template, "yolo": probe_yolo, "icon": probe_icon, "ocr": probe_ocr}


# ==== 聚类 / 判决 ====
def cluster(cands):
    """贪心聚类：矩形 IoU≥0.5 且名字或角色一致 → 同簇。返回按「来源数、分数和」降序的簇。"""
    cl = []
    for c in sorted(cands, key=lambda x: -x["score"]):
        placed = False
        for g in cl:
            rep = g["rep"]
            if iou(c["rect"], rep["rect"]) >= 0.5 and _name_ok(c["name"], rep["name"]) \
                    and _role_ok(c["role"], rep["role"]):
                g["members"].append(c)
                placed = True
                break
        if not placed:
            cl.append({"rep": c, "members": [c]})
    for g in cl:
        srcs = {}
        for m in g["members"]:
            srcs[m["source"]] = srcs.get(m["source"], 0) + 1
        g["votes"] = srcs
        g["n_sources"] = len(srcs)
        g["groups"] = sorted({group_of(s) for s in srcs})
        # vision 组内：模板/检测器同吃一张截图 → 合 1 票；CLIP 只在两者都没出票时独立计票
        v_det = 1 if ({"template", "yolo"} & set(srcs)) else 0
        v_icon = 1 if ("icon" in srcs and not v_det) else 0
        g["vision_votes"] = v_det or v_icon
        g["n_groups"] = (1 if "structure" in g["groups"] else 0) + (1 if g["vision_votes"] else 0)
        if v_det and "icon" in srcs:
            g["corr"] = "CLIP 与模板/检测器落在同一矩形，按视觉同源合并、不独立计票（Kimi 风险1）"
        elif v_det and ({"template", "yolo"} & set(srcs)):
            g["corr"] = "模板/检测器同吃一张截图，合 1 票（Kimi 风险1）"
        elif v_icon:
            g["corr"] = "仅 CLIP 出票，算独立 1 票（其余视觉源未命中或矩形不重叠）"
        else:
            g["corr"] = None
        g["sum_score"] = round(sum(m["score"] for m in g["members"]), 3)
        g["rect"] = g["rep"]["rect"]
        g["center"] = g["rep"]["center"]
    cl.sort(key=lambda g: (-g["n_groups"], -g["n_sources"], -g["sum_score"]))
    return cl


def _brief(c):
    return {"source": c["source"], "name": c["name"], "role": c["role"],
            "rect": c["rect"], "score": c["score"], "ms": c["ms"]}


def _cluster_brief(g, full=False):
    rep = g["rep"]
    out = {"rect": rep["rect"], "center": rep["center"], "name": rep["name"], "role": rep["role"],
           "n_sources": g["n_sources"], "votes": g["votes"], "sum_score": g["sum_score"],
           "groups": g["groups"], "n_groups": g["n_groups"], "vision_votes": g["vision_votes"],
           "correlation_note": g.get("corr")}
    if full:
        out["members"] = [_brief(m) for m in g["members"]]
    return out


def _structure_sources(g):
    return sorted({m["source"] for m in g["members"] if group_of(m["source"]) == "structure"})


def _best_per_group(cl):
    """每个来源组各自最可信的一簇：优先图标形状，其次来源数、分数和。"""
    per = {}
    for g in cl:
        for grp in g["groups"]:
            cur = per.get(grp)
            if cur is None or (_icon_shaped(g["rect"]), g["n_sources"], g["sum_score"]) > \
                    (_icon_shaped(cur["rect"]), cur["n_sources"], cur["sum_score"]):
                per[grp] = g
    return per


def _conflict(per):
    """一致性闸：不同组给出的矩形 IoU<0.5 即视为「同一目标被指到两个地方」→ 冲突。"""
    items = list(per.items())
    for i in range(len(items)):
        for j in range(i + 1, len(items)):
            (ga, ca), (gb, cb) = items[i], items[j]
            if iou(ca["rect"], cb["rect"]) < 0.5:
                return {"group_a": ga, "rect_a": ca["rect"], "group_b": gb, "rect_b": cb["rect"],
                        "iou": round(iou(ca["rect"], cb["rect"]), 3)}
    return None


def _icon_shaped(rect):
    """形状先验：12–200px 且 0.3≤宽高比≤3.3。用于在单组通过时避开整块面板矩形。"""
    try:
        _l, _t, w, h = rect
    except Exception:
        return False
    ar = w / float(max(1, h))
    return 12 <= w <= 200 and 12 <= h <= 200 and 0.3 <= ar <= 3.3


def confidence_hint(g, n_groups):
    """置信度提示（不参与允许/拒绝）：成员均分 + 交叉组加成 + 独立来源加成，夹到 [0,0.99]。"""
    if not g or not g["members"]:
        return 0.0
    mean = sum(m["score"] for m in g["members"]) / float(len(g["members"]))
    hint = mean + (0.10 if n_groups >= 2 else 0.0) + min(0.15, 0.05 * max(0, g["n_sources"] - 1))
    return round(min(0.99, max(0.0, hint)), 3)


def _strong_anchor(cl, st1, q):
    """t26-①：文本层给出「名字与查询完全相等 + 全层只有一个精确候选」的强锚 → 确定性回执，
    不需要重感知（重感知只会把它推翻成 persistent_disagreement，见 t001「应用」）。"""
    tm = (st1 or {}).get("text") or {}
    qn = _norm_name(q.get("name"))
    if not qn:
        return None
    ne = int(tm.get("n_exact") or 0)
    strong_flag = (tm.get("strength") == "strong")
    # t28：同名多处不做强锚。DSH 里「对话/分工/上下文/编队」在页签与侧栏重名，强锚会「确定地」点第一个，
    # 生产复测错点因此从 15 升到 17/25。簇级统计（跨 group）>1 处即视为同名多处，交 decide 走 name_ambiguous。
    same = [g for g in (cl or []) if _norm_name(g["rep"]["name"]) == qn]
    if len(same) > 1:
        return None
    for g in cl or []:
        if "text" not in (g.get("votes") or {}):
            continue
        if _norm_name(g["rep"]["name"]) != qn:
            continue
        if ne == 1 or strong_flag:
            return g
    return None


def _exact_structure_cluster(cl, st1, q):
    """t33：structure 组的「精确唯一命中」——名字与查询规范化后全等，且全树只有这一处。

    与 _strong_anchor 同一口径（同名多处一律不算），区别是证据面更宽：
      · 文本层 n_exact==1 或 strength=="strong"；
      · UIA 层有 exact=True 的成员（t31 的 python 回退命中也算，exact 是名字全等算出来的）。
    返回那一簇；不满足返回 None（调用方继续按一致性门拒点）。
    """
    qn = _norm_name(q.get("name"))
    if not qn or not cl:
        return None
    same = [g for g in cl if _norm_name(g["rep"]["name"]) == qn]
    if len(same) != 1:
        return None
    g = same[0]
    if not _structure_sources(g):
        return None
    tm = (st1 or {}).get("text") or {}
    text_strong = int(tm.get("n_exact") or 0) == 1 or tm.get("strength") == "strong"
    uia_exact = any(bool((m.get("meta") or {}).get("exact"))
                    for m in g["members"] if m["source"] == "uia")
    return g if (text_strong or uia_exact) else None


def decide(q, cl, probes, stage_ms, t0):
    """v0.1（t20 口径）一致性门：
    硬闸门 = 「所有可用源之间不得互相矛盾」（同一目标被指到 IoU<0.5 的不同矩形即冲突）；
    单组可用 → 允许通过，但标 single_source=true + verify_after=true；票数只进 confidence_hint，不做开关。
    structure 缺席不降低门槛，只决定「是否必须点后校验 + 是否允许重感知恢复」。
    t33 的「强锚优先于视觉分歧」不在这里做：resolve_v0 先按本门判 conflict，再用 _exact_structure_cluster 覆写。
    """
    if not cl:
        return {"gate": "refuse", "reason": "not_found", "single_source": False, "verify_after": False}
    per = _best_per_group(cl)
    conf = _conflict(per)
    if conf:
        na = (per.get(conf["group_a"]) or {}).get("rep", {}).get("name") or ""
        nb = (per.get(conf["group_b"]) or {}).get("rep", {}).get("name") or ""
        return {"gate": "refuse", "reason": "conflict", "single_source": False, "verify_after": False,
                "detail": "两组指向不同矩形（%s '%s' %s vs %s '%s' %s，IoU=%.3f），一致性门不过"
                          % (conf["group_a"], _short(na, 20), conf["rect_a"],
                             conf["group_b"], _short(nb, 20), conf["rect_b"], conf["iou"]),
                "conflict": conf}
    # 一致的可用组里挑最有把握的簇：优先图标形状（否则检测器常把整块面板报成最高分）
    pick = max(per.values(), key=lambda g: (_icon_shaped(g["rect"]), g["n_groups"],
                                            g["n_sources"], g["sum_score"]))
    # t26 同名歧义：同一个组里有两处「规范化后完全同名」的控件（IoU<0.5）→ 分不清该点哪个，拒点并报名字
    pn = _norm_name(pick["rep"]["name"])
    if pn:
        for g in cl:
            if g is pick or _norm_name(g["rep"]["name"]) != pn:
                continue
            if iou(g["rect"], pick["rect"]) >= 0.5:
                continue
            return {"gate": "refuse", "reason": "name_ambiguous", "single_source": False,
                    "verify_after": False,
                    "detail": "同名控件落在两处：'%s' @ %s（%s，%.2f）与 @ %s（%s，%.2f），"
                              "无法判断点哪个；换更具体的名字或加 --cls 收窄"
                              % (_short(pick["rep"]["name"], 24), pick["rect"],
                                 "+".join(sorted(pick["votes"])), pick["sum_score"],
                                 g["rect"], "+".join(sorted(g["votes"])), g["sum_score"]),
                    "candidates": [_brief(pick["rep"]), _brief(g["rep"])]}
    n_groups = len(per)
    hint = confidence_hint(pick, n_groups)
    trusted = [s for s in _structure_sources(pick) if s in TRUSTED_STRUCTURE]
    nm_hit = _names_of(pick)
    if n_groups >= 2:
        return {"gate": "click", "reason": None, "single_source": False, "verify_after": False,
                "confidence_hint": hint, "pick_rect": pick["rect"],
                "why": "structure(%s) 与 vision 交叉一致（IoU≥0.5），confidence_hint=%.3f%s"
                       % ("+".join(trusted) if trusted else "无", hint,
                          ("；命中名 " + nm_hit) if nm_hit else "")}
    # 只剩一组
    if pick["groups"] == ["structure"] and not trusted:
        # L0 缓存若经 ControlFromPoint 点验过身份，按「单源通过」处理（t20-②），不再一律拒
        val = (pick["rep"].get("meta") or {}).get("validator") or ""
        if "ControlFromPoint" in val:
            return {"gate": "click", "reason": None, "single_source": True, "verify_after": True,
                    "confidence_hint": hint, "pick_rect": pick["rect"],
                    "why": "L0 命中且落点身份一致（%s），按单源放行、点后必须回读" % val}
        return {"gate": "refuse", "reason": "cache_only", "single_source": True, "verify_after": False,
                "confidence_hint": hint,
                "detail": "唯一可用组是 l0 缓存先验（validator=%s），且没通过 ControlFromPoint 身份校验" % (val or "无")}
    if pick["groups"] == ["vision"]:
        # t28：vision-only（template/yolo/icon 没有 structure 交叉）一律拒点，只报候选。
        # 依据：本机 9/10 纯图标错点都来自这条单源直点；视觉框对得上「位置」不等于对得上「语义」。
        vh = confidence_hint(pick, len(per))
        return {"gate": "refuse", "reason": "vision_only", "single_source": True, "verify_after": False,
                "confidence_hint": vh,
                "detail": "只有 vision 组可用（%s），无 structure 交叉；纯视觉单源不点，只报候选（%d 处，"
                          "最高分 %.2f @ %s）"
                          % ("+".join(sorted(pick["votes"])), len(cl), pick["sum_score"], pick["rect"]),
                "candidates": [_brief(g["rep"]) for g in
                               sorted(cl, key=lambda x: -x["sum_score"])[:5]]}
    return {"gate": "click", "reason": None, "single_source": True, "verify_after": True,
            "confidence_hint": hint, "pick_rect": pick["rect"],
            "why": "只有 %s 组可用（%s），一致性门无冲突；单源放行但点后必须回读，confidence_hint=%.3f%s"
                   % ("+".join(pick["groups"]), "+".join(sorted(pick["votes"])), hint,
                      ("；命中名 " + nm_hit) if nm_hit else "")}


_LIVE = []   # 超时被放弃的探针线程：退出前必须等它们收尾，否则 UIA/COM 线程在解释器关停时崩进程


def _drain(timeout=3.0):
    """等被放弃的探针线程自己收尾（它们通常几百 ms 就完）。返回仍活着的线程数。"""
    end = time.time() + timeout
    for th in list(_LIVE):
        th.join(max(0.0, end - time.time()))
    _LIVE[:] = [th for th in _LIVE if th.is_alive()]
    return len(_LIVE)


# ==== 主流程 ====
def _run_batch(T, names, win, q, budget_ms):
    """并行跑一组探针，硬顶 budget_ms。用 daemon 线程：超时后线程自己烂尾也不阻塞进程退出。"""
    got, ths = {}, []
    def work(nm, fn):
        try:
            got[nm] = fn(T, win, q, budget_ms)
        except Exception as e:
            got[nm] = ([], {"ran": True, "why": "探针异常：%s: %s" % (type(e).__name__, e)})
    for nm in names:
        fn = PROBES.get(nm)
        if not fn:
            continue
        t = threading.Thread(target=work, args=(nm, fn), daemon=True)
        t.start()
        ths.append((nm, t))
    res, metas = {}, {}
    deadline = _now() + budget_ms / 1000.0
    for nm, t in ths:
        t.join(timeout=max(0.001, deadline - _now()))
        if nm in got:
            res[nm], metas[nm] = got[nm][0] or [], got[nm][1] or {}
        else:
            res[nm], metas[nm] = [], {"ran": True, "why": "预算内没返回（线程仍在跑，回执标 timeout）"}
            if t.is_alive():
                _LIVE.append(t)
    return res, metas


def _run_par_map(T, plan, win, q):
    """stage1/分段探针：**每个探针各自独立预算**、并行跑，谁先回谁算，墙钟≈最大预算。
    生产实测 uia 496ms 会吃穿共享池、把 web 挤成 skipped；独立预算后 uia 超时只影响它自己。"""
    got, ths = {}, []
    start = _now()
    budget_max = max([b for _n, b in plan] or [0])

    def work(nm, fn, b):
        try:
            got[nm] = fn(T, win, q, b)
        except Exception as e:
            got[nm] = ([], {"ran": True, "why": "探针异常：%s: %s" % (type(e).__name__, e)})

    for nm, b in plan:
        fn = PROBES.get(nm)
        if not fn:
            continue
        t = threading.Thread(target=work, args=(nm, fn, b), daemon=True)
        t.start()
        ths.append((nm, t, b))
    deadline = start + budget_max / 1000.0 + 0.05
    while _now() < deadline and any(t.is_alive() for _n, t, _b in ths):
        time.sleep(0.01)
    res, metas = {}, {}
    for nm, t, b in ths:
        if nm in got:
            res[nm], metas[nm] = got[nm][0] or [], got[nm][1] or {}
        else:
            res[nm] = []
            metas[nm] = {"ran": True, "why": "超出 %dms 独立超时（仍在跑，回执标 timeout）" % b,
                         "timed_out": True, "budget_ms": b, "n": 0}
            if t.is_alive():
                _LIVE.append(t)
    return res, metas


def _run_seq(T, names, win, q, budget_ms):
    """主线程串行跑探针：UIA/COM 不能在多线程里并发（实测并发会 access violation 崩进程）。"""
    res, metas = {}, {}
    end = _now() + budget_ms / 1000.0
    for nm in names:
        fn = PROBES.get(nm)
        if not fn:
            continue
        if _now() >= end:
            res[nm], metas[nm] = [], {"ran": False, "why": "本段总预算用尽，跳过"}
            continue
        try:
            res[nm], metas[nm] = fn(T, win, q, max(20, int((end - _now()) * 1000)))
        except Exception as e:
            res[nm], metas[nm] = [], {"ran": True, "why": "探针异常：%s: %s" % (type(e).__name__, e)}
    return res, metas


def _run_par(T, names, win, q, budget_ms):
    """并行跑一组 HTTP/图像探针：**每个探针各自 budget_ms 硬超时**，谁先回谁算。
    墙钟 ≈ budget_ms（不是 4 个探针串行累加）；超时的探针在 probes 里标 timeout，不拖累其它探针。"""
    got, ths = {}, []
    end = _now() + budget_ms / 1000.0 + 0.05

    def work(nm, fn):
        try:
            got[nm] = fn(T, win, q, budget_ms)
        except Exception as e:
            got[nm] = ([], {"ran": True, "why": "探针异常：%s: %s" % (type(e).__name__, e)})

    for nm in names:
        fn = PROBES.get(nm)
        if not fn:
            continue
        t = threading.Thread(target=work, args=(nm, fn), daemon=True)
        t.start()
        ths.append((nm, t))
    res, metas = {}, {}
    while _now() < end and any(t.is_alive() for _n, t in ths):
        time.sleep(0.01)
    for nm, t in ths:
        if nm in got:
            res[nm], metas[nm] = got[nm][0] or [], got[nm][1] or {}
        else:
            ms = int((_now() - end + budget_ms / 1000.0 + 0.05) * 1000)
            res[nm], metas[nm] = [], {"ran": True, "why": "超出 %dms 硬超时（仍在跑，回执标 timeout）" % budget_ms}
            if t.is_alive():
                _LIVE.append(t)
    return res, metas


def _pick_cluster(cl, verdict):
    """按判决指定的矩形挑回那一簇（没有指定就取排序第一）。"""
    p = verdict.get("pick_rect")
    if p:
        for g in cl:
            if g["rect"] == p:
                return g
    return cl[0] if cl else None


def resolve_v0(T, q, opt=None):
    opt = opt or {}
    t0 = _now()
    if os.path.exists(STOPF):
        return {"ok": False, "gate": "refuse", "reason": "stop", "stage": None,
                "why": "STOP 存在，按纪律停手（不猜、不点）", "ms": _ms(t0)}
    win, werr = T.pick_window(q.get("window"))
    if not win:
        return {"ok": False, "gate": "refuse", "reason": "window_miss", "stage": None,
                "name": q.get("name") or "", "ms": _ms(t0), "why": "窗口没定位到：" + str(werr),
                "next": "用 python 目标.py windows 看可见窗口"}
    if not (q.get("name") or q.get("cls") or q.get("tpl")):
        return {"ok": False, "gate": "refuse", "reason": "usage", "stage": None,
                "name": "", "ms": _ms(t0), "why": "空名字不当通配", "next": "给 --name 或 --cls/--tpl"}
    if q.get("tpl") and not q.get("name"):
        # v0 不接管纯模板路（老链 _resolve_tpl 已有完整回执），只提示
        return {"ok": False, "gate": "refuse", "reason": "tpl_only", "stage": None,
                "name": "", "ms": _ms(t0), "why": "v0 只解析有名字的目标；纯 --tpl 走 resolve --by tpl",
                "next": "python 目标.py resolve --by tpl --tpl <路径>"}

    s1 = int(opt.get("stage1_ms") or STAGE1_MS)
    s2 = int(opt.get("stage2_ms") or STAGE2_MS)

    def collect(only=None):
        """跑两段（stage2 只在需要时）。only=("text",) → 只重跑那一路（t26-② 重感知不重跑整个 stage1）。
        返回 (kept, cl, probes_st1, probes_st2, vetoed, need2, strong)。"""
        only = set(only) if only else None
        # ① l0 是缓存校验（ControlFromPoint 1–3ms + 字典读），放在 stage1 预算**之外**，
        #    否则它自己就能把 60ms 吃穿，uia/web 直接被 skipped（生产会话实测 l0 172ms）。
        c1, st1_ = {}, {}
        if (only is None or "l0" in only) and "l0" in PROBES:
            l0c, l0m = PROBES["l0"](T, win, q, s1)
            st1_["l0"] = l0m
            if l0c:
                c1["l0"] = l0c
        plan = [(n, b) for n, b in STAGE1_PLAN if only is None or n in only]
        if opt.get("stage1_ms"):     # 显式 --stage1-ms 时压 uia/web 的独立预算（text 仍有自己的 900ms）
            plan = [(n, int(opt["stage1_ms"])) if n in ("uia", "web") else (n, b) for n, b in plan]
        if plan:
            c1b, st1b = _run_par_map(T, plan, win, q)
        else:
            c1b, st1b = {}, {}
        c1.update(c1b)
        st1_.update(st1b)
        raw = [c for v in c1.values() for c in (v or [])]
        kept, vetoed_ = veto_names(q, raw)
        cl_ = cluster(kept)
        strong_ = _strong_anchor(cl_, st1_, q)
        want2 = (only is None) or bool(only & set(SOURCES2))
        need2_ = want2 and not strong_ and (
            (not cl_) or (not _structure_sources(cl_[0])) or cl_[0]["vision_votes"] == 0)
        st2_ = {}
        if need2_:
            # t28：stage2 按探针各自预算（yolo 800ms，其余 400ms），并行跑；显式 --stage2-ms 时统一压到该值。
            plan2 = [(n, b) for n, b in STAGE2_PLAN if only is None or n in only]
            if opt.get("stage2_ms"):
                plan2 = [(n, s2) for n, _b in plan2]
            c2, st2_ = _run_par_map(T, plan2, win, q)
            raw2 = [c for v in c2.values() for c in (v or [])]
            kept2, veto2 = veto_names(q, raw2)
            kept = kept + kept2
            vetoed_ = vetoed_ + veto2
            cl_ = cluster(kept)
        return kept, cl_, st1_, st2_, vetoed_, need2_, strong_

    kept, cl, st1, st2, vetoed, need2, strong = collect()
    verdict = decide(q, cl, {}, {"s1": s1, "s2": s2}, t0)
    # t33：structure 精确唯一命中时，vision 分歧只记录、不拦点。
    # 不覆盖 name_ambiguous（同名多处分不清点哪个）与 vision_only（根本没有 structure 证据）。
    strong_st = _exact_structure_cluster(cl, st1, q)
    if strong_st and verdict["gate"] == "refuse" and verdict.get("reason") == "conflict":
        verdict = {"gate": "click", "reason": None, "single_source": False, "verify_after": True,
                   "confidence_hint": confidence_hint(strong_st, len(_best_per_group(cl))),
                   "pick_rect": strong_st["rect"], "conflict": verdict.get("conflict"),
                   "conflict_ignored": "vision", "detail": verdict.get("detail"),
                   "why": "t33：structure 精确唯一命中 '%s' @ %s，vision 分歧只记录不拦点；点后必须回读"
                          % (_short(strong_st["rep"]["name"], 24), strong_st["rect"])}
    best = _pick_cluster(cl, verdict)
    # deterministic 只在「最终要点的那一簇就是强锚簇」时才置真：
    # 否则同名强锚在旁边、verdict 却按别的簇点了，回执会谎称确定性。
    if strong or (strong_st and best and iou(best["rect"], strong_st["rect"]) >= 0.5):
        verdict["deterministic"] = True

    # ④ 有界重感知：单源通过 / 两组冲突 / 多簇分歧 → 重跑一次（探针内部重截屏、重抓 UIA）
    #    t26：文本强锚（名字完全相等、唯一精确候选）跳过重感知；其余只重跑产生候选的那一路。
    #    t33：structure 精确唯一命中也不重感知——重感知只会把确定性结果推翻成 persistent_disagreement。
    reperceive_count = 0
    reperceived_note = None
    reperceive_sources = []
    rep_wanted = bool(best) and (not strong) and (not strong_st) and (
        (verdict.get("single_source") and verdict["gate"] == "click")
        or (verdict["gate"] == "refuse" and verdict["reason"] in ("conflict", "ambiguous", "name_ambiguous")))
    if rep_wanted:
        if verdict["reason"] in ("conflict", "ambiguous", "name_ambiguous"):
            reperceive_sources = sorted({s for g in cl[:3] for s in g.get("votes", {})})
        else:
            reperceive_sources = sorted(best.get("votes") or {})
        only = tuple(n for n in reperceive_sources if n in PROBES) or None
        kept_r, cl_r, st1_r, st2_r, veto_r, _n2, _s2 = collect(only=only)
        reperceive_count = 1
        v_r = decide(q, cl_r, {}, {"s1": s1, "s2": s2}, t0)
        b_r = _pick_cluster(cl_r, v_r)
        stable = bool(best and b_r and iou(best["rect"], b_r["rect"]) >= 0.5
                      and set(best["groups"]) & set(b_r["groups"]))
        if stable:
            reperceived_note = "第二遍复现同一簇（IoU≥0.5、同组），采信第二遍"
            kept, cl, st1, st2, vetoed, need2 = kept_r, cl_r, st1_r, st2_r, veto_r, _n2
            verdict, best = v_r, _pick_cluster(cl_r, v_r)
        else:
            reperceived_note = "第二遍没复现同一簇 → 拒点（persistent_disagreement）"
            verdict = {"gate": "refuse", "reason": "persistent_disagreement", "single_source": False,
                       "verify_after": False,
                       "detail": "两轮重感知结果不一致：%s vs %s" %
                                 ([best["rect"]] if best else None, [b_r["rect"]] if b_r else None)}
            best = _pick_cluster(cl, verdict)

    # 单源通过再叠一道形状闸：宽条/巨框不是图标，不敢单源放行
    if verdict["gate"] == "click" and verdict.get("single_source") and best:
        _l, _t, _w, _h = best["rect"]
        ar = _w / float(max(1, _h))
        if not (12 <= _w <= 200 and 12 <= _h <= 200 and 0.3 <= ar <= 3.3):
            verdict = {"gate": "refuse", "reason": "single_source_not_icon", "single_source": True,
                       "verify_after": False, "confidence_hint": verdict.get("confidence_hint"),
                       "detail": "唯一来源给的是 %dx%d 的宽条/巨框，不是图标尺寸，不敢单源放行" % (_w, _h)}

    votes = {}
    for c in kept:
        votes[c["source"]] = votes.get(c["source"], 0) + 1
    disagreement = verdict.pop("detail", None) or {}
    if best and len(cl) > 1:
        d = {"top1": _cluster_brief(cl[0]), "top2": _cluster_brief(cl[1])}
        disagreement = d if not disagreement else {"clusters": d, "note": disagreement}

    verify_base = None
    if verdict.get("verify_after") and best:
        verify_base = snapshot(T, win, best["rect"], best["rep"]["name"])

    rcp = {"ok": verdict["gate"] == "click", "gate": verdict["gate"], "reason": verdict["reason"],
           "why": verdict.get("why"),
           "stage": "stage2" if need2 else "stage1",
           "name": (q.get("name") or "").strip(), "window": win.get("title"),
           "hwnd": win.get("hwnd"), "window_from": win.get("window_from"),
           "rect": None if verdict["reason"] == "vision_only" else (best["rect"] if best else None),
           "center": None if verdict["reason"] == "vision_only" else (best["center"] if best else None),
           "source": best["rep"]["source"] if best else None,
           "source_groups": {s: group_of(s) for s in sorted(votes)},
           "single_source": bool(verdict.get("single_source")),
           "verify_after": bool(verdict.get("verify_after")),
           "reperceive_count": reperceive_count, "reperceive_sources": reperceive_sources, "deterministic": bool(verdict.get("deterministic")),
           "correlation_note": (best.get("corr") if best else None),
           "votes": votes, "confidence_hint": verdict.get("confidence_hint"),
           "conflict": verdict.get("conflict"), "conflict_ignored": verdict.get("conflict_ignored"),
           "clusters": [_cluster_brief(g) for g in cl[:5]],
           "n_candidates": len(kept), "vetoed": vetoed[:6],
           "candidates": [_brief(c) for c in sorted(kept, key=lambda x: -x["score"])[:8]],
           "disagreement": disagreement or None,
           "reperceive_note": reperceived_note,
           "verify_baseline": verify_base,
           "probes": ({"stage1": st1} if not st2 else {"stage1": st1, "stage2": st2}),
           "budget_ms": {"stage1": s1, "stage2": s2, "stage2_per_probe": dict(STAGE2_PLAN)},
           "ms": _ms(t0), "dry": True, "resolver": "v0.1"}
    if not rcp["ok"]:
        rcp["next"] = ("视觉单源不点：让 structure 源可用（SPINE_TEXT=1），或给 --tpl 精确模板，"
                       "或从 candidates 里挑一条再用 --cls 收窄"
                       if rcp["reason"] == "vision_only" else
                       "换更精确的名字/加 --fuzzy；或 python 目标.py resolve --by text --name <片段> 手动核"
                       if rcp["reason"] in ("ambiguous", "single_source_not_icon", "single_source_low_score") else
                       "用 python 目标.py windows 确认窗口；STOP 存在时先撤 STOP")
    _drain(2.0)   # 被放弃的 UIA 线程若还在跑，解释器关停时会 access violation
    return rcp


def main(argv, mod=None):
    T = mod
    if T is None:
        sys.path.insert(0, HERE)
        import 目标 as T  # noqa
    opt = {"dry": True}
    i = 0
    while i < len(argv):
        a = argv[i]
        if not a.startswith("-"):
            i += 1
            continue
        k = a.lstrip("-").replace("-", "_")
        if k in ("dry", "fuzzy"):
            opt[k] = True
            i += 1
            continue
        if i + 1 < len(argv):
            opt[k] = argv[i + 1]
            i += 2
            continue
        opt[k] = True
        i += 1
    q = {"window": opt.get("window"), "name": opt.get("name"), "cls": opt.get("cls"),
         "type": opt.get("type"), "tpl": opt.get("tpl"),
         "nth": int(opt["nth"]) if str(opt.get("nth", "")).isdigit() else None,
         "fuzzy": bool(opt.get("fuzzy"))}
    r = resolve_v0(T, q, opt)
    print(json.dumps(r, ensure_ascii=False))
    if r.get("gate") == "click":
        return 0
    return 3 if r.get("reason") == "stop" else (2 if r.get("reason") == "usage" else 1)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
