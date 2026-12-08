# -*- coding: utf-8 -*-
"""脊髓任务提示（2026-11-25.43）：整段任务期间持续心跳，让光标旁一直亮「我在操作」。

为什么另起一个文件：脊髓统/弧/序列/宏 是四个独立进程，各自动作只亮 5 秒（动作_本地._beat），
中间读树/判身份的空档就灭了。她 2026-11-28 要「整段活都亮着」，所以由任务入口显式 begin/end。

约定：
  begin(owner, note)  起一个守护线程，每 0.4 秒写 hud_beat.txt 与 spine_busy.json（until=now+2）
  end()               清 spine_busy.json（until=0），线程停
  hud_cursor.py 读 hud_beat（5 秒新鲜即亮）；dsh-screen-eye 的 chip 读 spine_busy 显示「脊髓正在操作」
失败一律吞掉：提示坏了不许影响动作。"""
import atexit, json, os, subprocess, sys, threading, time

BASE = r"D:\嘎嘎大鱼\eye-test"
BEAT = os.path.join(BASE, "hud_beat.txt")
ON = os.path.join(BASE, "hud_on.txt")
BUSY = os.path.join(BASE, "spine_busy.json")
HUD = os.path.join(BASE, "hud_cursor.py")

_lock = threading.Lock()
_stop = threading.Event()
_th = None
_meta = {}

def _fresh(path, limit):
    try:
        return time.time() - os.path.getmtime(path) < limit
    except Exception:
        return False

def _ensure_hud():
    """hud_cursor 不在就拉起（2 秒内写过 hud_on 算活）。"""
    try:
        if _fresh(ON, 2.0):
            return
        if not os.path.exists(HUD):
            return
        exe = sys.executable
        if exe.lower().endswith("python.exe"):
            exe = exe[:-10] + "pythonw.exe"
        subprocess.Popen([exe, HUD], creationflags=0x08000000)
    except Exception:
        pass

def _write_busy(until):
    try:
        tmp = BUSY + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"owner": _meta.get("owner", ""), "note": _meta.get("note", ""),
                       "start": _meta.get("start", 0), "until": until, "ts": time.time()}, f, ensure_ascii=False)
        os.replace(tmp, BUSY)
    except Exception:
        pass

def _loop():
    last_hud = 0.0
    while not _stop.wait(0.4):
        try:
            with open(BEAT, "w", encoding="utf-8") as f:
                f.write(str(time.time()))
        except Exception:
            pass
        _write_busy(time.time() + 2.0)
        if time.time() - last_hud > 10:
            _ensure_hud()
            last_hud = time.time()

def begin(owner="脊髓", note=""):
    """整段任务开始：从现在到 end() 之间一直亮。可重复调用（只更新 note）。"""
    global _th
    with _lock:
        _meta.update({"owner": str(owner)[:40], "note": str(note)[:80], "start": _meta.get("start") or time.time()})
        _ensure_hud()
        try:
            with open(BEAT, "w", encoding="utf-8") as f:
                f.write(str(time.time()))
        except Exception:
            pass
        _write_busy(time.time() + 2.0)
        if _th and _th.is_alive():
            return
        _stop.clear()
        _th = threading.Thread(target=_loop, name="spine-hud", daemon=True)
        _th.start()
    atexit.register(end)

def end():
    """任务结束：立刻熄（hud_cursor 5 秒后自然消失，busy until=0 让 chip 马上回去）。"""
    global _th
    with _lock:
        try:
            _stop.set()
        except Exception:
            pass
        _th = None
        _meta.clear()
        _write_busy(0)

def busy():
    try:
        with open(BUSY, encoding="utf-8") as f:
            d = json.load(f)
        return bool(d.get("until", 0) > time.time()), d
    except Exception:
        return False, {}
