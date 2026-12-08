# -*- coding: utf-8 -*-
"""闸门.py —— 唯一让位闸（两个执行层都问它，避免各算各的）
核心问题：GetLastInputInfo 不区分「用户输入」和「我自己注入的输入」（红队 2026-11-20 实测）。
解法：
  1) 每次动作后记下「我最后一次动作的时间」(我上次动作.json)
  2) 判闸时：系统空闲很小，但最后一次输入时间≈我的动作时间 → 判为「是我」，放行
  3) 否则判为她 → 拒绝；API 失败/数据读不到 → fail-closed（拒绝）
用法:
  python 闸门.py check          # rc 0=放行 3=拒绝
  python 闸门.py mark           # 记一次「我刚动过」（动作之后调用）
  python 闸门.py status
"""
import sys, os, json, time, ctypes

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

HERE = os.path.dirname(os.path.abspath(__file__))
MINE = os.path.join(HERE, "我上次动作.json")
_STATE = os.environ.get("SPINE_STATE") or os.path.join(os.environ.get("SPINE_BASE") or r"D:\嘎嘎大鱼", "eye-test")
PERM = os.path.join(_STATE, "perm.json")
MIN_USER_IDLE = 4.0
MINE_TOLERANCE = 0.3          # 最后一次输入时刻与我的动作时刻相差这么多秒内 → 认定是我
                              # （红队 P1：原来 1.2 秒会把她真实的输入也认成我，收到 0.3）

u = ctypes.windll.user32
k = ctypes.windll.kernel32


class LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_ulong)]


def api_ok():
    try:
        return hasattr(u, "GetLastInputInfo")
    except Exception:
        return False


def last_input():
    """返回 (最后一次输入的墙钟时间, 系统空闲秒数)；失败返回 (None, None)"""
    li = LASTINPUTINFO()
    li.cbSize = ctypes.sizeof(li)
    if not u.GetLastInputInfo(ctypes.byref(li)):
        return None, None
    now_tick = k.GetTickCount64()
    idle = max(0.0, (now_tick - li.dwTime) / 1000.0)
    return time.time() - idle, idle


def mine_ts():
    try:
        return float(json.load(open(MINE, encoding="utf-8")).get("at", 0))
    except Exception:
        return 0.0


def mark():
    try:
        json.dump({"at": time.time()}, open(MINE, "w", encoding="utf-8"))
    except Exception:
        pass


def perm_allows():
    """perm.json 不存在 = 老行为（允许）；存在但读不出来 = fail-closed（红队 P2）"""
    if not os.path.exists(PERM):
        return True
    try:
        return json.load(open(PERM, encoding="utf-8")).get("allow") is not False
    except Exception:
        return False


IDLE_FILE = os.path.join(_STATE, "user_idle.json")
SELFTEST_FILE = os.path.join(_STATE, "hook_selftest.json")


def hook_idle(max_age=3.0):
    """优先读低级钩子写的 user_idle.json（input_watch.py，已按 INJECTED 标志过滤掉我自己注入的输入）。
       只有文件够新鲜才采信；否则返回 None，退回时间邻近法。
       2026-11-20：她问「还不会抢操作吗」——时间邻近法有一档弱（mark 后 0.3s 内她的真实输入会被认成我），
       钩子法是按 INJECTED 标志从源头区分的，才是正解。"""
    try:
        if not os.path.exists(IDLE_FILE):
            return None
        if time.time() - os.path.getmtime(IDLE_FILE) > max_age:
            return None
        # 2026-11-29：文件新鲜不等于钩子在收事件（实测进程活着、每秒写文件，any 却一直不涨）。
        # 只有自检（注入 1px 看 any 有没有涨）通过且 10 分钟内做过，才采信钩子。
        try:
            st = json.load(open(SELFTEST_FILE, encoding="utf-8"))
            if not st.get("ok"):
                return None
            if time.time() * 1000 - float(st.get("at", 0)) > 600000:
                return None
        except Exception:
            return None
        j = json.load(open(IDLE_FILE, encoding="utf-8"))
        return float(j.get("idleSec", 99))
    except Exception:
        return None


def check():
    if not perm_allows():
        return 3, "允许操作已关闭"
    hidle = hook_idle()
    if hidle is not None:
        # 钩子在线：它只统计真人输入，我注入的点击不会污染它
        if hidle < MIN_USER_IDLE:
            return 3, "她 %.1f 秒前还在动键鼠（低级钩子判定）" % hidle
        return 0, ""
    if not api_ok():
        return 3, "拿不到 GetLastInputInfo（fail-closed，宁可不做）"
    last_wall, idle = last_input()
    if idle is None:
        return 3, "读不到空闲时间（fail-closed）"
    mine = mine_ts()
    if idle < MIN_USER_IDLE:
        # 最近这次输入是不是我自己发的？
        if mine and last_wall is not None and abs(last_wall - mine) <= MINE_TOLERANCE:
            return 0, "最近一次输入是我自己的动作（%.1f 秒前），放行" % (time.time() - mine)
        return 3, "她 %.1f 秒前还在动键鼠" % idle
    return 0, ""


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "check"
    if cmd == "mark":
        mark()
        print(json.dumps({"ok": True, "marked": True}, ensure_ascii=False)); return 0
    if cmd == "status":
        last_wall, idle = last_input()
        print(json.dumps({"idle_sec": idle, "hook_idle": hook_idle(),
                          "mine_ago": (time.time() - mine_ts()) if mine_ts() else None,
                          "perm": perm_allows(), "source": ("hook" if hook_idle() is not None else "GetLastInputInfo")},
                         ensure_ascii=False)); return 0
    rc, why = check()
    print(json.dumps({"ok": rc == 0, "gate": rc, "why": why}, ensure_ascii=False))
    return rc


if __name__ == "__main__":
    sys.exit(main())
