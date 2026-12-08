# -*- coding: utf-8 -*-
"""动作级编译：把「跑成功过的一条序列」里的落点记下来，下次直接照着做。

跟轨迹缓存（元素级）不一样：那个只省「找字」，这个省「找 + 判层 + 截图前后对比」整段。
判据：同一条链第二次跑，耗时降一个数量级；任何一步对不上（窗口没了/尺寸变了/落点超界）就整条回退到普通跑法，不做半快半慢。
"""
import hashlib
import json
import os
import time

HERE = os.path.dirname(os.path.abspath(__file__))
OUTD = os.path.join(HERE, "编译")
PLAN = os.path.join(OUTD, "序列计划.json")
SCHEMA = 1
RECT_TOL = 3  # 窗口挪动超过 3px 就不认（坐标系会整体偏）


def _load():
    try:
        with open(PLAN, encoding="utf-8") as f:
            d = json.load(f)
        if d.get("schema") == SCHEMA:
            return d
    except Exception:
        pass
    return {"schema": SCHEMA, "plans": {}}


def _save(d):
    os.makedirs(OUTD, exist_ok=True)
    tmp = PLAN + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    os.replace(tmp, PLAN)


def key_of(steps, extra=""):
    blob = json.dumps(steps, ensure_ascii=False, sort_keys=True) + "|" + str(extra)
    return hashlib.sha1(blob.encode("utf-8")).hexdigest()[:16]


def remember(key, rows):
    """rows: [{i, kind, at, window, rect, text?}]，只存可复现的步。"""
    d = _load()
    d["plans"][key] = {"rows": rows, "at": int(time.time()), "hits": d["plans"].get(key, {}).get("hits", 0)}
    _save(d)
    return d["plans"][key]


def recall(key):
    p = _load()["plans"].get(key)
    if not p:
        return None
    # 窗口尺寸一改，所有坐标都得换，直接不认
    return p


def hit(key):
    d = _load()
    if key in d["plans"]:
        d["plans"][key]["hits"] = d["plans"][key].get("hits", 0) + 1
        _save(d)


def drop(key):
    d = _load()
    d["plans"].pop(key, None)
    _save(d)


def _rect_ok(now, was):
    if not now or not was or len(now) < 4 or len(was) < 4:
        return False
    return all(abs((now[i] or 0) - (was[i] or 0)) <= RECT_TOL for i in range(4))


def can_replay(key):
    """能不能整条重放：每一步的窗口都还在、位置没变。返回 (ok, why)。"""
    p = recall(key)
    if not p:
        return False, "没有编译记录（这条链还没成功跑过）"
    import 目标
    for r in p["rows"]:
        w = r.get("window")
        if not w:
            continue
        win, why = 目标.pick_window(w)
        if not win:
            return False, "窗口「%s」不在了：%s" % (w, why)
        if not _rect_ok(win.get("rect"), r.get("rect")):
            return False, "窗口「%s」位置/尺寸变了（%s → %s）" % (w, r.get("rect"), win.get("rect"))
    return True, "ok"
