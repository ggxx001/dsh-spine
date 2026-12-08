#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""脊髓教训库（2026-11-24）

她问的：「失败的地方可以学习如何避免吗」。
这脚本只做一件事：把 训练/ui-detect/trace.jsonl 里失败的轨迹按
（动词 × 失败类别）和（窗口 × 失败类别）聚合，对照一张固定的「怎么办」表，
生成 训练/ui-detect/教训.json（机器读）和 教训.md（人读）。

- 用法拒绝（缺 --window）单列，不算动作失败。
- 同一 (verb, window) 失败 >=3 次才进「按窗口」表，避免噪声。
- 脊髓统.py 在拒绝点击时会读 教训.json，把对应建议附在 why 里。

用法：python 脊髓教训.py            # 生成两份文件并打印摘要
      python 脊髓教训.py --json     # 只打印 JSON
"""
import json
import os
import sys
import time
from collections import Counter, defaultdict

BASE = r"D:\嘎嘎大鱼"
TRACE_DIR = os.path.join(BASE, "训练", "ui-detect")
FILES = [os.path.join(TRACE_DIR, "trace.jsonl"), os.path.join(TRACE_DIR, "trace.1.jsonl")]
OUT_JSON = os.path.join(TRACE_DIR, "教训.json")
OUT_MD = os.path.join(TRACE_DIR, "教训.md")

ADVICE = {
    "usage_refused": "带上 --window <标题片段>（当前前台确认无误可用 @fg）：脊髓靠它判落点归属与弹窗覆盖",
    "no_change": "点完画面和控件都没变：先 popups 看有没有弹窗挡着，再用 see 重新定位叶子元素，别原坐标重点",
    "focus_lost": "发键前先点进输入框、回读焦点是不是 EditControl，再发键",
    "not_found": "没定位到：换 see/OCR 索引重建，或把窗口放到 100% 缩放再试",
    "window_not_found": "先 windows 列出真实标题，--window 只取标题里连续的一段，别写整句",
    "bad_coords": "坐标要全屏物理像素；先 see 或看截图量，别按缩放后的尺寸算",
    "foreground": "目标不在前台：确认没被 DSH/弹窗抢走，必要时先 focus 或 popups 处理",
    "verify_failed": "目标状态没等到：把 --expect 放宽成可验证的状态，或先等界面稳定",
    "no_response": "区域没响应：窗口可能最小化了，先还原再点",
    "stopped": "急停文件在：确认 STOP 已撤销再动手",
    "gate_lock": "闸门/锁被占：等上一次动作收尾，或她自己正在用键鼠",
    "suppressed": "历史失败被降权：这条模板本来就不准，改用 see 现找",
    "rule_blocked": "被规则拦：看回执里的规则名，按规则换做法",
    "timeout": "超时：拆小动作或加 --timeout",
    "other": "看回执原文，优先复现一次再定位",
}


def load():
    rows = []
    for p in FILES:
        if not os.path.exists(p):
            continue
        with open(p, "r", encoding="utf-8") as f:
            for ln in f:
                ln = ln.strip()
                if not ln:
                    continue
                try:
                    rows.append(json.loads(ln))
                except Exception:
                    continue
    return rows


def _is_usage(r):
    # 老轨迹是旧分类逻辑写的（category=other），这里按原话补判一次，历史数据也能算进「用法拒绝」
    if r.get("category") == "usage_refused":
        return True
    why = (r.get("why") or "")
    return ("需要 --window" in why) or ("已拒绝、未移动鼠标" in why)


SOFT_NO_CHANGE_MIN = 20   # 同一窗口 ≥20 次「画面没变」= 这个应用的点击本来就没有视觉反馈，不算工具失败


def build(rows):
    for r in rows:
        if (not r.get("ok")) and _is_usage(r):
            r["category"] = "usage_refused"
            r["category_name"] = "用法：缺 --window 被拒"
    # 第一遍：找出「点击没有视觉反馈」的窗口（同花顺就是典型：点列表只换选中行，截图像素不变）
    _nc = Counter()
    for r in rows:
        if (not r.get("ok")) and r.get("category") == "no_change" and not r.get("soft"):
            _nc[(r.get("window") or "").strip()] += 1
    soft_windows = {w: n for w, n in _nc.items() if w and n >= SOFT_NO_CHANGE_MIN}
    for r in rows:
        w = (r.get("window") or "").strip()
        if (not r.get("ok")) and r.get("category") == "no_change" and w in soft_windows:
            r["soft"] = True
    total = len(rows)
    fails = [r for r in rows if not r.get("ok")]
    usage = [r for r in fails if r.get("category") == "usage_refused"]
    real = [r for r in fails if r.get("category") != "usage_refused" and not r.get("soft")]
    soft = [r for r in fails if r.get("soft")]

    by_verb = defaultdict(lambda: {"n": 0, "fail": 0, "usage": 0, "cats": Counter(), "ms": []})
    for r in rows:
        v = r.get("verb") or "?"
        d = by_verb[v]
        d["n"] += 1
        if (not r.get("ok")) and r.get("category") == "usage_refused":
            d["usage"] += 1
        if r.get("ms"):
            d["ms"].append(r["ms"])
        if not r.get("ok") and r.get("category") != "usage_refused" and not r.get("soft"):
            d["fail"] += 1
            d["cats"][r.get("category") or "other"] += 1

    by_window = defaultdict(Counter)
    cat_why = defaultdict(Counter)
    for r in real:
        w = (r.get("window") or "").strip() or "(未指定窗口)"
        by_window[(r.get("verb") or "?", w)][r.get("category") or "other"] += 1
        why = (r.get("why") or "")[:80]
        if why:
            cat_why[r.get("category") or "other"][why] += 1

    verbs = {}
    for v, d in by_verb.items():
        ms = sorted(d["ms"])
        p50 = ms[len(ms) // 2] if ms else 0
        verbs[v] = {
            "n": d["n"],
            "fail": d["fail"],
            "usage": d["usage"],
            "fail_rate": round(d["fail"] / d["n"], 3) if d["n"] else 0,
            "p50_ms": p50,
            "top": [{"category": c, "n": n, "advice": ADVICE.get(c, ADVICE["other"])}
                    for c, n in d["cats"].most_common(3)],
        }

    hotspots = []
    for (v, w), c in by_window.items():
        n = sum(c.values())
        if n < 3:
            continue
        cat, cnt = c.most_common(1)[0]
        hotspots.append({"verb": v, "window": w, "fails": n, "top_category": cat,
                         "top_n": cnt, "advice": ADVICE.get(cat, ADVICE["other"])})
    hotspots.sort(key=lambda x: -x["fails"])

    return {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "total": total,
        "fail_total": len(fails),
        "usage_refused": len(usage),
        "soft_no_change": len(soft),
        "soft_windows": soft_windows,
        "real_fail": len(real),
        "real_fail_rate": round(len(real) / total, 3) if total else 0,
        "verbs": verbs,
        "hotspots": hotspots[:25],
        "top_why": {c: w.most_common(1)[0][0] for c, w in cat_why.items()},
    }


def render_md(d):
    L = []
    L.append("# 脊髓教训库（自动生成，别手改）")
    L.append("")
    L.append("生成：{0} ｜ 轨迹 {1} 条 ｜ 失败 {2}（参数用法拒绝 {3}、应用无视觉反馈 {4} 都不算动作失败）｜ 真失败 {5}（{6:.1f}%）".format(
        d["generated_at"], d["total"], d["fail_total"], d["usage_refused"], d.get("soft_no_change", 0),
        d["real_fail"], d["real_fail_rate"] * 100))
    L.append("")
    L.append("## 每个动作的失败面")
    L.append("")
    L.append("| 动作 | 次数 | 真失败 | 失败率 | p50 | 主要失败类别 → 怎么办 |")
    L.append("| --- | --- | --- | --- | --- | --- |")
    for v in sorted(d["verbs"], key=lambda x: -d["verbs"][x]["fail"]):
        e = d["verbs"][v]
        top = "；".join("{0}×{1} → {2}".format(t["category"], t["n"], t["advice"]) for t in e["top"]) or "—"
        L.append("| {0} | {1} | {2} | {3:.0f}% | {4}ms | {5} |".format(
            v, e["n"], e["fail"], e["fail_rate"] * 100, e["p50_ms"], top))
    L.append("")
    L.append("## 按窗口的热点（失败 >=3 次）")
    L.append("")
    if not d["hotspots"]:
        L.append("（没有达到阈值的窗口）")
    for h in d["hotspots"]:
        L.append("- **{0} @ {1}**：{2} 次失败，最多是 {3}（{4}）→ {5}".format(
            h["verb"], h["window"], h["fails"], h["top_category"], h["top_n"], h["advice"]))
    L.append("")
    L.append("## 最近最典型的失败原话")
    for c, w in d["top_why"].items():
        L.append("- `{0}`：{1}".format(c, w))
    return "\n".join(L)


def hint_for(verb, window):
    """脊髓统.py 直接 import 这个：给当前动作/窗口找一条该听的教训。找不到返回 None。
    不重算全量，只读 教训.json（由本脚本定期生成）。"""
    try:
        with open(OUT_JSON, "r", encoding="utf-8") as f:
            d = json.load(f)
    except Exception:
        return None
    w = (window or "").strip()
    if w == "(未指定窗口)":
        e = (d.get("verbs") or {}).get(verb) or {}
        if e.get("usage"):
            return {"advice": ADVICE["usage_refused"], "fails": e.get("usage"), "category": "usage_refused"}
        return None
    # 先精确，再按「标题里含这段」模糊——同花顺这类标题随股票名变（同花顺(9.60.90) - 龙虎榜），
    # 精确匹配永远命不中，等于没学。取命中里失败次数最多的那条。
    best = None
    for h in d.get("hotspots") or []:
        if h.get("verb") != verb or not w:
            continue
        hw = (h.get("window") or "").strip()
        if not hw or hw == "(未指定窗口)":
            continue
        if hw == w or hw in w or w in hw:
            if best is None or (h.get("fails") or 0) > (best.get("fails") or 0):
                best = h
    if best:
        return {"advice": best.get("advice"), "fails": best.get("fails"), "category": best.get("top_category")}
    e = (d.get("verbs") or {}).get(verb) or {}
    top = (e.get("top") or [])
    if top and e.get("fail"):
        return {"advice": top[0].get("advice"), "fails": e.get("fail"), "category": top[0].get("category")}
    return None


def main():
    rows = load()
    d = build(rows)
    if "--json" in sys.argv:
        print(json.dumps(d, ensure_ascii=False, indent=1))
        return 0
    try:
        os.makedirs(TRACE_DIR, exist_ok=True)
        with open(OUT_JSON, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
        with open(OUT_MD, "w", encoding="utf-8") as f:
            f.write(render_md(d) + "\n")
    except Exception as e:
        print("写教训文件失败：{0}".format(e))
        return 1
    print("轨迹 {0} 条，真失败 {1}（{2:.1f}%），参数用法拒绝 {3}".format(
        d["total"], d["real_fail"], d["real_fail_rate"] * 100, d["usage_refused"]))
    print("已写：{0}".format(OUT_JSON))
    print("已写：{0}".format(OUT_MD))
    for h in d["hotspots"][:8]:
        print("  热点 {0} @ {1}：{2} 次 / {3}".format(h["verb"], h["window"] or "(空)", h["fails"], h["top_category"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
