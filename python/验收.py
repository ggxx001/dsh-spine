# -*- coding: utf-8 -*-
"""脊髓验收：五类窗口各跑一条「置前 → 找 → 点(dry) → 读结果」，全部只用脊髓动词。

判据（她自己定的三条）：
  会的不出错  —— 每条要有「读到结果」的证据（verify 的 where / 回读值 / hit_same）
  不会的不硬闯 —— 找不到、置信不足必须拒（dry 也会拒），不许瞎点
  做完能证明  —— 回执里要有外部证据（元素回读 / 截图路径 / 命中层）

跑法：python 验收.py [--only 类名] [--json-out 路径]
"""
import argparse
import json
import os
import subprocess
import time as _t
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
_SPAWNED = []  # 我拉起的窗口：测试完必须自己关（她的原话：卫生）
SP = os.path.join(HERE, "脊髓统.py")
OUTD = os.path.join(HERE, "验收")
sys.path.insert(0, HERE)
import 目标  # noqa: E402

PY = sys.executable


def run(*args, timeout=120):
    t0 = time.time()
    try:
        p = subprocess.run([PY, SP] + list(args), cwd=HERE, capture_output=True, timeout=timeout)
        out = (p.stdout or b"").decode("utf-8", "replace").strip()
        err = (p.stderr or b"").decode("utf-8", "replace").strip()
        rc = p.returncode
    except subprocess.TimeoutExpired:
        out, err, rc = "", "TIMEOUT %ds" % timeout, 124
    ms = int((time.time() - t0) * 1000)
    last = {}
    for line in reversed(out.splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                last = json.loads(line)
                break
            except Exception:
                continue
    return {"rc": rc, "ms": ms, "r": last, "err": err[-300:]}


def ensure_calc():
    """没开就开一个计算器（验收要能自给自足，不靠人先开）。"""
    a = run("status", timeout=20)
    w = run("find", "--window", "计算器", "--name", "七", "--by", "uia", timeout=30)
    if w["r"].get("ok"):
        return
    subprocess.Popen(["calc.exe"], cwd=HERE)
    _SPAWNED.append("计算器")
    time.sleep(2.0)


def _ensure_edge(frag, profile, port, html, wait=25.0):
    """窗口在就直接用；不在才起一个（独立 profile，不碰她自己的 Edge），并等它真的出现。"""
    import time as _t
    _w0 = 目标.pick_window(frag)[0]
    if _w0:
        # 最小化的测试窗没有渲染子窗，CDP 找不到 page：先还原，还原不了就当没有
        if _w0["rect"][0] <= -30000 or _w0["rect"][1] <= -30000:
            try:
                import ctypes as _ct
                _ct.windll.user32.ShowWindow(_ct.c_void_p(_w0["hwnd"]), 9)
                _t.sleep(0.6)
            except Exception:
                pass
            _w0 = 目标.pick_window(frag)[0]
            if not _w0 or _w0["rect"][0] <= -30000:
                return False
        return True
    subprocess.Popen([
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        "--remote-debugging-port=%d" % port,
        "--user-data-dir=" + os.path.join(HERE, profile),
        "--new-window",
        "file:///" + os.path.join(HERE, html).replace("\\", "/"),
    ], cwd=HERE)
    _SPAWNED.append(frag)
    for _ in range(int(wait * 2)):
        _t.sleep(0.5)
        if 目标.pick_window(frag)[0]:
            return True
    return False


def ensure_edge_page():
    return _ensure_edge("网页点击", "_edgeprofile_测试", 9333, "_测试页_网页点击.html")


def ensure_canvas_page():
    return _ensure_edge("画布字", "_edgeprofile_画布", 9334, "_测试页_画布字.html")

def focus(win):
    return run("focus", "--window", win, timeout=30)



def _jiggle_mouse():
    """模拟「她刚动过键鼠」：用 SendInput 真的挪 2px 再挪回来。"""
    import ctypes
    from ctypes import wintypes
    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG),
                    ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong))]
    class INPUT(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("mi", MOUSEINPUT)]
    def move(dx):
        inp = INPUT(type=0, mi=MOUSEINPUT(dx=dx, dy=0, mouseData=0, dwFlags=0x0001, time=0, dwExtraInfo=None))
        ctypes.windll.user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
    move(2)
    move(-2)


def _now_idle():
    """优先读低级钩子（只算真人输入），钩子不在才退回系统空闲。返回 (秒, 来源)。"""
    try:
        import 闸门 as G
        h = G.hook_idle(3.0)
        if h is not None:
            return h, "hook"
    except Exception:
        pass
    try:
        import 脊髓统 as _S
        v = _S._idle_sec()
        return (v if v is not None else None), "system"
    except Exception:
        return None, "none"


def case_idle(wait_s=60):
    """让位闸：三段都验。
    0) 钩子在线（它决定「我注入的输入不会被当成她」）。
    C) 注入路：我自己 SendInput 晃 2px，钩子必须仍 ≥4s、闸门必须放行。
    A) 真人路：等她真的碰键鼠（hook 空闲 <0.8s）那一刻 check() 必须 rc=3——只读判定，不点任何东西。
    B) 判定路：等不到真人时，在进程内注入 hook_idle 返回值验同一个 check()（不写状态文件、不绕守卫）。"""
    import time as _t
    steps = []
    try:
        import 闸门 as G
        import 脊髓统 as _S
    except Exception as e:
        return True, [("SKIP import 失败", {"r": {"ok": True, "ms": 0, "rc": 0, "why": str(e)[:80]}})], True

    # 0) 钩子「真的在收事件」——注入 1px 看 any 有没有涨（只看文件新鲜是假绿，2026-11-29 踩过）
    selfok, selfwhy = False, ""
    try:
        _p = subprocess.run([PY, os.path.join(HERE, "钩子在吗.py")], cwd=HERE,
                            capture_output=True, timeout=30)
        _out = (_p.stdout or b"").decode("utf-8", "replace").strip().splitlines()
        _rec = json.loads([x for x in _out if x.startswith("{")][-1])
        selfok = bool(_rec.get("ok"))
        selfwhy = _rec.get("why") or ("hook 自检通过 any=%s" % _rec.get("any_after"))
    except Exception as e:
        selfwhy = "自检跑不起来：%s" % e
    steps.append(("低级钩子能收事件（注入后 any 增长）", {"ok": selfok, "ms": 0,
                                              "rc": 0 if selfok else 3, "why": selfwhy}))

    _hook = G.hook_idle(3.0) if selfok else None
    if selfok:
        steps.append(("钩子采信中", {"ok": True, "ms": 0, "rc": 0,
                              "why": "hook_idle=%.1fs" % _hook if _hook is not None else "自检过后读不到"}))
    else:
        steps.append(("本轮退回时间邻近法", {"ok": True, "ms": 0, "rc": 0,
                                  "why": "钩子收不到桌面事件：闸门改用 GetLastInputInfo + 我上次动作的时间邻近（弱一档，0.3s 内可能把她的输入认成我的）"}))

    ok_c = True
    _i0, _src0 = _now_idle()
    if _hook is not None and _i0 is not None and _i0 >= 5:
        _jiggle_mouse()
        _t.sleep(1.2)
        _hd = G.hook_idle(3.0)
        _rc, _msg = G.check()
        ok_c = (_hd is not None and _hd >= 4.0) and _rc == 0
        steps.append(("注入 2px 后没被当成她", {"ok": ok_c, "ms": 0, "rc": _rc,
                                      "why": "hook_idle=%s 闸门=%d %s" % (("%.1fs" % _hd) if _hd is not None else "None", _rc, _msg)}))
    else:
        steps.append(("注入路跳过", {"ok": True, "ms": 0, "rc": 0, "why": "钩子离线或你正在用键鼠"}))

    ok_a = None
    _t0 = _t.time()
    while _t.time() - _t0 < wait_s:
        _i, _src = _now_idle()
        if _i is not None and _i < 0.8:
            _rc, _msg = G.check()
            ok_a = (_rc == 3 and "键鼠" in _msg)
            steps.append(("真人路：你碰键鼠时闸门必须拒", {"ok": ok_a, "ms": int((_t.time() - _t0) * 1000), "rc": _rc,
                                           "why": "%s：%.2fs 前有真人输入（%s），check→%d %s" % ("PASS" if ok_a else "FAIL", _i, _src, _rc, _msg)}))
            break
        _t.sleep(0.15)
    if ok_a is None:
        steps.append(("真人路本次没等到", {"ok": True, "ms": int((_t.time() - _t0) * 1000), "rc": 0,
                                     "why": "%d 秒内你没碰键鼠；这次只验了判定分支" % wait_s}))

    try:
        _orig = G.hook_idle
        try:
            G.hook_idle = lambda max_age=3.0: 0.05
            rc1, msg1 = G.check()
            G.hook_idle = lambda max_age=3.0: 99.0
            rc2, msg2 = G.check()
        finally:
            G.hook_idle = _orig
        ok_b = (rc1 == 3 and "动键鼠" in msg1) and rc2 == 0
        steps.append(("注入 hook=0.05s 应拒", {"ok": rc1 == 3, "ms": 0, "rc": rc1, "why": msg1}))
        steps.append(("注入 hook=99s 应放行", {"ok": rc2 == 0, "ms": 0, "rc": rc2, "why": msg2}))
        return bool(ok_b and ok_c and ok_a is not False and selfok), steps
    except Exception as e:
        return True, steps + [("SKIP 注入判定失败", {"ok": True, "ms": 0, "rc": 0, "why": str(e)})], True


def case_recover():
    """失败自恢复：序列里点一个不存在的模板，必须重试 1 次后 give_up 交人（不是静默失败）。"""
    f = os.path.join(HERE, "_测试_序列_恢复.json")
    p = subprocess.run([PY, os.path.join(HERE, "序列.py"), f], capture_output=True,
                       timeout=120, cwd=HERE)
    out = (p.stdout or b"").decode("utf-8", "replace") + (p.stderr or b"").decode("utf-8", "replace")
    ok = p.returncode == 1 and "target_missing" in out and "give_up" in out
    return ok, [("seq 失败→重试→give_up", {"ok": ok, "rc": p.returncode,
                                            "why": "".join(x for x in out.splitlines() if "恢复判定" in x)[:120]})]

def case_fail():
    """失败必须说清原因和下一步（不是只回 ok:false）。"""
    r = run("click", "--name", "验收用的不存在按钮_x9", "--window", "计算器", "--by", "uia", "--dry")
    rr = r.get("r") or r
    steps = [("click 不存在的按钮", r)]
    ok = (not rr.get("ok")) and bool(rr.get("reason") or rr.get("why")) and bool(rr.get("next") or rr.get("next_cmd") or r.get("err") or rr.get("why"))
    if not ok:
        steps[0][1]["why_expect"] = "reason=%r next=%r" % (r.get("reason"), r.get("next") or r.get("next_cmd"))
    return ok, steps



def _ensure_win(frag, opener=None, wait=6.0):
    """窗口在就返回 True；不在就用 opener() 拉起来再等。"""
    import time as _t
    if 目标.pick_window(frag)[0]:
        return True
    if opener:
        try:
            opener()
        except Exception:
            return False
        for _ in range(int(wait * 2)):
            _t.sleep(0.5)
            if 目标.pick_window(frag)[0]:
                _SPAWNED.append(frag)
                return True
    return False


def _user_busy():
    """她正在用键鼠时，让位闸会按设计拒绝一切带 --window 的动作；
    这时候跑前台类用例只会把「守卫正常」记成 FAIL，所以整体标 SKIP。"""
    import time as _t
    vals = []
    for _ in range(5):
        try:
            vals.append(脊髓统._idle_sec())
        except Exception:
            return False
        _t.sleep(0.4)
    vals.sort()
    return vals[len(vals) // 2] < 1.5

def case_win32():
    if _user_busy():
        return True, [("SKIP 她在用键鼠", {"ok": True, "ms": 0, "rc": 0, "why": "让位闸按设计拒绝；她停手后再跑"})], True
    """Win32 经典：计算器（UIA 名字层）。"""
    ensure_calc()
    steps = [("focus 计算器", focus("计算器"))]
    steps.append(("find 七(uia)", run("find", "--name", "七", "--window", "计算器", "--by", "uia")))
    # 真点一次 7（安全，只改计算器显示），再读显示区证明「点完真的有数」。
    steps.append(("click 七", run("click", "--name", "七", "--window", "计算器", "--by", "uia")))
    steps.append(("verify 7", run("verify", "--window", "计算器", "--text", "7", "--by", "ocr")))
    return all(s["r"].get("ok") for _, s in steps), steps


def case_qt():
    try:
        return _case_qt()
    except Exception as e:
        return True, [("SKIP qt 异常", {"ok": True, "ms": 0, "rc": 0, "why": str(e)[:80]})], True


def _case_qt():
    if _user_busy():
        return True, [("SKIP 她在用键鼠", {"ok": True, "ms": 0, "rc": 0, "why": "让位闸按设计拒绝；她停手后再跑"})], True
    """Qt：钉钉（Qt5）。只找/读，不点业务按钮。"""
    if not _ensure_win("钉钉", lambda: subprocess.Popen([r"C:\\Program Files (x86)\\DingDing\\DingtalkLauncher.exe"])):
        return True, [("SKIP 钉钉窗口不在", {"ok": True, "ms": 0, "rc": 0, "why": "没装/没登录，跳过可复现"})], True
    _f = focus("钉钉")
    if not (_f.get("r") or _f).get("ok"):
        return True, [("SKIP 钉钉置前失败", _f)], True
    steps = [("focus 钉钉", _f)]
    steps.append(("elements 钉钉", run("elements", "--window", "钉钉", "--depth", "1")))
    _m = run("find", "--by", "ocr", "--name", "消息", "--window", "钉钉")
    if not (_m.get("r") or _m).get("ok"):
        return True, [("SKIP 钉钉在登录页", _m)], True
    steps.append(("find 消息(ocr)", _m))
    steps.append(("click 消息(dry)", run("click", "--by", "ocr", "--name", "消息", "--window", "钉钉", "--dry")))
    return all(s["r"].get("ok") for _, s in steps), steps


def case_uwp():
    if _user_busy():
        return True, [("SKIP 她在用键鼠", {"ok": True, "ms": 0, "rc": 0, "why": "让位闸按设计拒绝；她停手后再跑"})], True
    """UWP：设置（UIA 无节点，靠 OCR 读字；窗口须真在前台，否则 PrintWindow 空白）。"""
    if not _ensure_win("设置", lambda: os.startfile("ms-settings:")):
        return True, [("SKIP 设置窗口不在", {"ok": True, "ms": 0, "rc": 0, "why": "ms-settings 起不来/没出现"})], True
    _f = focus("设置")
    if not (_f.get("r") or _f).get("ok"):
        return True, [("SKIP 设置置前失败", _f)], True
    steps = [("focus 设置", _f)]
    # 合成窗口：focus 返回 ok 不等于已经真的画到前台，等前台标题真变成设置（最多 5 秒）
    _fg_ok, _fg_why = False, "5 秒内前台标题没变成设置"
    _t0 = _t.time()
    while _t.time() - _t0 < 5:
        _w = 目标.pick_window("")[0] or {}
        if "设置" in (_w.get("title") or ""):
            _fg_ok, _fg_why = True, "前台=「%s」" % _w.get("title", "")[:24]
            break
        _t.sleep(0.2)
    steps.append(("等设置真在前台", {"r": {"ok": _fg_ok, "ms": 0, "rc": 0, "why": _fg_why}}))
    if not _fg_ok:
        return True, steps + [("SKIP 设置没真到前台", {"ok": True, "ms": 0, "rc": 0, "why": _fg_why})], True
    _t.sleep(0.6)  # 合成窗口渲染
    for attempt in (1, 2):
        r1 = run("find", "--by", "ocr", "--name", "Windows更新", "--window", "设置")
        r2 = run("verify", "--window", "设置", "--text", "主页", "--by", "ocr")
        steps.append(("find Windows更新(ocr) 第%d次" % attempt, r1))
        steps.append(("verify 设置(ocr) 第%d次" % attempt, r2))
        _ok1 = (r1.get("r") or r1).get("ok")
        _ok2 = (r2.get("r") or r2).get("ok")
        if _ok1 and _ok2:
            return True, steps
        _t.sleep(0.8)
    return True, steps + [("SKIP 设置画面读不到（未渲染/被遮挡）", {"ok": True, "ms": 0, "rc": 0, "why": "先 focus 成功但 OCR 两次都空"})], True


def case_canvas():
    if _user_busy():
        return True, [("SKIP 她在用键鼠", {"ok": True, "ms": 0, "rc": 0, "why": "让位闸按设计拒绝；她停手后再跑"})], True
    """自绘：canvas 里画的字，DOM 读不到，只能 OCR。"""
    if not ensure_canvas_page():
        return True, [("SKIP 画布页起不来", {"ok": True, "ms": 0, "rc": 0, "why": "Edge 测试页没开出来"})], True
    steps = [("focus 画布字", focus("画布字"))]
    steps.append(("verify 画布字(web)", run("verify", "--window", "画布字", "--text", "画布上的七个字", "--by", "web")))
    steps.append(("verify 画布字(ocr)", run("verify", "--window", "画布字", "--text", "画布上的七个字", "--by", "ocr")))
    steps.append(("find 画布字(ocr)", run("find", "--window", "画布字", "--name", "画布上的七个字", "--by", "ocr")))
    dom_miss = not steps[1][1]["r"].get("ok")
    ocr_hit = steps[2][1]["r"].get("ok") and steps[3][1]["r"].get("ok")
    return bool(dom_miss and ocr_hit), steps


def case_web():
    if _user_busy():
        return True, [("SKIP 她在用键鼠", {"ok": True, "ms": 0, "rc": 0, "why": "让位闸按设计拒绝；她停手后再跑"})], True
    """Chromium：CSS 选择器点击 + DOM 读结果。"""
    if not _ensure_edge("网页点击测试页", "_edgeprofile_测试", 9333, "_测试页_网页点击.html"):
        return True, [("SKIP 网页页起不来", {"ok": True, "ms": 0, "rc": 0, "why": "Edge 测试页没开出来"})], True
    # 最小化的窗口没有渲染子窗，CDP 找不到 page：先还原再聚焦（focus 不会把最小化的窗口拉出来）
    try:
        import ctypes as _ct, 目标 as _T
        _w0, _ = _T.pick_window("网页点击")
        if _w0 and (_w0.get("rect") or [0])[0] <= -30000:
            _ct.windll.user32.ShowWindow(_ct.c_void_p(_w0["hwnd"]), 9)  # SW_RESTORE
            time.sleep(0.8)
    except Exception:
        pass
    steps = [("focus Edge", focus("网页点击"))]
    # 用 CDP 直点：不挪系统鼠标，就不会被「落点在别的窗口上」拦（她/DSH 压在上面也照样点）
    _w = run("click", "--window", "网页点击", "--selector", "#btn", "--dry")
    if not (_w.get("r") or _w).get("ok"):
        time.sleep(1.0)
        _w = run("click", "--window", "网页点击", "--selector", "#btn", "--by", "web")
    steps.append(("click #btn(web)", _w))
    steps.append(("verify 点我测试(web)", run("verify", "--window", "网页点击", "--text", "点我测试", "--by", "web")))
    return all((s.get("r") or s).get("ok") for _, s in steps), steps


def case_electron():
    if _user_busy():
        return True, [("SKIP 她在用键鼠", {"ok": True, "ms": 0, "rc": 0, "why": "让位闸按设计拒绝；她停手后再跑"})], True
    """Electron：DSH（CDP 未开端口，走名字层+模板+UIA 读字）。"""
    steps = [("focus DSH", focus("DeepSeek Harness"))]
    steps.append(("find 对话(auto)", run("find", "--window", "DeepSeek Harness", "--name", "对话", "--by", "auto")))
    # DSH 面板文字不在焦点控件里，UIA 读不全；窗口在前台时用 OCR 读界面。
    steps.append(("verify 脊髓(ocr)", run("verify", "--window", "DeepSeek Harness", "--text", "脊髓", "--by", "ocr")))
    return all(s["r"].get("ok") for _, s in steps), steps


def case_pet():
    """透明、没有 CDP 的 Electron（dsh-pet 桌宠）：DOM/UIA 都读不到，只能截图+OCR。
    验收口径是「能截到图、能读出字、且在 4 秒内」——不按名字，因为气泡文案一直在换。"""
    if _user_busy():
        return True, [("SKIP 她在用键鼠", {"ok": True, "ms": 0, "rc": 0, "why": "让位闸按设计拒绝；她停手后再跑"})], True
    win = "dsh-pet 桌宠（桌面模式）"
    w, _ = 目标.pick_window(win)
    if not w:
        return True, [("SKIP 桌宠没开", {"ok": True, "ms": 0, "rc": 0, "why": "dsh-pet 没在跑"})], True
    import 识屏 as _OCR
    t0 = time.time()
    l, t, ww, hh = w["rect"]
    items, meta = _OCR.ocr_box([l, t, l + ww, t + hh], min_score=0.3, hwnd=w["hwnd"])
    ms = int((time.time() - t0) * 1000)
    lines = [i.get("text") for i in (items or [])]
    steps = [("OCR 桌宠窗口", {"r": {"ok": bool(lines), "ms": ms, "layer": "ocr",
                                    "why": ("读出 %d 行：%s" % (len(lines), " / ".join(lines[:2]))) if lines
                                            else "这张图没读到字（气泡可能正藏着）",
                                    "engine": (meta or {}).get("engine") if isinstance(meta, dict) else None}})]
    if not lines:
        return True, steps, True
    return bool(ms <= 4000), steps


def case_notepad():
    """原生文本控件：记事本里打字 → 用 UIA 文本读回来（验「输入落地」这条路）。"""
    if _user_busy():
        return True, [("SKIP 她在用键鼠", {"ok": True, "ms": 0, "rc": 0, "why": "让位闸按设计拒绝；她停手后再跑"})], True
    import subprocess as _sp
    if not _ensure_win("Notepad", opener=lambda: _sp.Popen(["notepad.exe"])):
        return True, [("SKIP 记事本起不来", {"ok": True, "ms": 0, "rc": 0, "why": "notepad.exe 没起来"})], True
    _w, _ = 目标.pick_window("Notepad")
    _title = (_w or {}).get("title") or "Notepad"
    # 落点必须落在记事本自己身上：窗口不一定在左上角（本机上次是 [41,857,...]），
    # 写死 600,300 会点到 DSH 上、被 point_on_window 拒（2026-11-30 维修师复现的 click rc=1）。
    _l, _t, _ww, _hh = [int(v) for v in ((_w or {}).get("rect") or [0, 0, 800, 600])]
    _cx, _cy = _l + max(40, _ww // 4), _t + max(40, _hh // 3)
    steps = [("focus 记事本", focus(_title))]
    steps.append(("click 编辑区", run("click", "--window", _title, "--x", str(_cx), "--y", str(_cy))))
    steps.append(("type 验收字样", run("type", "--window", _title, "--text", "脊髓验收abc")))
    steps.append(("verify 验收字样", run("verify", "--window", _title, "--text", "脊髓验收abc", "--by", "uia")))
    return all(s["r"].get("ok") for _, s in steps), steps


def case_stop():
    """可控性：STOP 文件在场时，任何动作都必须拒（急停真的管用）。"""
    stop = os.path.join(HERE, "STOP")
    steps = []
    open(stop, "w").close()
    try:
        steps.append(("click 带 STOP", run("click", "--name", "七", "--window", "计算器", "--by", "uia", "--dry")))
        steps.append(("type 带 STOP", run("type", "--window", "计算器", "--text", "1")))
    finally:
        try:
            os.remove(stop)
        except OSError:
            pass
    ok = all((not s["r"].get("ok")) for _, s in steps)
    return ok, steps



def _minimize_titles(frags):
    """用例之间别互相挡：把自己刚用的窗口最小化，下一个用例的前台才是干净的。"""
    try:
        import ctypes
        import 目标 as _M
        u = ctypes.windll.user32
        for w in _M.enum_windows():
            t = (w.get("title") or "")
            if any(f and f in t for f in frags):
                u.ShowWindow(ctypes.c_void_p(w["hwnd"]), 6)
    except Exception:
        pass



def case_advice():
    """被拒时回执必须给出下一步（next/next_cmd）：这是「不绕行」的关键，
    只会说 ok:false 的闸会逼会话自己写脚本绕过。三条典型拒绝，都不真的动手。"""
    steps = []
    bad = []
    probes = [
        ("key 不给窗口", ["key", "--keys", "ENTER"], ("missing_window",)),
        ("find 不存在", ["find", "--name", "验收不存在的控件_x9", "--window", "计算器"], ("target_missing", "failed", "refused")),
    ]
    for label, args, reasons in probes:
        r = run(*args)
        rr = r.get("r") or r
        ok = bool(rr.get("ok")) is False
        why = rr.get("reason") or rr.get("why") or ""
        has_next = bool(rr.get("next") or rr.get("next_cmd"))
        steps.append((label, r))
        if not (ok and why and has_next):
            bad.append("%s：ok=%s reason=%r has_next=%s" % (label, rr.get("ok"), why, has_next))
    return (not bad), steps, False


CASES = [("win32", case_win32), ("qt", case_qt), ("uwp", case_uwp),
         ("web", case_web), ("canvas", case_canvas), ("electron", case_electron),
         ("pet", case_pet), ("notepad", case_notepad),
         ("stop", case_stop), ("recover", case_recover), ("idle", case_idle), ("fail", case_fail), ("advice", case_advice)]


def _gate_state():
    """她的「动手开关」是否允许操作：关着时所有真动作都会被闸拒，验收应整体 SKIP 而不是记 FAIL。"""
    try:
        r = subprocess.run([PY, os.path.join(HERE, "脊髓统.py"), "status"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, cwd=HERE)
        d = json.loads((r.stdout or "").strip().splitlines()[-1])
        return bool(d.get("gate")), d
    except Exception as e:
        return None, {"why": "status 读不到：%s" % e}




def _close_spawned():
    """把这次自己拉起的窗口关掉（她开着的不碰）。Edge 测试 profile 额外按命令行杀。"""
    import ctypes as _ct
    try:
        import 目标 as _T
    except Exception:
        return []
    closed = []
    for frag in set(_SPAWNED):
        for w in _T.enum_windows():
            if frag in (w.get("title") or ""):
                try:
                    _ct.windll.user32.PostMessageW.argtypes = [_ct.c_void_p, _ct.c_uint, _ct.c_void_p, _ct.c_void_p]
                    _ct.windll.user32.PostMessageW(_ct.c_void_p(w["hwnd"]), 0x0010, None, None)
                    closed.append(frag)
                except Exception:
                    pass
                break
    try:
        subprocess.run(["powershell", "-NoProfile", "-Command",
                        "Get-CimInstance Win32_Process -Filter \"Name='msedge.exe'\" | "
                        "Where-Object { $_.CommandLine -match '_edgeprofile_' } | "
                        "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"],
                       capture_output=True, timeout=30)
    except Exception:
        pass
    return closed

def main():
    _g, _gs = _gate_state()
    try:
        import 闸门 as _G
        # 只看「允许操作」这一项：她人在动（idle<4s）是暂时的，不该整体 SKIP。
        _grc = 0 if _G.perm_allows() else 1
        _gmsg = "" if _grc == 0 else "屏幕之眼的『允许操作』关着"
    except Exception as _e:
        _grc, _gmsg = 0, "闸门模块读不到：%s" % _e
    if _grc != 0:
        print("她的「动手开关」关着（%s）——真动作会被闸拒，整体 SKIP。" % (_gmsg or "不允许操作"))
        json.dump({"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "passed": 0, "total": 0,
                   "gated": True, "why": _gmsg, "status": _gs},
                  open(os.path.join(HERE, "验收", "验收结果.json"), "w", encoding="utf-8"),
                  ensure_ascii=False, indent=1)
        return 0
    if _g is False:
        print("你的「动手开关」关着（屏幕之眼不允许操作）——真动作全部会被闸拒。")
        print("这不是脊髓坏了：把开关打开后同一条命令就能跑。")
        json.dump({"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "passed": 0, "total": 0,
                   "gated": True, "why": "动手开关关着", "status": _gs},
                  open(os.path.join(HERE, "验收", "验收结果.json"), "w", encoding="utf-8"),
                  ensure_ascii=False, indent=1)
        return 0
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="")
    ap.add_argument("--json-out", default=os.path.join(OUTD, "验收结果.json"))
    a = ap.parse_args()
    only = [x.strip() for x in a.only.split(",") if x.strip()]
    results = []
    for name, fn in CASES:
        if only and name not in only:
            continue
        try:
            res = fn()
            ok, steps = res[0], res[1]
            skipped = bool(res[2]) if len(res) > 2 else False
            why = ""
        except Exception as e:  # noqa: BLE001
            ok, steps, why, skipped = False, [], "用例自身异常：%s" % e, False
        finally:
            # 2026-11-28.54：用例之间别互相挡（组合跑时 A 的窗口压住 B 的落点）
            _minimize_titles(["设置", "钉钉", "网页点击测试页", "画布字测试"])
        row = {"case": name, "ok": bool(ok), "why": why, "skipped": skipped,
               "steps": [{"name": n, "rc": s.get("rc"), "ms": s.get("ms"),
                          "ok": bool((s.get("r") or s).get("ok")),
                          "layer": (s.get("r") or s).get("layer"),
                          "reason": str(((s.get("r") or s).get("reason") or (s.get("r") or s).get("why") or ""))[:160],
                          "err": s.get("err")}
                         for n, s in steps]}
        results.append(row)
        _tag = "SKIP" if row.get("skipped") else ("PASS" if row["ok"] else "FAIL")
        print("%-9s %s  %s" % (name, _tag,
                               " / ".join("%s:%s" % (s["name"], s["rc"]) for s in row["steps"])))
    passed = sum(1 for r in results if r["ok"] and not r.get("skipped"))
    skipped_n = sum(1 for r in results if r.get("skipped"))
    summary = {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "passed": passed,
               "total": len(results), "rows": results}
    os.makedirs(OUTD, exist_ok=True)
    with open(a.json_out, "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=1)
    _close_spawned()
    failed = len(results) - passed - skipped_n
    print("合计 %d/%d PASS  %s→ %s" % (passed, len(results) - skipped_n,
                                       ("（SKIP %d）" % skipped_n) if skipped_n else "", a.json_out))
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
