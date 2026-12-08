# -*- coding: utf-8 -*-
"""查弹窗.py —— 白名单之外出现对话框就停手（Kimi 建议：未知对话框绝不自动点）
判据:
  - 安全桌面（UAC）：OpenInputDesktop 名字不是 Default → 直接 blocked
  - 标准对话框：窗口类名 #32770，标题不在白名单里 → blocked
白名单文件: 弹窗白名单.json （{"allow": ["标题子串", ...]}）
输出: {"blocked":bool,"reason":"","dialogs":[{title,cls,hwnd}]}
退出码: 0=可继续 3=必须停下问人
"""
import sys, json, os, ctypes, ctypes.wintypes as wt

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

u = ctypes.windll.user32
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try: u.SetProcessDPIAware()
    except Exception: pass

HERE = os.path.dirname(os.path.abspath(__file__))
WL = os.path.join(HERE, "弹窗白名单.json")
DEFAULT_ALLOW = ["另存为", "打开", "选择文件", "Save As", "Open"]


def load_allow():
    try:
        with open(WL, encoding="utf-8") as f:
            return list(json.load(f).get("allow", []))
    except Exception:
        return DEFAULT_ALLOW


def root_of(h):
    return u.GetAncestor(h, 2) or h      # GA_ROOT


def covered_by(point, target_title=""):
    """红队 F1/F2 修的正是这里：原来只认 class=#32770，Qt/Electron/WPF/Tk 的对话框完全看不见。
       现在改成问系统「这个坐标上最前面的窗口是谁」：
         - 它的顶层窗口不是目标窗口 → 说明我要点的地方被别的东西盖住了 → 停
       目标窗口 = 给了 target_title 就按标题找；没给就用当前前台窗口。"""
    x, y = point
    class POINT(ctypes.Structure):
        _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]
    hit = u.WindowFromPoint(POINT(int(x), int(y)))
    if not hit:
        return None
    root = root_of(hit)
    # 目标窗口
    target = 0
    if target_title:
        EP = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

        def cb(h, l):
            nonlocal target
            if not target and u.IsWindowVisible(h):
                n = u.GetWindowTextLengthW(h)
                if n:
                    b = ctypes.create_unicode_buffer(n + 1)
                    u.GetWindowTextW(h, b, n + 1)
                    if target_title.lower() in b.value.lower():
                        target = h
            return True

        u.EnumWindows(EP(cb), 0)
    target_not_found = False
    if not target and target_title:
        # 红队：--target 写错时原来会静默退回前台窗口，判断随前台漂移 → 现在明确报错并拦下
        target_not_found = True
        return {"hwnd": int(root), "cls": "?", "title": "(target_not_found)",
                "target_not_found": True, "asked": target_title, "covered_at": [int(x), int(y)]}
    if not target:
        target = root_of(u.GetForegroundWindow())
    if root == target:
        return None
    cls = ctypes.create_unicode_buffer(64)
    u.GetClassNameW(hit, cls, 64)
    n = u.GetWindowTextLengthW(root)
    title = ""
    if n:
        b = ctypes.create_unicode_buffer(n + 1)
        u.GetWindowTextW(root, b, n + 1)
        title = b.value
    return {"hwnd": int(root), "cls": cls.value, "title": title, "covered_at": [int(x), int(y)]}


def input_desktop_name():
    h = u.OpenInputDesktop(0, False, 0x0001)
    if not h:
        return None
    buf = ctypes.create_unicode_buffer(256)
    n = wt.DWORD()
    if not u.GetUserObjectInformationW(h, 2, buf, ctypes.sizeof(buf), ctypes.byref(n)):
        return None
    u.CloseDesktop(h)
    return buf.value


def dialogs():
    out = []
    EP = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

    def cb(h, l):
        if not u.IsWindowVisible(h):
            return True
        cls = ctypes.create_unicode_buffer(64)
        u.GetClassNameW(h, cls, 64)
        n = u.GetWindowTextLengthW(h)
        title = ""
        if n:
            b = ctypes.create_unicode_buffer(n + 1)
            u.GetWindowTextW(h, b, n + 1)
            title = b.value
        if cls.value == "#32770":
            l, t, r, b = rect_of(h)
            # 排除跑到屏幕外的哨兵/隐藏辅助窗口（同花顺的 hexin_UserEnum 矩形是几百万级坐标）
            vx, vy = u.GetSystemMetrics(76), u.GetSystemMetrics(77)
            vw, vh = u.GetSystemMetrics(78), u.GetSystemMetrics(79)
            if r <= l or b <= t or l > vx + vw or t > vy + vh or r < vx - 2000 or b < vy - 2000:
                return True
            out.append({"hwnd": int(h), "cls": cls.value, "title": title, "rect": [l, t, r, b]})
        return True

    u.EnumWindows(EP(cb), 0)
    return out


def pid_of(h):
    p = wt.DWORD()
    u.GetWindowThreadProcessId(h, ctypes.byref(p))
    return p.value


def rect_of(h):
    r = wt.RECT()
    u.GetWindowRect(h, ctypes.byref(r))
    return (r.left, r.top, r.right, r.bottom)


def is_blocking(d, point=None):
    """判定「挡在前面」的对话框，三条任一条成立即算：
       1) 它就是前台窗口，或它的 owner 是前台；
       2) 它和前台窗口属于同一个进程（同应用弹出的模态框，哪怕没抢到前台）；
       3) 我即将点击的坐标落在它的矩形里（最硬的一条：我要点的东西被它盖住了）。
       后台应用（如同花顺的 hexin_UserEnum）三条都不满足，不算。"""
    fg = u.GetForegroundWindow()
    if d["hwnd"] == fg:
        return True
    owner = u.GetWindow(d["hwnd"], 4)   # GW_OWNER
    if owner and owner == fg:
        return True
    if fg and pid_of(fg) == pid_of(d["hwnd"]):
        return True
    if point:
        x, y = point
        l, t, r, b = rect_of(d["hwnd"])
        if l <= x <= r and t <= y <= b:
            return True
    return False


def main():
    desk = input_desktop_name()
    if desk and desk.lower() != "default":
        print(json.dumps({"blocked": True, "reason": "当前不是普通桌面（输入桌面=%s，可能是 UAC/锁屏）" % desk,
                          "dialogs": []}, ensure_ascii=False))
        return 3
    allow = load_allow()
    pt = None
    target_title = ""
    if "--target" in sys.argv:
        target_title = sys.argv[sys.argv.index("--target") + 1]
    if "--point" in sys.argv:
        i = sys.argv.index("--point")
        try:
            xs, ys = sys.argv[i + 1].split(",")
            pt = (int(xs), int(ys))
        except Exception:
            pt = None
    # 白名单改成精确匹配（原来是子串：标题「打开失败」会因为 allow 里有「打开」而被放行 —— 红队 F2）
    def allowed(title):
        t = (title or "").strip()
        return any(t == a.strip() for a in allow)

    cover = covered_by(pt, target_title) if pt else None
    if cover and not allowed(cover.get("title")):
        print(json.dumps({"blocked": True, "reason": "点击点被另一个窗口盖住（class=%s）" % cover.get("cls"),
                          "cover": cover, "allow": allow}, ensure_ascii=False))
        return 3
    dlg = dialogs()
    front = [d for d in dlg if is_blocking(d, pt)]
    unknown = [d for d in front if not allowed(d["title"])]
    if unknown:
        print(json.dumps({"blocked": True, "reason": "挡在前面的白名单外对话框，必须停下问人",
                          "dialogs": unknown, "allow": allow,
                          "background_ignored": len(dlg) - len(front)}, ensure_ascii=False))
        return 3
    print(json.dumps({"blocked": False, "reason": "", "dialogs": front,
                      "background_ignored": len(dlg) - len(front), "allow": allow}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
