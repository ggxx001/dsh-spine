# -*- coding: utf-8 -*-
"""钩子在吗.py —— 检查 input_watch 钩子「真的在收事件」，而不只是文件还在刷新。

2026-11-29 教训：只看 mtime 会得到假绿——进程活着、user_idle.json 每秒都在写，
但 any 计数停在 10、real=0，连我注入的点击都不涨。钩子那时已经收不到任何事件，
闸门却把它当成「在线」，于是她打字也不会被拦住。
判据改成两步：① 文件新鲜；② 注入 1px 鼠标移动，any 计数必须增长（因果证据）。

用法: python 钩子在吗.py → {"ok":true,"fresh":true,"flow":true,...}
并写 D:\嘎嘎大鱼\eye-test\hook_selftest.json（闸门.py 按它决定要不要采信钩子，10 分钟有效）
"""
import ctypes, ctypes.wintypes as w, json, os, time

F = r"D:\嘎嘎大鱼\eye-test\user_idle.json"
SELF = r"D:\嘎嘎大鱼\eye-test\hook_selftest.json"
u = ctypes.windll.user32


class _MI(ctypes.Structure):
    _fields_ = [("dx", ctypes.c_long), ("dy", ctypes.c_long), ("mouseData", w.DWORD),
                ("dwFlags", w.DWORD), ("time", w.DWORD), ("dwExtraInfo", ctypes.c_void_p)]


class _IU(ctypes.Structure):
    _fields_ = [("type", w.DWORD), ("mi", _MI)]


def _send_move(dx, dy):
    """SendInput 的相对移动（MOUSEEVENTF_MOVE）——只有它才会进低级钩子。"""
    inp = _IU(type=0)
    inp.mi.dx, inp.mi.dy, inp.mi.dwFlags = dx, dy, 0x0001
    u.SendInput(1, ctypes.byref(inp), ctypes.sizeof(inp))


def _read():
    try:
        return json.load(open(F, encoding="utf-8"))
    except Exception:
        return None


out = {"ok": True, "fresh": False, "flow": False, "file": F}
try:
    age = time.time() - os.path.getmtime(F) if os.path.exists(F) else 9999
    out["age_sec"] = round(age, 2)
    out["fresh"] = age < 5.0
    j0 = _read() or {}
    out.update({k: j0.get(k) for k in ("idleSec", "real", "any", "up")})
    if not os.path.exists(F):
        out["why"] = "user_idle.json 不存在（钩子没起过）"
    elif out["fresh"]:
        before = int(j0.get("any") or 0)
        # 2026-11-29 二次修正：SetCursorPos 不产生低级钩子事件（它不是 SendInput），
        # 用它验会得到「钩子死了」的假结论（钩子本身好好的）。必须用 SendInput 注入。
        _send_move(1, 0)
        _send_move(-1, 0)
        # 写文件是每秒一次：固定 sleep 0.4s 会撞在两次写之间，读到旧值就误判「钩子死了」（2026-11-30 实测一过一不过）。
        # 改成轮询最多 2.2s，看到 any 涨就立刻通过。
        after = before
        _t0 = time.time()
        while time.time() - _t0 < 2.2:
            time.sleep(0.08)
            j1 = _read() or {}
            after = int(j1.get("any") or 0)
            if after > before:
                break
        out["flow"] = after > before
        out["any_before"], out["any_after"] = before, after
        if not out["flow"]:
            out["why"] = ("钩子文件在刷新，但注入后 any 计数没涨（%d→%d）：钩子已收不到桌面事件，"
                          "闸门不能采信它" % (before, after))
except Exception as e:
    out["ok"] = False
    out["why"] = str(e)[:160]

out["ok"] = bool(out.get("fresh") and out.get("flow"))
rec = {"ok": out["ok"], "at": int(time.time() * 1000), "fresh": out.get("fresh"),
       "flow": out.get("flow"), "any_before": out.get("any_before"),
       "any_after": out.get("any_after"), "why": out.get("why", "")}
try:
    os.makedirs(os.path.dirname(SELF), exist_ok=True)
    json.dump(rec, open(SELF, "w", encoding="utf-8"), ensure_ascii=False)
except Exception:
    pass
print(json.dumps(out, ensure_ascii=False))
