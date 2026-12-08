# -*- coding: utf-8 -*-
r"""突发阻挡.py —— 动手前问一次「现在还能不能动」，挡住就按类别处置或停链。

六类（策略见 交接\脊髓-突发阻挡应对-策略.md）：
  secured_desktop  当前不是普通桌面（UAC/锁屏）           → 停，等人
  unknown_dialog   未知 #32770，只有一个肯定按钮           → ENTER（默认焦点在确定）关掉，再验
  whitelist_dialog 标题在 弹窗白名单.json 里（另存为/打开）→ ESC 取消，再验
  app_confirm      应用自己的确认框（保存/覆盖/登录过期…） → 绝不自动点，停链报人
  hung             目标窗口无响应                          → 等 hang_wait 秒轮询，仍无响应停链
  occluded         目标被别的窗口盖住 / 最小化             → 置前一次，仍被盖就停链
  focus_lost       置前之后前台仍不是目标                  → 再置前一次，仍不是就停链

用法:
  python 突发阻挡.py probe [--target 计算器] [--point 100,200]
  python 突发阻挡.py clear [--target 计算器] [--point 100,200] [--no-focus]
                          [--hang-wait 8] [--irreversible] [--dry] [--json]
退出码: 0=可以动 3=必须停 2=参数/环境错误
留痕: D:\嘎嘎大鱼\训练\ui-detect\突发阻挡.jsonl（phase=popup_handled/hung/occluded/focus_lost…）
"""
import sys, os, json, time, ctypes, ctypes.wintypes as wt

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = r"D:\嘎嘎大鱼"
OUT = os.path.join(BASE, "训练", "ui-detect", "突发阻挡.jsonl")
WL = os.path.join(HERE, "弹窗白名单.json")
DEFAULT_ALLOW = ["另存为", "打开", "选择文件", "Save As", "Open"]

u = ctypes.windll.user32
k32 = ctypes.windll.kernel32
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        u.SetProcessDPIAware()
    except Exception:
        pass

WM_NULL = 0x0000
WM_COMMAND = 0x0111
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_CLOSE = 0x0010
VK_RETURN = 0x0D
VK_ESCAPE = 0x1B
SW_RESTORE = 9
GA_ROOT = 2
SMTO_ABORTIFHUNG = 0x0002
SMTO_BLOCK = 0x0001
IDOK = 1

# 判定「应用自己的确认框」：按钮里同时有肯定与否定，或标题带这些词。
# 依据：这种框点错会丢她的文件 / 顶掉登录态，代价不可逆，一律交给人。
CONFIRM_TITLE_HINTS = ("保存", "覆盖", "是否", "确认", "登录", "过期", "续期", "更新", "重启",
                       "删除", "卸载", "退出", "Save", "Overwrite", "Login", "Expired", "Delete")
AFFIRM_BUTTONS = ("确定", "确定(O)", "是", "保存", "覆盖", "继续", "登录", "OK", "Yes", "Save", "Continue")
CANCEL_BUTTONS = ("取消", "否", "不保存", "放弃", "关闭", "Cancel", "No", "Don't Save", "Close")

# 崩溃报告（P1：停手报人）。标题形态见 Win11 应用崩溃对话框。
CRASH_HINTS = ("已停止工作", "停止工作", "崩溃", "Crash", "Application Error", "无响应报告",
               "not responding", "程序无响应")

# 处理优先级（captain m01160 / 她 2026-11-24）：同一时刻命中多条时取最小号。
#   0 停手报人（绝不自动）：安全桌面 / UAC / 锁屏、证书警告、系统更新重启
#   1 停手报人：不可逆确认（删除/覆盖/支付/发布/账号授权）、应用崩溃报告、不可逆动作前任何框
#   2 自动关一次（ESC → 关按钮 → 再验），关不掉停手：白名单弹窗、未知模态框、升级/试用提示
#   3 自动处置一次，第二次仍不成停手：焦点被抢、遮挡、最小化
#   4 等上限再停手：卡顿/加载慢（默认 15s，弧里可单独给 --hang-wait）
#   5 只记录继续：后台 #32770、单次 grab_failed
PRIORITY = {
    "secured_desktop": 0,
    "app_confirm": 1, "crash_report": 1,
    "whitelist_dialog": 2, "unknown_dialog": 2,
    "occluded": 3, "minimized": 3, "fg_stolen": 3,
    "slow": 4, "hung_recovered": 4,
    "bg_dialog": 5, "grab_failed": 5,
    # 处置成功的那些 phase 也要有级号（否则落盘是 -1，统计时看不出它属于哪一级）
    "popup_handled": 2, "occluded_recovered": 3, "focus_recovered": 3,
}


def _rect(h):
    r = wt.RECT()
    u.GetWindowRect(h, ctypes.byref(r))
    return [int(r.left), int(r.top), int(r.right), int(r.bottom)]


def _text(h):
    n = u.GetWindowTextLengthW(h)
    if n <= 0:
        return ""
    b = ctypes.create_unicode_buffer(n + 1)
    u.GetWindowTextW(h, b, n + 1)
    return b.value


def _cls(h):
    b = ctypes.create_unicode_buffer(128)
    u.GetClassNameW(h, b, 128)
    return b.value


def _pid(h):
    p = wt.DWORD()
    u.GetWindowThreadProcessId(h, ctypes.byref(p))
    return int(p.value)


def _root(h):
    return u.GetAncestor(h, GA_ROOT) or h


def _onscreen(h):
    l, t, r, b = _rect(h)
    vx, vy = u.GetSystemMetrics(76), u.GetSystemMetrics(77)
    vw, vh = u.GetSystemMetrics(78), u.GetSystemMetrics(79)
    if r <= l or b <= t:
        return False
    if l > vx + vw or t > vy + vh or r < vx - 2000 or b < vy - 2000:
        return False
    return True


def _buttons(h):
    """对话框上的按钮文字（用来区分「只有确定」与「是/否」「保存/不保存」）。"""
    out = []
    EP = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

    def cb(c, l):
        try:
            if _cls(c) == "Button" and u.IsWindowVisible(c):
                t = _text(c).strip()
                if t:
                    out.append(t)
        except Exception:
            pass
        return True
    u.EnumChildWindows(h, EP(cb), 0)
    return out


def input_desktop_name():
    h = u.OpenInputDesktop(0, False, 0x0001)
    if not h:
        return None
    buf = ctypes.create_unicode_buffer(256)
    n = wt.DWORD()
    ok = u.GetUserObjectInformationW(h, 2, buf, ctypes.sizeof(buf), ctypes.byref(n))
    u.CloseDesktop(h)
    return buf.value if ok else None


def proc_name(pid):
    """进程 exe 名（小写比较用）。UAC 的 consent.exe 只在安全桌面上，桌名有时读不到。"""
    try:
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x1000, False, int(pid or 0))   # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return ""
        buf = ctypes.create_unicode_buffer(1024)
        n = wt.DWORD(1024)
        ok = k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n))
        k.CloseHandle(h)
        return os.path.basename(buf.value) if ok else ""
    except Exception:
        return ""


def allow_list():
    try:
        with open(WL, encoding="utf-8") as f:
            return list(json.load(f).get("allow", []))
    except Exception:
        return DEFAULT_ALLOW


def is_whitelisted(title, allow=None):
    allow = allow_list() if allow is None else allow
    t = (title or "").lower()
    return any(a and a.lower() in t for a in allow)


def find_target(title=None, hwnd=0):
    if hwnd:
        return int(hwnd)
    if not title:
        return 0
    hit = {"h": 0}
    EP = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

    def cb(h, l):
        if hit["h"]:
            return True
        if not u.IsWindowVisible(h):
            return True
        t = _text(h)
        if t and title.lower() in t.lower() and _onscreen(h):
            hit["h"] = int(h)
        return True
    u.EnumWindows(EP(cb), 0)
    return hit["h"]


def enum_dialogs():
    out = []
    EP = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

    def cb(h, l):
        try:
            if u.IsWindowVisible(h) and _cls(h) == "#32770" and _onscreen(h):
                out.append({"hwnd": int(h), "title": _text(h), "cls": "#32770",
                            "pid": _pid(h), "rect": _rect(h), "buttons": _buttons(h)})
        except Exception:
            pass
        return True
    u.EnumWindows(EP(cb), 0)
    return out


def dialog_blocking(d, point=None, target=0):
    fg = u.GetForegroundWindow()
    if d["hwnd"] == fg:
        return True
    owner = u.GetWindow(d["hwnd"], 4)
    if owner and _root(owner) == _root(fg):
        return True
    if fg and _pid(fg) == d["pid"]:
        return True
    if target and _pid(target) == d["pid"]:
        return True
    if point:
        x, y = point
        l, t, r, b = d["rect"]
        if l <= x <= r and t <= y <= b:
            return True
    return False


def classify(d):
    title = d.get("title") or ""
    if any(k.lower() in title.lower() for k in CRASH_HINTS):
        return "crash_report"      # P1：崩溃报告不点
    if is_whitelisted(title):
        return "whitelist_dialog"
    btns = d.get("buttons") or []
    has_affirm = any(any(a.lower() in b.lower() for a in AFFIRM_BUTTONS) for b in btns)
    has_cancel = any(any(c.lower() in b.lower() for c in CANCEL_BUTTONS) for b in btns)
    if any(k.lower() in title.lower() for k in CONFIRM_TITLE_HINTS):
        return "app_confirm"
    if has_affirm and has_cancel:
        # 带「是/否」「保存/不保存」的选择题：不知道她想要哪个，不猜
        return "app_confirm"
    if len(btns) <= 1 or (has_affirm and not has_cancel):
        return "unknown_dialog"
    # 有取消但没有肯定按钮 / 按钮完全看不懂：也不敢按
    return "app_confirm"


def hung(h, ms=300):
    """IsHungAppWindow 或 WM_NULL 300ms 超时；任一成立即视为无响应。"""
    if not h:
        return False
    try:
        if u.IsHungAppWindow(h):
            return True
    except Exception:
        pass
    r = ctypes.c_ulong()
    rc = u.SendMessageTimeoutW(h, WM_NULL, 0, 0, SMTO_ABORTIFHUNG | SMTO_BLOCK, int(ms), ctypes.byref(r))
    return rc == 0


def activate(h):
    """置前一次：SetForegroundWindow + AttachThreadInput 兜底，返回是否成功。"""
    if not h:
        return False
    try:
        if u.IsIconic(h):
            u.ShowWindow(h, SW_RESTORE)
            time.sleep(0.25)
        u.SetForegroundWindow(h)
        time.sleep(0.15)
        if _root(u.GetForegroundWindow()) == _root(h):
            return True
        fg = u.GetForegroundWindow()
        tid_fg = u.GetWindowThreadProcessId(fg, None)
        tid_t = u.GetWindowThreadProcessId(h, None)
        cur = k32.GetCurrentThreadId()
        u.AttachThreadInput(cur, tid_fg, True)
        u.AttachThreadInput(cur, tid_t, True)
        u.SetForegroundWindow(h)
        u.BringWindowToTop(h)
        u.AttachThreadInput(cur, tid_t, False)
        u.AttachThreadInput(cur, tid_fg, False)
        time.sleep(0.2)
        return _root(u.GetForegroundWindow()) == _root(h)
    except Exception:
        return False


def send_key(h, vk):
    try:
        u.PostMessageW(h, WM_KEYDOWN, vk, 0)
        time.sleep(0.05)
        u.PostMessageW(h, WM_KEYUP, vk, 0)
        return True
    except Exception:
        return False


def close_dialog(h):
    try:
        u.PostMessageW(h, WM_CLOSE, 0, 0)
        return True
    except Exception:
        return False


def alive(h):
    try:
        return bool(u.IsWindow(h)) and bool(u.IsWindowVisible(h))
    except Exception:
        return False


def handle_dialog(d, dry=False, irreversible=False):
    """按类别处置一个对话框；返回 (ok, action, note, phase)。"""
    kind = classify(d)
    if irreversible:
        return False, "stop", "不可逆动作前遇到 %s，不自动点（%s）" % (kind, d.get("title", "")[:30]), "popup_blocked"
    if kind == "crash_report":
        # P1：崩溃报告上的按钮可能是「发送报告/重启程序」，都不该替她按
        return False, "stop", "应用崩溃报告「%s」按钮=%s，交给人（P1）" % ((d.get("title") or "")[:30], d.get("buttons")), "app_confirm"
    if kind == "app_confirm":
        return False, "stop", "应用确认框「%s」按钮=%s，交给人（P1）" % ((d.get("title") or "")[:30], d.get("buttons")), "app_confirm"
    if dry:
        act = "ESC" if kind == "whitelist_dialog" else "ESC→WM_CLOSE"
        return True, "dry:" + act, "dry：本来会 %s 关掉「%s」" % (act, (d.get("title") or "")[:30]), "popup_handled"
    if kind == "whitelist_dialog":
        send_key(d["hwnd"], VK_ESCAPE)
        time.sleep(0.25)
        if not alive(d["hwnd"]):
            return True, "ESC", "白名单弹窗「%s」已 ESC 取消" % (d.get("title") or "")[:30], "popup_handled"
        close_dialog(d["hwnd"])
        time.sleep(0.25)
        if not alive(d["hwnd"]):
            return True, "WM_CLOSE", "白名单弹窗「%s」ESC 无效，已 WM_CLOSE" % (d.get("title") or "")[:30], "popup_handled"
        return False, "ESC", "白名单弹窗「%s」ESC/WM_CLOSE 都没关掉" % (d.get("title") or "")[:30], "unknown_dialog"
    # unknown_dialog（P2）：先 ESC（取消语义最安全），再 WM_CLOSE；都不成停手。
    # 2026-11-24 改：原来按 ENTER。升级/试用提示的默认按钮常是「立即升级/继续试用」，
    # ENTER 等于替她做了选择；ESC/WM_CLOSE 最坏只是没关掉，由 P2 停手报人。
    send_key(d["hwnd"], VK_ESCAPE)
    time.sleep(0.25)
    if not alive(d["hwnd"]):
        return True, "ESC", "未知提示框「%s」已 ESC 关闭（P2）" % (d.get("title") or "")[:30], "popup_handled"
    close_dialog(d["hwnd"])
    time.sleep(0.25)
    if not alive(d["hwnd"]):
        return True, "WM_CLOSE", "未知提示框「%s」ESC 无效，已 WM_CLOSE（P2）" % (d.get("title") or "")[:30], "popup_handled"
    return False, "ESC", "未知提示框「%s」ESC/WM_CLOSE 都没关掉，停手（P2）" % (d.get("title") or "")[:30], "unknown_dialog"


def ensure_clear(target_title=None, point=None, need_focus=True, hang_wait=15.0,
                 irreversible=False, dry=False, target_hwnd=0):
    """总入口：检测 → 分类 → 处置 → 记录。返回 dict（ok/phase/actions/blockers/target）。"""
    t0 = time.time()
    actions = []
    blockers = []
    phase = ""
    ok = True

    # 0) 安全桌面：UAC/锁屏。两条判据都用上——桌名可能读不到，consent.exe 也可能先起
    #    （2026-11-09 剪映首次联网触发防火墙授权，坐标对也点不动：UIPI 挡 SendInput）
    desk = input_desktop_name()
    _fg = u.GetForegroundWindow()
    fgp = proc_name(_pid(_fg) if _fg else 0).lower()
    if (desk and desk.lower() != "default") or fgp in ("consent.exe", "useraccountcontrol.exe"):
        return {"ok": False, "phase": "secured_desktop", "priority": 0, "actions": ["stop（原地报人，禁止自动点）"],
                "blockers": [{"kind": "secured_desktop", "desktop": desk, "fg_proc": fgp,
                              "why": "UIPI 挡 SendInput，坐标对也点不动（2026-11-09 防火墙授权）"}],
                "target": target_title, "ms": int((time.time() - t0) * 1000)}

    th = find_target(target_title, target_hwnd)
    target = {"hwnd": th, "title": _text(th) if th else "", "pid": _pid(th) if th else 0}

    # 1) 无响应：先等，别在她软件忙的时候硬点
    if th and hung(th):
        blockers.append({"kind": "hung", "hwnd": th, "title": target["title"]})
        deadline = time.time() + max(0.0, float(hang_wait))
        while time.time() < deadline and hung(th):
            time.sleep(0.5)
        if hung(th):
            return {"ok": False, "phase": "slow", "priority": PRIORITY["slow"], "actions": ["wait %.1fs 仍未醒 → 停手（P4）" % hang_wait],
                    "blockers": blockers, "target": target, "ms": int((time.time() - t0) * 1000)}
        actions.append("等 %.1fs 后恢复" % hang_wait)
        phase = "hung_recovered"

    # 2) 对话框
    #    阻断的按六类处置；后台的（不挡落点、不是前台/同进程）不处置，但要留痕——
    #    否则事后查不到「谁的框把焦点拿走了」（2026-11-24 captain：SAI2 的错误框就是这种）
    dialogs = enum_dialogs()
    blocking, background = [], []
    for d in dialogs:
        (blocking if dialog_blocking(d, point, th) else background).append(d)
    if background:
        blockers.extend({"kind": "bg_dialog", "hwnd": d["hwnd"], "title": d["title"],
                         "cls": d["cls"], "pid": d["pid"]} for d in background)
        actions.append("后台对话框 %d 个（不阻断，只记录）：%s" %
                       (len(background), "；".join("%s(pid %s)" % (d["title"] or "?", d["pid"]) for d in background)))
        if not phase:
            phase = "bg_dialog"
    for d in blocking:
        kind = classify(d)
        blockers.append({"kind": kind, "hwnd": d["hwnd"], "title": d["title"],
                         "cls": d["cls"], "pid": d["pid"], "buttons": d["buttons"]})
        ok2, act, note, ph = handle_dialog(d, dry=dry, irreversible=irreversible)
        actions.append("%s %s：%s" % (ph, act, note))
        if ph == "popup_handled":
            phase = "popup_handled"
        if not ok2:
            ok = False
            phase = ph
            break
    if not ok:
        return {"ok": False, "phase": phase, "priority": PRIORITY.get(phase, -1),
                "actions": actions, "blockers": blockers,
                "target": target, "ms": int((time.time() - t0) * 1000)}

    if not th:
        return {"ok": True, "phase": phase, "priority": PRIORITY.get(phase, -1),
                "actions": actions, "blockers": blockers,
                "target": target, "ms": int((time.time() - t0) * 1000)}

    # 3) 最小化 / 被盖住：先置前一次，再问「这个坐标上最前面的是不是目标」
    minimized = bool(u.IsIconic(th))
    covered = False
    if point:
        x, y = point

        class POINT(ctypes.Structure):
            _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]
        hit = u.WindowFromPoint(POINT(int(x), int(y)))
        covered = bool(hit) and _root(hit) != _root(th)
    if minimized or covered:
        blockers.append({"kind": "occluded", "hwnd": th, "title": target["title"],
                         "minimized": minimized, "covered": covered})
        if dry:
            actions.append("dry：本来会还原/置前一次")
        else:
            activate(th)
            time.sleep(0.2)
        still_min = bool(u.IsIconic(th))
        still_cov = False
        if point:
            class POINT2(ctypes.Structure):
                _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]
            hit2 = u.WindowFromPoint(POINT2(int(x), int(y)))
            still_cov = bool(hit2) and _root(hit2) != _root(th)
        if still_min or still_cov:
            return {"ok": False, "phase": "occluded", "priority": PRIORITY["occluded"],
                    "actions": actions + ["置前后仍 minimized=%s covered=%s（P3 只自动一次）" % (still_min, still_cov)],
                    "blockers": blockers, "target": target, "ms": int((time.time() - t0) * 1000)}
        actions.append("置前一次成功（minimized=%s covered=%s → 清）" % (minimized, covered))
        phase = "occluded_recovered"

    # 4) 焦点：只有需要前台输入的步骤才要求
    if need_focus and not dry:
        fg = u.GetForegroundWindow()
        if _root(fg) != _root(th):
            blockers.append({"kind": "fg_stolen", "hwnd": th, "fg": int(fg),
                             "fg_title": _text(fg), "title": target["title"]})
            if activate(th):
                actions.append("置前找回焦点（P3 自动一次）")
                phase = "focus_recovered"
            else:
                return {"ok": False, "phase": "fg_stolen", "priority": PRIORITY["fg_stolen"],
                        "actions": actions + ["置前一次失败 → 停手（P3）"],
                        "blockers": blockers, "target": target, "ms": int((time.time() - t0) * 1000)}

    return {"ok": True, "phase": phase, "priority": PRIORITY.get(phase, -1),
            "actions": actions, "blockers": blockers,
            "target": target, "ms": int((time.time() - t0) * 1000)}


def grab_with_retry(fn, fallback=None, retries=1, tag=""):
    """截图包一层：失败重试 retries 次 → 再降级 fallback → 仍失败记 phase=grab_failed。
    返回 (img, info)；info.ok=False 时 img 为 None，调用方必须停手，不许拿 None 当「没变化」。
    2026-11-24 captain：重负载下 icons 出现过 OSError('screen grab failed')，不能静默。"""
    attempts = 0
    errs = []
    for i in range(max(0, int(retries)) + 1):
        attempts += 1
        try:
            return fn(), {"ok": True, "attempts": attempts, "degraded": i > 0, "tag": tag}
        except Exception as e:
            errs.append(repr(e)[:160])
    if fallback is not None:
        attempts += 1
        try:
            return fallback(), {"ok": True, "attempts": attempts, "degraded": True,
                                "fallback": True, "errors": errs, "tag": tag}
        except Exception as e:
            errs.append("fallback:" + repr(e)[:140])
    res = {"ok": False, "phase": "grab_failed", "actions": ["retry %d 次 + 降级都失败" % retries],
           "blockers": [{"kind": "grab_failed", "errors": errs}], "target": {}, "tag": tag,
           "ms": None}
    res["record"] = record(res)
    return None, res

def record(res, target_title=None, point=None, irreversible=False, dry=False):
    """留痕：phase 非空就落一条，不许静默吞掉。"""
    if not res.get("phase"):
        return ""
    try:
        os.makedirs(os.path.dirname(OUT), exist_ok=True)
        rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S+08:00"),
               "kind": "blocker", "phase": res.get("phase"), "ok": bool(res.get("ok")),
               "target": (target_title or (res.get("target") or {}).get("title") or "")[:80],
               "point": point, "irreversible": bool(irreversible), "dry": bool(dry),
               "priority": res.get("priority", PRIORITY.get(res.get("phase"), -1)),
               "actions": res.get("actions"), "blockers": res.get("blockers"),
               "ms": res.get("ms"), "pid": os.getpid()}
        with open(OUT, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        return OUT
    except Exception:
        return ""


def main(argv):
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    verb = argv[0]
    target = None
    point = None
    need_focus = True
    hang_wait = 15.0
    irreversible = False
    dry = False
    as_json = False
    i = 1
    while i < len(argv):
        a = argv[i]
        if a == "--target" and i + 1 < len(argv):
            target = argv[i + 1]; i += 2
        elif a == "--point" and i + 1 < len(argv):
            try:
                x, y = argv[i + 1].split(",")[:2]
                point = (int(float(x)), int(float(y)))
            except Exception:
                print(json.dumps({"ok": False, "error": "point 格式应为 x,y"}, ensure_ascii=False)); return 2
            i += 2
        elif a == "--hang-wait" and i + 1 < len(argv):
            hang_wait = float(argv[i + 1]); i += 2
        elif a == "--no-focus":
            need_focus = False; i += 1
        elif a == "--irreversible":
            irreversible = True; i += 1
        elif a == "--dry":
            dry = True; i += 1
        elif a == "--json":
            as_json = True; i += 1
        else:
            print(json.dumps({"ok": False, "error": "未知参数 " + a}, ensure_ascii=False)); return 2

    if verb == "probe":
        dialogs = enum_dialogs()
        th = find_target(target)
        _blk = [d for d in dialogs if dialog_blocking(d, None, th)]
        _bg = [d for d in dialogs if d not in _blk]
        out = {"ok": True, "target": {"hwnd": th, "title": _text(th) if th else ""},
               "dialogs": dialogs, "blocking": [d["hwnd"] for d in _blk],
               "background": [{"hwnd": d["hwnd"], "title": d["title"], "pid": d["pid"]} for d in _bg],
               "hung": bool(th) and hung(th),
               "minimized": bool(th) and bool(u.IsIconic(th)),
               "fg": {"hwnd": int(u.GetForegroundWindow()), "title": _text(u.GetForegroundWindow())},
               "whitelist": allow_list()}
        print(json.dumps(out, ensure_ascii=False, indent=1))
        return 0

    if verb != "clear":
        print(json.dumps({"ok": False, "error": "未知动词 " + verb}, ensure_ascii=False)); return 2

    res = ensure_clear(target_title=target, point=point, need_focus=need_focus,
                       hang_wait=hang_wait, irreversible=irreversible, dry=dry)
    res["verb"] = "clear"
    res["record"] = record(res, target, point, irreversible, dry)
    if as_json:
        print(json.dumps(res, ensure_ascii=False))
    else:
        print(("可以动" if res["ok"] else "停：%s" % res["phase"]) +
              ((" ｜ " + "；".join(res.get("actions") or [])) if res.get("actions") else ""))
    return 0 if res["ok"] else 3


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))