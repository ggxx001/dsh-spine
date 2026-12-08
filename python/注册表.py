# -*- coding: utf-8 -*-
"""脊髓 能力注册表选层（纯函数，不碰 UIA、不写文件）。

用途：给 resolve 的 auto 分支算「先试哪一层、每层给多少预算」。
注册表数据在 工具\\界面反射\\能力注册表.json（v0.1，含 target_zone 与 name_hints）；
设计见 交接\\脊髓-能力注册表-v0-20261125.md。

用法（不接进 resolve 时也能单独跑）：
    from 注册表 import pick_order, explain
    plan = pick_order("DSH NEXT", "Chrome_WidgetWin_1", "插件")
    # -> [("L0", 30.0), ("L1t", 300.0), ("L1", 150.0), ("L2", 60.0), ("L3", 800.0)]

约定（2026-11-25 卡 task_mww5xtxwizjtrnw）：
- 只改层顺序、不改层内算法；注册表缺失/坏/没有这个窗口 → 与今天一字不差的默认顺序。
- 不删层：不可信层（unavailable / locate_only / wrong_rect>0）挪到最后，回执里给 why。
- SPINE_REGISTRY=0 时整表不读（enabled=False 同效）。
- 只有调用方给出 integrity 时才比对 env；不给就不比（回执写 env=unchecked），
  理由：resolve 侧现在拿不到当前进程完整性，未预热前为它多开一次 COM 不划算。
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_PATH = os.path.join(HERE, "能力注册表.json")

TIERS = ("L0", "L1", "L1t", "L2", "L3")

# 今天 auto 的真实顺序：L0 缓存 -> L1 uia -> L2 win32 -> L3 视觉；文本层（L1t）只有 --by text 才走。
# 注册表缺失/坏/关闭时必须回到这个顺序——所以 L1t 排在最后，而不是 TIERS 里的第三位。
DEFAULT_ORDER = ("L0", "L1", "L2", "L3", "L1t")

# 默认预算（与 目标.py 现有默认一致：uia_timeout=150、TEXT_TIMEOUT_MS=300、
# win32 兜底 60、手眼整链实测 800–900ms，取 800）
TIER_BUDGET = {"L0": 30.0, "L1": 150.0, "L1t": 300.0, "L2": 60.0, "L3": 800.0}
# 预算口径（2026-11-25 Lead 指出）：全表统一值会把最该走的那层卡死——DSH L1t 实测 p50=382ms，
# 配 300ms 预算等于自己判自己超时。所以预算按「该窗口该层实测 p50 × 1.8」算（1.5–2 倍区间取中），
# 只有没有 p50 的层才退回 TIER_BUDGET 这个兜底值。
BUDGET_FACTOR = 1.8

USABLE_STATUS = ("measured", "partial", "stale")
_CACHE = {"path": None, "mtime": None, "size": None, "data": None, "status": "missing"}


# ---------------------------------------------------------------- 载入（带缓存）

def _load(path):
    """读注册表。返回 (dict|None, status)；status ∈ ok/missing/corrupt。"""
    try:
        st = os.stat(path)
    except OSError:
        return None, "missing"
    if (_CACHE["path"] == path and _CACHE["mtime"] == st.st_mtime_ns
            and _CACHE["size"] == st.st_size):
        return _CACHE["data"], _CACHE["status"]
    data, status = None, "corrupt"
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(data.get("windows"), dict):
            status = "ok"
        else:
            data = None
    except Exception:
        data = None
    _CACHE.update({"path": path, "mtime": st.st_mtime_ns, "size": st.st_size,
                   "data": data, "status": status})
    return data, status


# ---------------------------------------------------------------- 匹配

def norm_exe(exe):
    s = (exe or "").strip().lower()
    if s.endswith(".exe"):
        s = s[:-4]
    return s or "unknown"


def norm_cls(cls):
    return (cls or "").strip() or "unknown"


def _find_window(data, exe, cls):
    """按 key 精确匹配；miss 再按 match.exe/match.cls 宽松匹配。返回 (key, window) 或 (None, None)。"""
    e, c = norm_exe(exe), norm_cls(cls)
    windows = data.get("windows") or {}
    for k, w in windows.items():
        ke, kc = (k.split("|") + ["unknown"])[:2]
        if norm_exe(ke) == e and norm_cls(kc).lower() == c.lower():
            return k, w
    if e == "unknown":
        return None, None          # unknown 不泛化（见设计文档 §3）
    for k, w in windows.items():
        m = w.get("match") or {}
        me, mc = norm_exe(m.get("exe")), (m.get("cls") or "").strip().lower()
        if me == e and (not mc or mc == c.lower()):
            return k, w
    return None, None


def _infer_zone(window, name):
    hints = (window or {}).get("name_hints") or {}
    if not name or not hints:
        return "any", "none"
    nm = name.strip()
    if nm in hints:
        return (hints[nm].get("zone") or "any"), "name_hints"
    low = nm.lower()
    for k, v in hints.items():
        if k.strip().lower() == low:
            return (v.get("zone") or "any"), "name_hints"
    return "any", "none"


def _env_state(window, integrity):
    """返回 (ok, recorded)。调用方没给 integrity 就算未校验（ok=True, recorded='unchecked'）。"""
    if not integrity or integrity == "unknown":
        return True, "unchecked"
    we = ((window or {}).get("env") or {}).get("integrity")
    if not we or we == "unknown":
        return True, "unknown"
    return (we == integrity), we


# ---------------------------------------------------------------- 排序

def _plan_for_window(window, zone, integrity, meta):
    layers = (window or {}).get("layers") or {}
    ranked, unranked, missing, demoted = [], [], [], []
    for i, t in enumerate(TIERS):
        layer = layers.get(t) if isinstance(layers, dict) else None
        if not isinstance(layer, dict):
            missing.append((i, t, TIER_BUDGET[t]))
            continue
        budget = layer.get("budget_ms")
        budget = float(budget) if isinstance(budget, (int, float)) and budget > 0 else TIER_BUDGET[t]
        budget_src = "table"
        why = None
        st = layer.get("status")
        if st == "unavailable":
            why = "unavailable"
        elif st not in USABLE_STATUS:
            why = "status_%s" % (st,)
        elif layer.get("locate_only"):
            why = "locate_only"
        elif int(layer.get("wrong_rect") or 0) > 0:
            why = "wrong_rect"
        elif isinstance(layer.get("ok"), int) and layer.get("ok") <= 0:
            why = "no_success"      # 实测 0 次成功（如资源管理器 L1t only-read-3-chars）→ 挪到最后
        if why:
            demoted.append({"tier": t, "why": why})
            continue
        p50 = layer.get("p50_ms")
        if not isinstance(p50, (int, float)):
            unranked.append((i, t, budget))
            continue
        # 有实测 p50 时预算跟 p50 走（×1.8），表里的统一值只当兜底下限，避免把最该走的一层卡死。
        budget = max(TIER_BUDGET[t], round(float(p50) * BUDGET_FACTOR, 1))
        lz = layer.get("target_zone") or "any"
        mismatch = 0
        if zone and zone != "any" and lz not in ("any", zone):
            mismatch = 1
        ranked.append((mismatch, float(p50), i, t, budget))
    ranked.sort(key=lambda x: (x[0], x[1], x[2]))
    # 顺序：L0 恒定第一（缓存活取，命中 4–14ms、未命中 <1ms，排它没有意义）
    #       可排序（p50 升序、zone 不符的排后）→ 可点但无 p50 → 表里没这一层 → 不可信层（挪最后）
    l0_budget = {t: b for _, _, _, t, b in ranked}.get("L0", TIER_BUDGET["L0"])
    order = ([("L0", l0_budget)]
             + [(t, b) for _, _, _, t, b in ranked if t != "L0"]
             + [(t, b) for _, t, b in unranked if t != "L0"]
             + [(t, b) for _, t, b in missing if t != "L0"])
    # 去掉上面的兜底重复，保持恰好 5 层
    seen, out = set(), []
    for t, b in order:
        if t in seen:
            continue
        seen.add(t)
        out.append((t, b))
    for i, t in enumerate(TIERS):
        if t not in seen:
            out.append((t, TIER_BUDGET[t]))

    if meta is not None:
        meta["ranked"] = [{"tier": t, "p50_ms": p, "zone_mismatch": bool(m),
                           "budget_ms": b,
                           "budget_src": ("p50x%.1f" % BUDGET_FACTOR
                                          if isinstance((layers.get(t) or {}).get("p50_ms"), (int, float))
                                          else "table")}
                          for m, p, _, t, b in ranked]
        meta["unranked"] = [t for _, t, _ in unranked]
        meta["demoted"] = demoted
        meta["missing"] = [t for _, t, _ in missing]
        meta["stale"] = [t for t in TIERS
                         if isinstance(layers.get(t), dict)
                         and layers[t].get("status") == "stale"]
    return out


# ---------------------------------------------------------------- 对外

def pick_order(exe, cls, name=None, zone=None, *, integrity=None, enabled=None,
               path=None, meta=None):
    """算 auto 的选层顺序。返回 [(tier, budget_ms), ...]（恰好 5 项）。

    exe: 进程名（可带 .exe）；cls: 窗口类名；name: 查询词（用于 name_hints 推 zone）
    zone: "shallow"/"deep"/"offscreen"/"any"/None（None=按 name_hints 推，推不出=any）
    integrity: "low"/"medium"/"high"/None（None=不比对 env）
    enabled: None=看环境变量 SPINE_REGISTRY；False=整表不读
    path: 注册表路径（默认 工具\\界面反射\\能力注册表.json）
    给 meta 就填回执字段（registry/key/zone/zone_source/ranked/demoted/...）。
    """
    m = meta if meta is not None else {}
    m.update({"registry": "ok", "key": None, "window": None, "zone": zone or "any",
              "zone_source": "arg" if zone else "none", "integrity": integrity or "unchecked",
              "env": "unchecked", "ranked": [], "unranked": [], "demoted": [],
              "missing": [], "stale": []})
    if enabled is None:
        enabled = os.environ.get("SPINE_REGISTRY", "1").strip() != "0"
    if not enabled:
        m["registry"] = "off"
        return _finish([(t, TIER_BUDGET[t]) for t in DEFAULT_ORDER], m)

    path = path or DEFAULT_PATH
    data, status = _load(path)
    m["registry"] = status
    if status != "ok":
        return _finish([(t, TIER_BUDGET[t]) for t in DEFAULT_ORDER], m)

    key, window = _find_window(data, exe, cls)
    if window is None:
        m["registry"] = "no_entry"
        return _finish([(t, TIER_BUDGET[t]) for t in DEFAULT_ORDER], m)
    m["key"], m["window"] = key, window.get("display")

    env_ok, recorded = _env_state(window, integrity)
    m["env"] = ("match" if env_ok and recorded not in ("unchecked", "unknown")
                else ("mismatch:" + str(recorded) if not env_ok else recorded))
    if not env_ok:
        m["registry"] = "env_mismatch"
        return _finish([(t, TIER_BUDGET[t]) for t in DEFAULT_ORDER], m)

    if not zone:
        zone, src = _infer_zone(window, name)
        m["zone"], m["zone_source"] = zone, src

    out = _finish(_plan_for_window(window, zone, integrity, m), m)
    rec = window.get("recommended_order") or []
    m["recommended_order"] = rec
    m["differs_from_recommended"] = bool(rec) and [t for t, _ in out] != [t for t in rec]
    return out


def _finish(order, m):
    """补回执字段：order / budgets / text_in_auto。

    text_in_auto：注册表是否把文本层排到了 UIA 前面。resolve 里 auto 默认不试 L1t
    （今天只有 --by text 才试），只有这个标志为 True 且 SPINE_REGISTRY 开着时才试。
    """
    tiers = [t for t, _ in order]
    m["order"] = tiers
    m["budgets"] = {t: b for t, b in order}
    m["text_in_auto"] = ("L1t" in tiers and "L1" in tiers
                         and tiers.index("L1t") < tiers.index("L1"))
    m["budget_note"] = "预算按该层实测 p50×%.1f（下限=表值）；超出只记 over_budget，不中断、不降级" % BUDGET_FACTOR
    return order


def is_over_budget(budget_ms, elapsed_ms):
    """层跑完要不要记 over_budget。调用方只把它写进回执，**不许**据此降级或改顺序：
    预算不是可信度判据，超时只说明这一层比登记时慢，不代表它会点错。"""
    return bool(budget_ms) and float(elapsed_ms or 0) > float(budget_ms)


def explain(exe, cls, name=None, zone=None, **kw):
    """同 pick_order，但返回 {order, ...回执字段}，给 resolve 回执用。"""
    meta = {}
    order = pick_order(exe, cls, name, zone, meta=meta, **kw)
    meta["order"] = [t for t, _ in order]
    meta["budgets"] = {t: b for t, b in order}
    return meta


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    a = sys.argv[1:]
    exe = a[0] if len(a) > 0 else ""
    cls = a[1] if len(a) > 1 else ""
    nm = a[2] if len(a) > 2 else None
    zn = a[3] if len(a) > 3 else None
    print(json.dumps(explain(exe, cls, nm, zn), ensure_ascii=False, indent=2))
