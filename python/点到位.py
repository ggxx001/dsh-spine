# -*- coding: utf-8 -*-
"""点到位.py —— 点 + 验目标状态 + 带抑制的重试
用法:
  python 点到位.py --x 400 --y 300 --window Notepad --expect "fg-title:Notepad" [--path calc-open]
不指定 --path 时用 (window, x//50, y//50) 当路径键（同区域重复点视为同一条路）
输出 JSON: ok / attempts / stop_reason / 每一步证据
"""
import sys, json, time, argparse, subprocess, os, ctypes
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import importlib.util

_here = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("guan", os.path.join(_here, "闸.py"))
闸 = importlib.util.module_from_spec(spec); spec.loader.exec_module(闸)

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

import ctypes.wintypes as wt


def fg_title():
    h = u.GetForegroundWindow()
    n = u.GetWindowTextLengthW(h)
    b = ctypes.create_unicode_buffer(n + 1)
    u.GetWindowTextW(h, b, n + 1)
    return (int(h), b.value)


def win_titles():
    out = []
    EP = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

    def cb(h, l):
        if u.IsWindowVisible(h):
            n = u.GetWindowTextLengthW(h)
            if n:
                b = ctypes.create_unicode_buffer(n + 1)
                u.GetWindowTextW(h, b, n + 1)
                out.append(b.value)
        return True

    u.EnumWindows(EP(cb), 0)
    return out


EPISODE = os.path.join(r"D:\嘎嘎大鱼", "训练", "ui-detect", "实验数据.jsonl")


def elem_record(key, ok, note):
    """把结果回写给元素库（2026-11-20 目标②：回写接进主路）"""
    if not key:
        return
    try:
        import importlib.util as _il
        sp = _il.spec_from_file_location("elem_fb", os.path.join(_here, "元素反馈.py"))
        m = _il.module_from_spec(sp); sp.loader.exec_module(m)
        m.record(key, ok, note)
    except Exception:
        pass


def episode(name, ok, extra=None):
    """把这次动作的成败写进 episode 日志——自动固化.py 靠它决定「这条值不值得长成弧」"""
    try:
        os.makedirs(os.path.dirname(EPISODE), exist_ok=True)
        rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S+08:00"), "kind": "click", "name": name,
               "ok": bool(ok), "extra": extra or {}}
        with open(EPISODE, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass


def fg_class():
    h = u.GetForegroundWindow()
    b = ctypes.create_unicode_buffer(128)
    u.GetClassNameW(h, b, 128)
    return b.value


def state_key():
    """2026-11-20 Kimi 建议：签名别拿会变的标题当主键。
       组成 = 归一化后的标题 + 窗口类名 + 可见窗口数；标题里的时间/数字先抹掉。"""
    h, t = fg_title()
    return 闸.sig(闸.norm_title(t), fg_class(), len(win_titles()))


def click(x, y):
    """走 动.py（唯一执行层，自带规则闸/脊髓锁/让位闸）；返回 (rc, 输出)"""
    p = subprocess.run([sys.executable, os.path.join(_here, "动.py"), "click", str(int(x)), str(int(y))],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    return p.returncode, ((p.stdout or "") + (p.stderr or "")).strip()


def dialogs_blocking(x=None, y=None, target=""):
    cmd2 = [sys.executable, os.path.join(_here, "查弹窗.py")]
    if x is not None:
        cmd2 += ["--point", "%d,%d" % (x, y)]
    if target:
        cmd2 += ["--target", target]
    p = subprocess.run(cmd2, capture_output=True, text=True, encoding="utf-8")
    try:
        return json.loads((p.stdout or "{}").strip() or "{}")
    except Exception:
        return {"blocked": False}


def verify(expect, wait_ms):
    p = subprocess.run([sys.executable, os.path.join(_here, "验.py"), expect, "--timeout", str(wait_ms)],
                       capture_output=True, text=True, encoding="utf-8")
    try:
        return json.loads((p.stdout or "{}").strip() or "{}")
    except Exception:
        return {"ok": False, "raw": (p.stdout or "")[:200]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--x", type=int, required=True)
    ap.add_argument("--y", type=int, required=True)
    ap.add_argument("--window", default="")
    ap.add_argument("--expect", required=True)
    ap.add_argument("--wait", type=int, default=1500)
    ap.add_argument("--path", default="")
    ap.add_argument("--element", default="", help="这次点的是哪个元素（模板路径或元素名），给了就回写命中/失败到元素库")
    ap.add_argument("--max-total", type=int, default=5)
    a = ap.parse_args()
    path = a.path or ("%s@%d,%d" % (a.window or "screen", a.x // 50, a.y // 50))
    g = 闸.Guard(task_id=path, max_total=a.max_total)
    steps = []
    # 2026-11-20 红队 F9：点之前先验一次
    #   ① 谓词写错（rc=2）→ 直接停，不点；② 目标状态已经成立 → 不点也能算成功
    def verify_rc(expect, wait_ms):
        p = subprocess.run([sys.executable, os.path.join(_here, "验.py"), expect, "--timeout", str(wait_ms)],
                           capture_output=True, text=True, encoding="utf-8")
        try:
            return p.returncode, json.loads((p.stdout or "{}").strip() or "{}")
        except Exception:
            return p.returncode, {"raw": ((p.stdout or "") + (p.stderr or "")).strip()[:160]}

    rc_pre, pre = verify_rc(a.expect, 300)
    if rc_pre == 2:
        print(json.dumps({"ok": False, "attempts": 0, "stop_reason": "前置检查未通过：" + str(pre.get("err"))[:120],
                          "expect": a.expect, "steps": [], "guard": g.dump()}, ensure_ascii=False))
        return 2
    if pre.get("ok"):
        episode(path, True, {"expect": a.expect, "pre": "already_satisfied"})
        print(json.dumps({"ok": True, "attempts": 0, "note": "目标状态本来就成立，没有点击",
                          "expect": a.expect, "pre": pre, "steps": [], "guard": g.dump()}, ensure_ascii=False))
        return 0
    while True:
        dlg = dialogs_blocking(a.x, a.y, a.window)
        if dlg.get("blocked"):
            print(json.dumps({"ok": False, "attempts": g.attempts, "stop_reason": "弹窗拦截：" + str(dlg.get("reason")),
                              "dialogs": dlg.get("dialogs"), "expect": a.expect, "steps": steps,
                              "guard": g.dump()}, ensure_ascii=False))
            return 1
        stop, why = g.should_stop(path)
        if stop:
            print(json.dumps({"ok": False, "attempts": g.attempts, "stop_reason": why,
                              "expect": a.expect, "steps": steps, "guard": g.dump()}, ensure_ascii=False))
            return 1
        before = state_key()
        rc_click, out_click = click(a.x, a.y)
        if rc_click != 0:
            # 被闸挡下（3=让位 5=规则 6=锁）：不重试、不算失败签名，直接停下上报
            print(json.dumps({"ok": False, "attempts": g.attempts, "gate": rc_click,
                              "stop_reason": "执行层闸门拦下：" + out_click[:140],
                              "expect": a.expect, "steps": steps, "guard": g.dump()}, ensure_ascii=False))
            return rc_click
        res = verify(a.expect, a.wait)
        after = state_key()
        g.observe(before, after)
        steps.append({"attempt": g.attempts + 1, "at": [a.x, a.y], "expect_ok": bool(res.get("ok")),
                      "expect": res, "zero_change": before == after})
        if res.get("ok"):
            g.note_ok()
            episode(path, True, {"expect": a.expect, "attempts": g.attempts})
            elem_record(a.element, True, "点到位:" + a.expect[:40])
            print(json.dumps({"ok": True, "attempts": g.attempts, "expect": a.expect,
                              "steps": steps, "guard": g.dump()}, ensure_ascii=False))
            return 0
        sig = 闸.sig(after)
        episode(path, False, {"expect": a.expect, "obs": sig})
        elem_record(a.element, False, "点到位失败:" + a.expect[:40])
        cnt = g.note_fail(path, sig)
        if cnt >= g.same_path_limit:
            continue
        g.backoff_sleep()


if __name__ == "__main__":
    sys.exit(main())
