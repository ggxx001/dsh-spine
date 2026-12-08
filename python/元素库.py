#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""元素库 v2：一个元素可以有多种身份（targets[]），文件根上带 windows 索引。

为什么是 targets[] 而不是再加几个平铺字段（2026-11-25）：
    同一个目标在两边各有各的身份——UIA 那边是 Name/ControlType/ClassName，
    视觉那边是模板图 + box。平铺字段（ui_text/template/box）只能表达「一个元素一种身份」，
    一旦同一元素在两个窗口/两种 DPI 下学到两个模板，就只能覆盖或建两条。
    targets[] 让一条记录挂多个身份，谁命中就回填谁；旧字段全部原样保留，旧读法不用改。

兼容：
    - 读：没有 targets 的条目按现有字段现场推导（template→vision 身份；ui_text/name→uia 身份），
      不写盘；真正落盘只在 migrate() 或回填时。
    - 写：保留所有旧键；只新增 targets / windows / version。
    - 旧读者（手眼.py 等）只取 data["items"]，根上多 windows 不影响它们。

命令行：
    python 元素库.py migrate [--dry]
    python 元素库.py stat
    python 元素库.py find --name 关闭 [--tag DSH]
"""
import argparse
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
LEARNED = os.path.join(HERE, "学习到的元素.json")
VERSION = 2

UIA_KEYS = ("ui_text", "name", "uia_name", "type", "class", "auto_id")


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%S+08:00")


def load(path=None):
    """读文件并补齐 v2 视图（targets/windows）。不写盘。"""
    p = path or LEARNED
    with open(p, encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data.get("items"), list):
        data["items"] = []
    for it in data["items"]:
        if not isinstance(it.get("targets"), list):
            it["targets"] = targets_of(it)
        it["targets"] = dedupe_targets(it["targets"])
    data["windows"] = merge_windows(data.get("windows") or {}, data["items"])
    return data


def targets_of(it):
    """从旧字段推导身份列表（幂等；已存在的身份不重复加）"""
    ts = []
    tpl = (it.get("template") or "").strip()
    if tpl:
        ts.append({"by": "vision", "template": tpl, "box": it.get("box"),
                   "center": it.get("center"), "score": it.get("match_score"),
                   "window": it.get("tag"), "source": it.get("from") or "legacy"})
    nm = (it.get("ui_text") or "").strip()
    ks = str(it.get("kind_source") or "").lower()
    if not nm and ks.startswith("uia"):
        nm = (it.get("name") or "").strip()
    if nm:
        ts.append({"by": "uia", "name": nm, "type": it.get("type"), "class": it.get("class"),
                   "auto_id": it.get("auto_id"), "window": it.get("tag"),
                   "source": it.get("from") or "legacy"})
    return ts


def _target_key(t):
    """同一个身份的去重键：uia 看名字+窗口，vision 看模板路径。
    键里不含 type/class——它们是可以后来补的字段，含进键会让同一条命中写成两条
    （2026-11-25 实测：迁移时无 type 的旧 target 和回填带 type 的新 target 并存）。"""
    if t.get("by") == "vision":
        return ("vision", (t.get("template") or "").lower())
    return ("uia", (t.get("name") or ""), (t.get("window") or ""))


def dedupe_targets(ts):
    """同键合并：保留先到的位置与 at，用后到的非空字段补空。返回去重后列表。"""
    out = {}
    for t in ts or []:
        k = _target_key(t)
        old = out.get(k)
        if old is None:
            out[k] = dict(t)
            continue
        for f, v in t.items():
            if v not in (None, "", []):
                if old.get(f) in (None, "", [], 0):
                    old[f] = v
                elif f == "at" and (v or "") > (old.get("at") or ""):
                    old[f] = v
    return list(out.values())


def add_target(it, t):
    """加一个身份；已存在同键就合并（保留旧值，补空字段）。返回 'add'/'merge'/'same'。"""
    if not isinstance(it.get("targets"), list):
        it["targets"] = targets_of(it)
    k = _target_key(t)
    for old in it["targets"]:
        if _target_key(old) != k:
            continue
        changed = False
        for f, v in t.items():
            if v not in (None, "", []) and old.get(f) in (None, "", [], 0):
                old[f] = v
                changed = True
        old["at"] = t.get("at") or _now()
        return "merge" if changed else "same"
    t.setdefault("at", _now())
    it["targets"].append(t)
    return "add"


def merge_windows(windows, items):
    """windows 索引：tag → 见过的窗口标题 / 别名 / 最后见到时间 / 命中数。
    tag 是元素归属的界面名（学习时定），标题是当次真窗口；两边都留着，换标题不丢映射。"""
    out = dict(windows or {})
    for it in items:
        tag = (it.get("tag") or "").strip()
        if not tag:
            continue
        w = out.get(tag)
        if not isinstance(w, dict):
            w = out[tag] = {"titles": [], "aliases": [tag], "count": 0}
        for f in ("titles", "aliases"):
            w.setdefault(f, [])
        w.setdefault("count", 0)
        w["count"] = int(w.get("count") or 0) + 1
        t = (it.get("window") or "").strip()
        if t and t not in w["titles"]:
            w["titles"].append(t)
        for a in (it.get("window_alias"), it.get("tag")):
            a = (a or "").strip()
            if a and a not in w["aliases"]:
                w["aliases"].append(a)
    return out


def note_window(data, title, tag=None, alias=None):
    """回填时记窗口 ↔ tag 的映射；tag 空就用 tag 原名，title 空就只留 tag。"""
    tag = (tag or title or "").strip()[:60]
    if not tag:
        return None
    w = data.setdefault("windows", {}).setdefault(tag, {"titles": [], "aliases": [tag], "count": 0})
    w.setdefault("titles", [])
    w.setdefault("aliases", [tag])
    if title and title not in w["titles"]:
        w["titles"].append(title)
    for a in (alias, tag):
        if a and a not in w["aliases"]:
            w["aliases"].append(a)
    w["last_seen"] = _now()
    return tag


def save(data, path=None, backup=None):
    """原子写：先写 .tmp 再 replace；backup 给后缀就先把原文件复制一份。"""
    p = path or LEARNED
    data["version"] = VERSION
    data["windows"] = merge_windows(data.get("windows") or {}, data.get("items") or [])
    if backup and os.path.exists(p):
        with open(p, "rb") as src, open(p + backup, "wb") as dst:
            dst.write(src.read())
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, p)
    return p


def find_item(data, name=None, template=None, tag=None):
    """按身份找条目，返回 [(item, 命中方式)]。
    先精确（uia name 相等 / 模板路径相同），再包含；同名多条时返回多条，让调用方不猜。"""
    out, seen = [], set()
    for it in data.get("items") or []:
        its = it.get("targets") or targets_of(it)
        hit = None
        if name:
            n = name.strip()
            if any(t.get("by") == "uia" and (t.get("name") or "").strip() == n for t in its):
                hit = "uia-exact"
            elif any(t.get("by") == "uia" and n in (t.get("name") or "") for t in its):
                hit = "uia-contains"
            elif (it.get("ui_text") or "").strip() == n or (it.get("name") or "").strip() == n:
                hit = "legacy-exact"
        if not hit and template:
            tpl = template.lower()
            if any(t.get("by") == "vision" and tpl in (t.get("template") or "").lower() for t in its):
                hit = "vision"
        if not hit:
            continue
        if tag and (it.get("tag") or "").strip() and tag != it.get("tag"):
            continue
        k = id(it)
        if k in seen:
            continue
        seen.add(k)
        out.append((it, hit))
    return out


def touch(it, success=True, score=None, note=None):
    """更新命中统计（不编造名字）"""
    now = _now()
    if success:
        it["hit"] = int(it.get("hit") or 0) + 1
        it["used_count"] = int(it.get("used_count") or 0) + 1
        it["last_hit"] = now
        if score is not None:
            it["last_score"] = score
    else:
        it["miss"] = int(it.get("miss") or 0) + 1
        it["last_miss"] = now
    if note:
        it["last_note"] = str(note)[:120]


def migrate(path=None, dry=True):
    """旧库升 v2：给每条补 targets[]、给根补 windows。dry=True 只统计不写。"""
    d = load(path)
    p = path or LEARNED
    before = json.load(open(p, encoding="utf-8"))
    n_items = len(d["items"])
    n_with_tpl = sum(1 for it in d["items"] if (it.get("template") or "").strip())
    n_with_name = sum(1 for it in d["items"] if any(t.get("by") == "uia" for t in it["targets"]))
    n_targets = sum(len(it.get("targets") or []) for it in d["items"])
    rep = {"ok": True, "dry": bool(dry), "path": p, "version_before": before.get("version"),
           "items": n_items, "items_with_targets": n_items,
           "uia_targets": n_with_name, "vision_targets": n_with_tpl, "targets_total": n_targets,
           "windows": len(d.get("windows") or {}), "window_keys_sample": list(d.get("windows") or {})[:8],
           "ms": None}
    t0 = time.perf_counter()
    if not dry:
        save(d, p, backup=".bak-before-elemv2-20261125")
        rep["backup"] = p + ".bak-before-elemv2-20261125"
    rep["ms"] = int((time.perf_counter() - t0) * 1000)
    return rep


def stat(path=None):
    d = load(path)
    items = d["items"]
    by_tag = {}
    for it in items:
        by_tag[it.get("tag") or "(无tag)"] = by_tag.get(it.get("tag") or "(无tag)", 0) + 1
    return {"ok": True, "version": d.get("version"), "items": len(items),
            "targets_total": sum(len(it.get("targets") or []) for it in items),
            "with_uia": sum(1 for it in items if any(t.get("by") == "uia" for t in it.get("targets") or [])),
            "with_vision": sum(1 for it in items if any(t.get("by") == "vision" for t in it.get("targets") or [])),
            "windows": len(d.get("windows") or {}),
            "by_tag": dict(sorted(by_tag.items(), key=lambda kv: -kv[1])[:12])}


def main(argv):
    ap = argparse.ArgumentParser(description="元素库 v2：targets[] + windows")
    ap.add_argument("cmd", nargs="?", default="stat", choices=("stat", "migrate", "find"))
    ap.add_argument("--name")
    ap.add_argument("--tag")
    ap.add_argument("--path")
    ap.add_argument("--dry", action="store_true")
    a = ap.parse_args(argv[1:])
    if a.cmd == "migrate":
        out = migrate(a.path, dry=a.dry)
    elif a.cmd == "find":
        if not a.name:
            print(json.dumps({"ok": False, "why": "find 需要 --name"}, ensure_ascii=False))
            return 2
        d = load(a.path)
        hits = find_item(d, name=a.name, tag=a.tag)
        out = {"ok": bool(hits), "count": len(hits),
               "items": [{"name": it.get("name"), "ui_text": it.get("ui_text"), "tag": it.get("tag"),
                          "template": it.get("template"), "status": it.get("status"), "mode": m,
                          "targets": len(it.get("targets") or [])} for it, m in hits[:10]]}
        if not hits:
            out["why"] = "元素库里没有名字/模板匹配「%s」" % a.name
    else:
        out = stat(a.path)
    print(json.dumps(out, ensure_ascii=False))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
