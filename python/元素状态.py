# -*- coding: utf-8 -*-
"""元素状态读取（28.24）：点前点后读控件自己的状态（选中/展开/值/可用），不只靠像素。
只读，不点。给 click 的「状态优先」判据用。"""
import time


def _uia_safe():
    try:
        import uiautomation as auto
        return auto
    except Exception as e:
        return None


def find_control(hwnd, name, max_nodes=400, budget_ms=1500):
    """在窗口 hwnd 里按名字找第一个控件，返回 (control, why)。
    预算内找不到就返回 (None, "没找到/超预算")。只读。"""
    auto = _uia_safe()
    if auto is None:
        return None, "uiautomation 不可用"
    if not hwnd or not name:
        return None, "缺 hwnd 或 name"
    t0 = time.time()
    budget = max(0.2, budget_ms / 1000.0)
    try:
        root = auto.ControlFromHandle(int(hwnd))
    except Exception as e:
        return None, "拿不到窗口控件：%s" % e
    if not root:
        return None, "窗口没有可访问的控件树"
    stack = [(root, 0)]
    seen = 0
    while stack:
        c, d = stack.pop()
        if time.time() - t0 > budget or seen > max_nodes:
            return None, "超预算（看过 %d 个）" % seen
        seen += 1
        try:
            if (c.Name or "").strip() == name.strip():
                return c, "ok"
        except Exception:
            pass
        if d >= 8:
            continue
        try:
            for ch in c.GetChildren():
                stack.append((ch, d + 1))
        except Exception:
            continue
    return None, "没找到「%s」" % name


def state_of(ctrl):
    """控件状态快照：可用/可见/选中/展开/开关/值/框。读不到的字段就不写（不编）。"""
    st = {}
    if ctrl is None:
        return st
    try:
        r = ctrl.BoundingRectangle
        st["rect"] = [r.left, r.top, r.right - r.left, r.bottom - r.top] if r else None
    except Exception:
        pass
    for key, fn in (("enabled", lambda: bool(ctrl.IsEnabled)),
                    ("focusable", lambda: bool(ctrl.IsKeyboardFocusable))):
        try:
            st[key] = fn()
        except Exception:
            pass
    for key, getter in (
        ("toggle", lambda: ctrl.GetTogglePattern().ToggleState),
        ("expand", lambda: ctrl.GetExpandCollapsePattern().ExpandCollapseState),
        ("selected", lambda: ctrl.GetSelectionItemPattern().IsSelected),
        ("value", lambda: ctrl.GetValuePattern().Value),
        ("checked", lambda: ctrl.GetCheckBoxPattern().ToggleState),
    ):
        try:
            v = getter()
            if hasattr(v, "name"):
                v = v.name
            st[key] = (str(v)[:60] if v is not None else None)
        except Exception:
            pass
    return st


def diff(before, after):
    """只报「值真的变了」的字段；两边都缺的字段不报。"""
    out = {}
    for k in set(before) | set(after):
        b, a = before.get(k), after.get(k)
        if b == a:
            continue
        if b is None and a is None:
            continue
        if k == "rect":
            # 框挪一点点（<6px）不算状态变化
            try:
                if max(abs(a[i] - b[i]) for i in range(4)) < 6:
                    continue
            except Exception:
                pass
        out[k] = {"before": b, "after": a}
    return out

def match_expect(snap, expect):
    """快照是否满足期望子集：返回 (bool, 不符合项)。
    只比期望里写了的字段；状态里读不到的字段算不符合（读不到就不能说成立）。"""
    if not expect:
        return True, {}
    if not snap:
        return False, {"_": (None, expect)}
    bad = {}
    for k, v in expect.items():
        got = snap.get(k)
        if str(got) != str(v):
            bad[k] = {"got": got, "want": v}
    return (not bad), bad


def observe(state_fn, act_fn, settle=0.15, sleep=__import__('time').sleep):
    """点一次、看控件状态变没变。state_fn 在动作前后各调一次；act_fn 是真正的点击。
    返回 {before, after, fields, changed}；任一次读不到就 changed=None（不下结论）。"""
    before = state_fn()
    act_fn()
    sleep(settle)
    after = state_fn()
    if not before or not after:
        return {"before": before, "after": after, "fields": [], "changed": None,
                "why": "读不到控件状态，不下结论"}
    fields = diff(before, after)
    keys = [f for f in fields if f != "rect"]
    return {"before": before, "after": after, "fields": fields,
            "changed": bool(keys) or ("rect" in fields),
            "keys": keys}
