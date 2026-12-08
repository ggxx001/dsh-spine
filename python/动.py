# -*- coding: utf-8 -*-
"""动.py —— 脊髓的唯一执行层（Python 版）
三道闸都在这里，任何调用方绕不过：
  1) 规则闸：查规则.py（条件反射规则），命中 blocked → 退出码 5
  2) 脊髓锁：脊髓锁.json，15 秒内别的进程在驱动 → 退出码 6
  3) 让位闸：perm.json 允许操作关了，或她 4 秒内动过键鼠 → 退出码 3
用法:
  python 动.py probe | move x y [ms] [human] | click x y [n] | drag x1 y1 x2 y2 [ms]
                | key 名 [mods] | type 文本 | scroll n
"""
import sys, os, json, time, ctypes

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

HERE = os.path.dirname(os.path.abspath(__file__))
GATE_DIR = r"D:\嘎嘎大鱼\eye-test"
PERM = os.path.join(GATE_DIR, "perm.json")
IDLE = os.path.join(GATE_DIR, "user_idle.json")
LOCK = os.path.join(HERE, "脊髓锁.json")
RULES = os.path.join(HERE, "查规则.py")
PY = sys.executable

try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try: ctypes.windll.user32.SetProcessDPIAware()
    except Exception: pass

u = ctypes.windll.user32


class P(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", ctypes.c_long), ("dy", ctypes.c_long), ("mouseData", ctypes.c_ulong),
                ("dwFlags", ctypes.c_ulong), ("time", ctypes.c_ulong), ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong))]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", ctypes.c_ushort), ("wScan", ctypes.c_ushort), ("dwFlags", ctypes.c_ulong),
                ("time", ctypes.c_ulong), ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong))]


class INPUT(ctypes.Structure):
    class _U(ctypes.Union):
        _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]
    _anonymous_ = ("u",)
    _fields_ = [("type", ctypes.c_ulong), ("u", _U)]


VX, VY = u.GetSystemMetrics(76), u.GetSystemMetrics(77)
VW, VH = u.GetSystemMetrics(78) or u.GetSystemMetrics(0), u.GetSystemMetrics(79) or u.GetSystemMetrics(1)


# ---------------- 三道闸 ----------------
def gate_check(action):
    # 规则闸
    if action in ("click", "type"):
        try:
            args = [PY, RULES, "--action", action]
            if action == "click":
                args.append("--no-target")
            import subprocess
            r = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20)
            if r.returncode == 1:
                return 5, "规则拦截：" + ((r.stdout or "").strip()[:160])
        except Exception:
            pass
    # 脊髓锁
    try:
        if os.path.exists(LOCK):
            j = json.load(open(LOCK, encoding="utf-8"))
            if j.get("pid") != os.getpid() and (time.time() - float(j.get("at", 0))) < 15:
                return 6, "另一个进程正在驱动（pid=%s，%.0f 秒前）" % (j.get("pid"), time.time() - float(j.get("at", 0)))
    except Exception:
        pass
    # 让位闸
    try:
        if os.path.exists(PERM):
            j = json.load(open(PERM, encoding="utf-8"))
            if j.get("allow") is False:
                return 3, "允许操作已关闭"
    except Exception:
        pass
    # 让位闸统一问 闸门.py（2026-11-20 红队指出：直接把 GetLastInputInfo 当「她在动」会把
    # 我自己注入的点击也算进去 → 连点两下自锁。闸门.py 用「我上次动作.json」把自家输入排除）
    try:
        import subprocess
        g = subprocess.run([PY, os.path.join(HERE, "闸门.py"), "check"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15)
        if g.returncode != 0:
            why = ""
            try:
                why = json.loads((g.stdout or "{}").strip()).get("why", "")
            except Exception:
                why = (g.stdout or "").strip()[:120]
            return (g.returncode or 3), ("让位闸：" + why)
    except Exception as e:
        return 3, "闸门.py 调用失败（fail-closed）：" + str(e)[:80]
    return 0, ""


def lock_take():
    try:
        json.dump({"pid": os.getpid(), "at": time.time()}, open(LOCK, "w", encoding="utf-8"))
    except Exception:
        pass


def lock_release():
    try:
        j = json.load(open(LOCK, encoding="utf-8"))
        if j.get("pid") == os.getpid():
            os.remove(LOCK)
    except Exception:
        pass


# ---------------- 动作 ----------------
def pos():
    p = P(); u.GetCursorPos(ctypes.byref(p)); return (p.x, p.y)


def move(x, y):
    ok = u.SetCursorPos(int(x), int(y))
    if not ok:
        nx = int((x - VX) * 65535 / max(1, VW - 1)); ny = int((y - VY) * 65535 / max(1, VH - 1))
        u.mouse_event(0x0001 | 0x8000, nx, ny, 0, 0)
    return ok


def move_path(x, y, ms=300, human=True):
    x0, y0 = pos()
    steps = max(1, min(200, ms // 8))
    import random
    for i in range(1, steps + 1):
        t = i / steps
        e = 3 * t * t - 2 * t * t * t
        px = int(x0 + (x - x0) * e); py = int(y0 + (y - y0) * e)
        if human:
            px += random.randint(-1, 1); py += random.randint(-1, 1)
        u.SetCursorPos(px, py)
        time.sleep(ms / steps / 1000.0)
    u.SetCursorPos(int(x), int(y))     # 落点精确，不抖
    return True


def click(x=None, y=None, n=1):
    if x is not None:
        u.SetCursorPos(int(x), int(y)); time.sleep(0.03)
    for i in range(n):
        u.mouse_event(0x0002, 0, 0, 0, 0); time.sleep(0.018)
        u.mouse_event(0x0004, 0, 0, 0, 0)
        if i + 1 < n: time.sleep(0.07)


def drag(x1, y1, x2, y2, ms=400):
    u.SetCursorPos(int(x1), int(y1)); time.sleep(0.06)
    u.mouse_event(0x0002, 0, 0, 0, 0); time.sleep(0.06)
    move_path(x2, y2, ms, True); time.sleep(0.12)
    u.mouse_event(0x0004, 0, 0, 0, 0)


VK = {"return": 0x0D, "enter": 0x0D, "esc": 0x1B, "tab": 0x09, "space": 0x20, "backspace": 0x08,
      "delete": 0x2E, "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27, "home": 0x24,
      "end": 0x23, "pageup": 0x21, "pagedown": 0x22}
for i in range(1, 13): VK["f%d" % i] = 0x6F + i


def key(name, mods=""):
    vk = VK.get(name.lower())
    if vk is None and len(name) == 1: vk = ord(name.upper())
    if vk is None: raise SystemExit("unknown key: " + name)
    held = [code for m, code in (("ctrl", 0x11), ("alt", 0x12), ("shift", 0x10), ("win", 0x5B)) if m in mods.lower()]
    for h in held: u.keybd_event(h, 0, 0, 0)
    u.keybd_event(vk, 0, 0, 0); time.sleep(0.02); u.keybd_event(vk, 0, 2, 0)
    for h in reversed(held): u.keybd_event(h, 0, 2, 0)


def type_text(text):
    for ch in text:
        code = ord(ch)
        arr = (INPUT * 2)()
        arr[0].type = 1; arr[0].ki = KEYBDINPUT(0, code, 0x0004, 0, None)
        arr[1].type = 1; arr[1].ki = KEYBDINPUT(0, code, 0x0004 | 0x0002, 0, None)
        u.SendInput(2, ctypes.byref(arr), ctypes.sizeof(INPUT))
        time.sleep(0.002)


def dpi_state():
    """真查 DPI 感知级别，而不是用「屏幕够宽」当代理指标（2026-11-20 验收员指出后改）
       返回 (级别数字, 名称)；0=unaware 1=system 2=per-monitor"""
    try:
        ctx = u.GetThreadDpiAwarenessContext()
        lvl = u.GetAwarenessFromDpiAwarenessContext(ctx)
        names = {0: "unaware", 1: "system", 2: "permonitor", 3: "permonitor_v2"}
        return int(lvl), names.get(int(lvl), "unknown")
    except Exception:
        return -1, "api_unavailable"


def probe():
    hwnd = u.GetForegroundWindow()
    buf = ctypes.create_unicode_buffer(512)
    u.GetWindowTextW(hwnd, buf, 512)
    lvl, name = dpi_state()
    return {"fg": hwnd, "title": buf.value, "x": pos()[0], "y": pos()[1],
            "vw": VW, "vh": VH, "dpi_aware": lvl >= 1, "dpi_awareness": lvl, "dpi_awareness_name": name}


def main():
    a = sys.argv[1:]
    if not a:
        print(json.dumps(probe(), ensure_ascii=False)); return 0
    cmd = a[0]
    if cmd == "probe":
        print(json.dumps(probe(), ensure_ascii=False)); return 0
    # 其余都是会动界面的，先过闸、再拿锁
    gate_action = "type" if cmd in ("key", "type") else "click"
    rc, why = gate_check(gate_action)
    if rc:
        print(json.dumps({"ok": False, "gate": rc, "why": why}, ensure_ascii=False)); return rc
    lock_take()
    try:
        if cmd == "move":
            x, y = int(a[1]), int(a[2]); ms = int(a[3]) if len(a) > 3 else 0
            human = len(a) > 4 and a[4] == "human"
            move_path(x, y, ms, human) if ms else move(x, y)
            print(json.dumps({"ok": True, "x": x, "y": y}, ensure_ascii=False))
        elif cmd == "click":
            x, y = int(a[1]), int(a[2]); n = int(a[3]) if len(a) > 3 else 1
            click(x, y, n); print(json.dumps({"ok": True, "x": x, "y": y, "n": n}, ensure_ascii=False))
        elif cmd == "drag":
            drag(int(a[1]), int(a[2]), int(a[3]), int(a[4]), int(a[5]) if len(a) > 5 else 400)
            print(json.dumps({"ok": True}, ensure_ascii=False))
        elif cmd == "key":
            key(a[1], a[2] if len(a) > 2 else ""); print(json.dumps({"ok": True}, ensure_ascii=False))
        elif cmd == "type":
            type_text(a[1]); print(json.dumps({"ok": True, "len": len(a[1])}, ensure_ascii=False))
        elif cmd == "scroll":
            u.mouse_event(0x0800, 0, 0, int(a[1]) * 120, 0); print(json.dumps({"ok": True}, ensure_ascii=False))
        else:
            print(json.dumps({"ok": False, "err": "unknown cmd"}, ensure_ascii=False)); return 2
    finally:
        lock_release()
        try:
            import subprocess as _sp
            _sp.run([PY, os.path.join(HERE, "闸门.py"), "mark"], capture_output=True, timeout=10)
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
