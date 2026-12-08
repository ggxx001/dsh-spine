# 弧.py —— 反射弧注册与执行：一条弧 = 触发条件 + 步骤链 + 成功判据（数据在 弧.json）
# 用法: python 弧.py --list | python 弧.py <弧名> [--dry]
import sys, os, json, time, subprocess

# ==== DPI 感知（2026-11-20 知鱼知乐补）：保证坐标与截图同坐标系 ====
try:
    import ctypes as _dpi_ct
    try:
        _dpi_ct.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        _dpi_ct.windll.user32.SetProcessDPIAware()
except Exception:
    pass
# ==== DPI 结束 ====
HERE = os.path.dirname(os.path.abspath(__file__))
PY = r"C:\Users\28579\AppData\Local\Programs\Python\Python311\python.exe"
BASE = r"D:\嘎嘎大鱼"
SHOTS = os.path.join(BASE, "训练", "ui-detect", "shots", "_手眼")
ARCS = os.path.join(HERE, "弧.json")
ENV = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
NO_WIN = 0x08000000
# 2026-11-24（审计 #2）：原来 rc=3（STOP 急停）也进「等让位闸松了再试 3 次」的重试循环。
# click/type/drag/rclick/dbl 不是幂等的——STOP 之后 blindly 重试就是"刹车又自己踩回去"。
# 现在只有只读步骤允许重试；动手步骤 rc=3 直接停，交给人看。
NON_IDEMPOTENT = ("click", "type", "drag", "rclick", "dbl", "key", "scroll", "seq", "arc")

def log(m): print(m, flush=True)

# ==== 恢复链（2026-11-28 recovery）：失败分类→策略→放弃，失败路径接上 恢复.py ====
try:
    import 恢复 as _恢复
except Exception:
    _恢复 = None


def _recover_log(ev, kind, st_text, reason, target=None, step=None, evidence_path=""):
    """弧失败收口：分类 + 统一回执 + 记日志。ev 是脊髓回执 dict（可能带 state/effect 等）。"""
    if _恢复 is None:
        return
    cls = _恢复.classify(ev)
    pol = _恢复.retry_policy(cls, kind, st_text)
    rec = _恢复.receipt(cls, ok=False, reason=reason or ev.get("why") or ev.get("note") or "失败",
                        next=" → ".join(pol["plan"]), evidence_path=evidence_path or ev.get("evidence_dir") or "",
                        human_required=pol["human_required"], target=target, step=step, kind=kind, tracker=None)
    log(json.dumps(rec, ensure_ascii=False))

def ps1(cmd, timeout=120, env=None):
    return subprocess.run(["pwsh", "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass", "-Command", cmd],
                          capture_output=True, text=True, encoding="utf-8", errors="replace",
                          env=(env or ENV), creationflags=NO_WIN, timeout=timeout)

# ==== 2026-11-24（t27）启动应用时剥掉 ELECTRON_RUN_AS_NODE ====
# DSH 自己的进程环境里带 ELECTRON_RUN_AS_NODE=1；Electron 应用（xTool Studio、豆包）继承后
# 会被当成 plain Node 跑，1.5 秒内静默退出、没有窗口 → wait_process 等 32s 超时。
# 2026-11-24 21:14 实测：清掉这个变量后 xTool 2.0s 出窗、豆包立刻连上已有实例。
LAUNCH_ENV = {k: v for k, v in ENV.items() if k.upper() not in ("ELECTRON_RUN_AS_NODE", "ELECTRON_NO_ATTACH_CONSOLE")}

# ==== 2026-11-24（t28）每弧一个唯一临时文件 ====
# Win11 记事本是单进程多标签：弧 launch 的新记事本会并进她已有的 pid，标题一样就分不清谁是谁。
# 现在 launch 带一个先建好的唯一文件（_tmp\spine-np-<时:分:秒>-<pid>.txt），
# 标题就是文件名 → wait_window / window close 只按这个唯一标题匹配，弧结束删文件。
TMP_DIR = os.path.join(BASE, "_tmp")
TMP_STEM = ""
TMP_FILES = []


def _tmp_begin():
    global TMP_STEM, TMP_FILES
    TMP_STEM = "spine-np-" + time.strftime("%H%M%S") + "-" + str(os.getpid() % 1000)
    TMP_FILES = []
    try:
        os.makedirs(TMP_DIR, exist_ok=True)
    except Exception:
        pass
    return TMP_STEM


def _tmp_make():
    """建一个空临时文件并返回路径（先建好再交给 notepad，标题才是文件名，不是「无标题」）。"""
    p = os.path.join(TMP_DIR, TMP_STEM + ".txt")
    with open(p, "w", encoding="utf-8") as f:
        f.write("")
    TMP_FILES.append(p)
    return p


def _tmp_cleanup():
    for p in list(TMP_FILES):
        try:
            if os.path.exists(p):
                os.remove(p)
        except Exception:
            pass
    del TMP_FILES[:]


def _tmp_resolve(obj):
    """步骤里的 {TMP} 换成这次弧的唯一 stem（str/list/dict 递归）。"""
    if isinstance(obj, str):
        return obj.replace("{TMP}", TMP_STEM)
    if isinstance(obj, list):
        return [_tmp_resolve(x) for x in obj]
    if isinstance(obj, dict):
        return {k: _tmp_resolve(v) for k, v in obj.items()}
    return obj

def win_ps(code):
    return ps1(code)

ENUM = r"""Add-Type -Namespace W -Name U -MemberDefinition '[DllImport("user32.dll")] public static extern bool EnumWindows(EnumWindowsProc f, IntPtr l); public delegate bool EnumWindowsProc(IntPtr h, IntPtr l); [DllImport("user32.dll")] public static extern int GetWindowText(IntPtr h, System.Text.StringBuilder s, int n); [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);'; $script:hits=@(); $cb=[W.U+EnumWindowsProc]{ param($h,$l); $sb=New-Object System.Text.StringBuilder 256; [void][W.U]::GetWindowText($h,$sb,256); if($sb.ToString() -like $env:ARC_PAT -and [W.U]::IsWindowVisible($h)){ $script:hits += $sb.ToString() }; return $true }; [void][W.U]::EnumWindows($cb,[IntPtr]::Zero); $script:hits | ConvertTo-Json -Compress"""

PYWIN_WAIT = r'''
import ctypes, sys, time
from ctypes import wintypes as wt
u = ctypes.WinDLL("user32", use_last_error=True)
k = ctypes.WinDLL("kernel32", use_last_error=True)
k.OpenProcess.restype = wt.HANDLE
k.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
u.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
u.IsWindowVisible.argtypes = [wt.HWND]
PROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

def exe_of(pid):
    h = k.OpenProcess(0x1000, False, pid)
    if not h:
        return ""
    b = ctypes.create_unicode_buffer(600); n = wt.DWORD(600)
    ok = k.QueryFullProcessImageNameW(h, 0, b, ctypes.byref(n))
    k.CloseHandle(h)
    return b.value.split(chr(92))[-1].lower() if ok else ""

def find(want):
    hit = []
    def cb(h, l):
        if not u.IsWindowVisible(h):
            return True
        pid = wt.DWORD(); u.GetWindowThreadProcessId(h, ctypes.byref(pid))
        if want not in exe_of(pid.value):
            return True
        n = u.GetWindowTextLengthW(h)
        if n <= 0:
            return True
        b = ctypes.create_unicode_buffer(n + 1); u.GetWindowTextW(h, b, n + 1)
        t = b.value.strip()
        if t and not t.lower().startswith(("default ime", "msctfime")):
            hit.append(t)
        return True
    u.EnumWindows(PROC(cb), 0)
    return hit[0] if hit else ""

tries = int(sys.argv[1]); gap = float(sys.argv[2]); want = sys.argv[3].lower()
if want.endswith(".exe"):
    want = want[:-4]
for _ in range(max(1, tries)):
    t = find(want)
    if t:
        print(t); sys.exit(0)
    time.sleep(gap)
sys.exit(1)
'''
PYWIN_CLOSE = r'''
import ctypes, subprocess, sys, time
from ctypes import wintypes as wt
u = ctypes.WinDLL("user32", use_last_error=True)
k = ctypes.WinDLL("kernel32", use_last_error=True)
k.OpenProcess.restype = wt.HANDLE
k.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
u.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
u.IsWindowVisible.argtypes = [wt.HWND]
u.IsWindow.argtypes = [wt.HWND]
u.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
PROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

def pid_of(h):
    pid = wt.DWORD(); u.GetWindowThreadProcessId(h, ctypes.byref(pid)); return pid.value

want = sys.argv[1].lower()
hits = []
def cb(h, l):
    if not u.IsWindowVisible(h):
        return True
    n = u.GetWindowTextLengthW(h)
    if n <= 0:
        return True
    b = ctypes.create_unicode_buffer(n + 1); u.GetWindowTextW(h, b, n + 1)
    if want in b.value.lower():
        hits.append((h, b.value, pid_of(h)))
    return True
u.EnumWindows(PROC(cb), 0)
if not hits:
    print("NO_WINDOW"); sys.exit(1)
for h, t, pid in hits:
    u.PostMessageW(h, 0x0010, 0, 0)
time.sleep(0.9)
left = [(h, t, pid) for h, t, pid in hits if u.IsWindow(h)]
for h, t, pid in left:
    subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True)
print(("CLOSED_WIN32" if not left else "CLOSED_WIN32_KILL") + " " + str(len(hits)))
'''

def close_window_by_title(title):
    try:
        r = subprocess.run([PY, "-c", PYWIN_CLOSE, title], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", env=ENV, creationflags=NO_WIN, timeout=60)
        return "CLOSED_WIN32" in (r.stdout or "")
    except Exception as e:
        log("  close_window_by_title 兜底失败：%s" % e)
        return False

def wait_process_by_exe(exe, tries=40, gap=0.8):
    try:
        r = subprocess.run([PY, "-c", PYWIN_WAIT, str(tries), str(gap), exe],
                           capture_output=True, text=True, encoding="utf-8", errors="replace",
                           env=ENV, creationflags=NO_WIN, timeout=max(30, tries * gap + 20))
        t = (r.stdout or "").strip().splitlines()
        return t[0].strip() if t else None
    except Exception as e:
        log("  wait_process_by_exe 兜底失败：%s" % e)
        return None

def find_window(pattern):
    env = dict(ENV, ARC_PAT=("*" + pattern + "*"))
    out = subprocess.run(["pwsh", "-NoProfile", "-Command", ENUM], capture_output=True, text=True,
                         encoding="utf-8", errors="replace", env=env, creationflags=NO_WIN, timeout=60)
    txt = (out.stdout or "").strip()
    return txt if txt and txt != "[]" else None

def snapshot(tag="arc"):
    os.makedirs(SHOTS, exist_ok=True)
    p = os.path.join(SHOTS, "arc_%s_%s.png" % (tag, time.strftime("%H%M%S")))
    code = "from PIL import ImageGrab; ImageGrab.grab(all_screens=True).save(r'%s')" % p
    subprocess.run([PY, "-c", code], capture_output=True, env=ENV, creationflags=NO_WIN, timeout=60)
    return p

STOP_PATH = os.path.join(HERE, "STOP")

# ==== 2026-11-24（t14）突发阻挡：动手前统一过一遍（弹窗/卡顿/遮挡/焦点/安全桌面/后台框）====
# 默认开；SPINE_BLOCKER=0 一键回退到旧行为（只有 查弹窗.py 那层白名单拦截）。
BLOCKER_ON = (os.environ.get("SPINE_BLOCKER", "1") != "0")
BLOCKER_SCRIPT = os.path.join(HERE, "突发阻挡.py")
BLOCKER_KINDS = ("key", "type", "scroll", "click", "window", "drag", "rclick", "dbl")


def blocker_clear(st, kind, dry=False):
    """动手前的最后一关。返回 (ok, phase, detail)；ok=False → 必须停链报人。"""
    chk = [PY, BLOCKER_SCRIPT, "clear", "--json"]
    tgt = st.get("target") or st.get("title") or ""
    if isinstance(tgt, list):
        tgt = tgt[0] if tgt else ""
    if tgt:
        chk += ["--target", str(tgt)]
    if st.get("x") is not None and st.get("y") is not None:
        chk += ["--point", "%d,%d" % (int(st["x"]), int(st["y"]))]
    if st.get("irreversible"):
        chk += ["--irreversible"]
    if dry:
        chk += ["--dry"]
    try:
        r = subprocess.run(chk, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           env=ENV, creationflags=NO_WIN, timeout=40)
    except Exception as e:
        # 阻挡模块自己坏了，不许因此假装「可以动」也不许因此停链：记下来继续，风险留给上层的 gate
        return True, "", "blocker 调用异常（不阻断）：%r" % e
    try:
        info = json.loads((r.stdout or "").strip() or "{}")
    except Exception:
        info = {}
    ph = info.get("phase") or ""
    det = "；".join(info.get("actions") or [])[:160]
    if r.returncode == 3:
        return False, ph or "blocker", det or (r.stdout or "")[:160]
    return True, ph, det


def blocker_after(st, kind):
    """步后只读复查（2026-11-24 t14，captain 要求「每步前后」）：只对会动界面的步骤，
    只记录不重试——动作本身失败与「步后立刻被挡」要能分开归因。"""
    if not BLOCKER_ON or kind not in ("click", "key", "type", "scroll"):
        return ""
    chk = [PY, BLOCKER_SCRIPT, "probe", "--json"]
    want = st.get("target") or st.get("title") or ""
    if isinstance(want, list):
        want = want[0] if want else ""
    if want:
        chk += ["--target", str(want)]
    try:
        r = subprocess.run(chk, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           env=ENV, creationflags=NO_WIN, timeout=20)
        info = json.loads((r.stdout or "").strip() or "{}")
    except Exception:
        return ""
    bad = []
    if info.get("hung"):
        bad.append("hung")
    if info.get("minimized"):
        bad.append("minimized")
    ftitle = str((info.get("fg") or {}).get("title") or "")
    th = int((info.get("target") or {}).get("hwnd") or 0)
    key = str(want).replace("：", ":").split(":")[0][:8] if want else ""
    # 目标窗口不存在时 fg≠目标 是正常现象（这一步的 launch 还没发生），不报噪声
    if th and key and ftitle and key not in ftitle:
        bad.append("fg=%s" % ftitle[:40])
    return "；".join(bad)


def _state_ok(st):
    """这一步执行完之后应该成立的状态，现在还在不在？（只读）"""
    exp = st.get("expect")
    if exp:
        try:
            rv = subprocess.run([PY, os.path.join(HERE, "验.py"), exp, "--timeout", "0"],
                                capture_output=True, text=True, encoding="utf-8", errors="replace",
                                env=ENV, creationflags=NO_WIN, timeout=30)
            return rv.returncode == 0
        except Exception:
            return True
    ttl = st.get("title")
    if ttl:
        titles = ttl if isinstance(ttl, list) else [ttl]
        for t in titles:
            try:
                if find_window(t):
                    return True
            except Exception:
                pass
        return False
    return True


def plan_resume(steps, start):
    """续跑前重定位（2026-11-24 captain：13/13「从断点硬续」全失败）。
    规则：断点前最近的 launch/wait_window/wait_process 是状态锚点；从锚点往断点复查，
    第一个不成立的地方就是要接的地方——不成立的是锚点就从锚点重做，是普通步就退回锚点。
    返回 (from_step, why)。"""
    anchors = [i for i, s in enumerate(steps, 1)
               if s.get("do") in ("launch", "wait_window", "wait_process")]
    cand = [a for a in anchors if a < start]
    if not cand:
        return start, "断点前没有状态锚点，按原步号接"
    a = cand[-1]
    for i in range(a, start):
        s = steps[i - 1]
        if s.get("do") in ("launch", "wait_window", "wait_process") and not _state_ok(s):
            return i, "第 %d 步(%s)的状态不成立了，从它重做" % (i, s.get("do"))
    for i in range(a, start):
        if not _state_ok(steps[i - 1]):
            return a, "第 %d 步的状态不成立，退回最近锚点 %d" % (i, a)
    return start, "前序状态都在，从断点 %d 接" % start


def stop_requested():
    """急停：只要这个文件存在就停。她或我随时 touch 一下就刹车（2026-11-22）。"""
    return os.path.exists(STOP_PATH)


def gate_allows(wait_seconds=12):
    """通用让位闸：她在动键鼠就等一会儿，仍不让就返回 False（整条弧停）。
    2026-11-22：原来只有 click 走 点到位 才带闸，key/type/scroll 那些没统一问闸门。"""
    for i in range(max(1, int(wait_seconds))):
        r = subprocess.run([PY, os.path.join(HERE, "闸门.py"), "check"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace",
                           env=ENV, creationflags=NO_WIN, timeout=20)
        if r.returncode == 0:
            return True
        if i == 0:
            log("  让位：她正在用键鼠，等一等（最多 %ds）" % wait_seconds)
        time.sleep(1)
    return False


# 2026-11-26（25.17 之后）：给每步加「效果」观察值——点完界面到底变没变。
# 和 脊髓统.py 的 effect 同义（screen/none），只是这里用坐标点击/键/滚轮，回执里没有 effect 字段。
_EFFECT_KINDS = ("click", "window", "type", "key", "scroll")


# 2026-11-26 第三版（三版才稳，前两版的坑都留着当记录）：
#  v1 md5 比前后两块图 → 记事本光标每 0.5 秒闪一次，空按 ESC 也判成 screen。
#  v2 灰度平均差 + 阈值 1.5 → 全屏量的时候打字只占千分之几像素，打 11 个字判成 none（假失败）。
#  v3 改成「变了的像素个数」：光标 32 px 远不到门槛，打字 11 个字约 1200 px 过门槛，换页几十万 px。
#  区域也改小：有坐标取 160×120，没有就取前台窗口，量不到再全屏。
_EFFECT_PX = int(os.environ.get("SPINE_EFFECT_PX", "120"))


def _fg_box():
    """前台窗口矩形；拿不到返回 None（再退全屏）。"""
    try:
        import ctypes
        from ctypes import wintypes
        u = ctypes.windll.user32
        h = u.GetForegroundWindow()
        if not h:
            return None
        r = wintypes.RECT()
        if not u.GetWindowRect(int(h), ctypes.byref(r)):
            return None
        if r.right - r.left < 16 or r.bottom - r.top < 16:
            return None
        return (r.left, r.top, r.right, r.bottom)
    except Exception:
        return None


def _grab_gray(box=None):
    """截一块（box=None 时全屏）转灰度。返回 PIL 图或 None。"""
    try:
        from PIL import ImageGrab
        im = ImageGrab.grab(bbox=box, all_screens=True) if box else ImageGrab.grab(all_screens=True)
        return im.convert("L")
    except Exception:
        return None


def _gray_diff(a, b):
    """两张同尺寸灰度图里「变了多少个像素」（差值 >16 才算变）。量不到返回 (None, 0)。"""
    try:
        from PIL import ImageChops
        if a is None or b is None or a.size != b.size:
            return None, 0
        d = ImageChops.difference(a, b)
        # 轻微压缩/抗锯齿噪声不算变化：差值 ≤16 归零
        m = d.point(lambda v: 255 if v > 16 else 0)
        hist = m.histogram()
        return hist[255], d.size[0] * d.size[1]
    except Exception:
        return None, 0


def _effect_box(st):
    """点击/输入类步骤：取动作中心附近 160×120 的小块；没有坐标就全屏。"""
    try:
        if st.get("x") is not None and st.get("y") is not None:
            x, y = int(st["x"]), int(st["y"])
            return (x - 80, y - 60, x + 80, y + 60)
    except Exception:
        pass
    return None


def _effect_judge(box, img0, timeout_ms=900, need=None):
    """回 (effect, px)：screen=画面真的变了，none=没变，unknown=量不到。不看 expect。
    坑：box 必须在动作前定好、和 img0 用同一个——否则前后截的区域不同尺寸，比不了。"""
    if img0 is None or os.environ.get("SPINE_EFFECT", "1") == "0":
        return "unknown", None
    step_ms = 150
    waited = 0
    best = 0
    while True:
        img1 = _grab_gray(box)
        px, area = _gray_diff(img0, img1)
        if px is None:
            return "unknown", None
        best = max(best, px)
        if px >= (need or _EFFECT_PX):
            return "screen", px
        if waited >= timeout_ms:
            return "none", best
        time.sleep(step_ms / 1000.0)
        waited += step_ms


def _locate_tpl(tpl):
    """弧 click 重试用：按模板重新定位，命中返回 box 中心，否则 None（与 序列.py locate 同源）。"""
    try:
        out = subprocess.run([PY, os.path.join(HERE, "手眼.py"), "see", str(tpl)],
                             capture_output=True, text=True, encoding="utf-8", errors="replace",
                             creationflags=NO_WIN, timeout=60)
        for line in (out.stdout or "").splitlines():
            line = line.strip()
            if line.startswith("{"):
                d = json.loads(line)
                if d.get("ok") and d.get("box"):
                    bx, by, bw, bh = d["box"]
                    return (bx + bw // 2, by + bh // 2)
    except Exception:
        pass
    return None


def _arc_body_pass(name, dry=False, start=1):
    with open(ARCS, encoding="utf-8") as f: data = json.load(f)
    arc = next((a for a in data.get("arcs", []) if a.get("name") == name), None)
    if not arc: log("没有这条弧：" + name); return {"rc": 2, "step": 0}
    log("弧：%s（%s）%s" % (name, arc.get("trigger", ""), "  [careful]" if arc.get("careful") else ""))
    steps = arc.get("steps", [])
    # 2026-11-24：给整条弧一个 seq id，并逐步告诉子进程「第几步/共几步/上一步成不成」。
    # 这样 训练\ui-detect\真实事件 里的每个点击都能按序列聚合：失败在第几步、链断后还能不能续。
    SEQ_ID = "%s#%s" % (name, time.strftime("%Y%m%d-%H%M%S"))
    os.environ["SPINE_SEQ"] = SEQ_ID
    os.environ["SPINE_TOTAL"] = str(len(steps))
    _prev_ok = ""
    launched_pid = 0
    # 2026-11-19 真分支：careful 每步先等界面稳定（防在动画中间点）
    MODE = os.environ.get("SHRE_MODE", "fast")
    arc_careful = MODE == "careful" or bool(arc.get("careful"))
    # 2026-11-24（t11 扰动实验）：允许从第 N 步续跑（链断后测「能不能续」而不是整弧重跑）
    # 2026-11-28：跨步恢复从失败步续跑时，由外层把 start 传进来（此前只认 SPINE_ARC_FROM）
    START = int(start) if start and int(start) > 1 else int(os.environ.get("SPINE_ARC_FROM") or 1)
    PERTURB_CMD = os.environ.get("SPINE_PERTURB_CMD") or ""
    PERTURB_PLAN = (os.environ.get("SPINE_PERTURB_PLAN") or "").split(",")
    # 2026-11-24（t14）：续跑不再「从第 N 步硬跑」。先重定位前序状态，再决定从哪步接；
    # 并且续跑时不重放扰动——扰动按固定索引重放，会在同一步再断一次（13/13 全失败的机械原因之一）。
    if START > 1:
        _s2, _why = plan_resume(steps, START)
        log("  续跑重定位：断点 %d → 从第 %d 步接（%s）" % (START, _s2, _why))
        START = _s2
        PERTURB_CMD = ""
    for i, st in enumerate(steps, 1):
        if i < START:
            continue
        st = _tmp_resolve(st)   # t28：{TMP} → 本次弧的唯一文件名
        # 2026-11-22：每步先看急停标志，再过让位闸——控制自如的前提是「随时能停、不抢她的键鼠」
        if stop_requested():
            log("  见到 STOP 文件，整条弧停下（删掉 %s 才能继续）" % STOP_PATH)
            _recover_log({"stopped": True, "why": "STOP 文件存在：弧停下"}, kind0, json.dumps(st, ensure_ascii=False),
                         "STOP 文件存在：弧停下", target=None, step=i)
            return {"rc": 3, "step": i, "kind": kind0, "st": st, "note": "STOP 文件存在：弧停下", "effect": "none"}
        kind0 = st.get("do")
        if kind0 not in ("wait", "verify", "wait_window", "wait_process", "launch") and not dry:
            if not gate_allows():
                log("  让位闸一直不放行，整条弧停下（她还在用键鼠）")
                _recover_log({"why": "让位闸一直不放行"}, kind0, json.dumps(st, ensure_ascii=False),
                             "让位闸一直不放行", target=None, step=i)
                return {"rc": 3, "step": i, "kind": kind0, "st": st, "note": "让位闸一直不放行", "effect": "none"}
        # 2026-11-24（t11 扰动实验）：步与步之间随机注入一次扰动（只在显式要求时开，
        # 由 随机链实验.py 通过 env 传进来；扰动本身也由它落 arc_perturb 事件）。
        if i > 1 and PERTURB_CMD:
            kind_p = PERTURB_PLAN[i - 2] if (i - 2) < len(PERTURB_PLAN) and PERTURB_PLAN[i - 2] else "random"
            try:
                subprocess.run([PY, PERTURB_CMD, "--inject", kind_p, "--step", str(i)],
                               capture_output=True, text=True, encoding="utf-8", errors="replace",
                               env=ENV, creationflags=NO_WIN, timeout=60)
            except Exception:
                pass
        if arc_careful and st.get("do") in ("type", "key"):   # 弧只有 type/key 这两种会动界面
            log("  [careful] 等界面稳定…")
            subprocess.run([PY, os.path.join(HERE, "手眼.py"), "stable"], capture_output=True, creationflags=0x08000000, timeout=60)
        kind = st.get("do")
        t0 = time.time()
        ok = True; note = ""
        # 动手前先量一次画面（只对会动界面的步骤）：步后拿它判断「到底有没有效果」
        _eff_box = (_effect_box(st) or _fg_box()) if (kind in _EFFECT_KINDS and not dry) else None
        _eff_h0 = _grab_gray(_eff_box) if _eff_box else None
        os.environ["SPINE_STEP"] = str(i)
        os.environ["SPINE_PREV_OK"] = _prev_ok
        # ==== 2026-11-20 弹窗拦截 → 2026-11-24（t14）升级成「突发阻挡」全检 ====
        # 六类：未知框/白名单框/应用确认框（绝不自动）/卡顿/遮挡/焦点被抢，另加安全桌面、后台框留痕。
        blocker_phase = ""
        if BLOCKER_ON and kind in BLOCKER_KINDS:
            okb, blocker_phase, det = blocker_clear(st, kind, dry=dry)
            if not okb:
                log("  突发阻挡（%s），整段停下：%s" % (blocker_phase, det))
                _recover_log({"why": "突发阻挡（%s）" % blocker_phase, "blocker": blocker_phase}, kind,
                             json.dumps(st, ensure_ascii=False), "突发阻挡（%s）：%s" % (blocker_phase, det),
                             target=None, step=i)
                try:
                    import 真实事件
                    真实事件.record("arc_break", arc.get("name", name), st.get("x"), st.get("y"),
                                    None, None, None,
                                    {"step_kind": kind, "blocker": blocker_phase, "note": det[:120]},
                                    None, False, "blocker:%s %s" % (blocker_phase, det[:160]), 0.0)
                except Exception:
                    pass
                return 1
            if blocker_phase and blocker_phase != "bg_dialog":
                log("  突发阻挡已处置：%s ｜ %s" % (blocker_phase, det))
        if kind == "launch":
            cmd = "'" + st["path"] + "'"
            args = st.get("args")
            if st.get("tmpfile") and not args:
                args = _tmp_make()   # t28：先建唯一空文件，标题=唯一文件名
                log("  临时文件：%s" % args)
            if args: cmd += " -ArgumentList '" + args + "'"
            # t27（2026-11-24）：Start-Process 默认继承本进程 cwd，SAI 这类启动器要靠 cwd 找自己的 sai2.exe，
            # 不带 cwd 会弹「无法启动指定的应用程序」（实测 sai.exe rc 正常但只出错误框）。
            wd = st.get("cwd") or os.path.dirname(st["path"])
            wd_arg = (" -WorkingDirectory '" + wd + "'") if wd else ""
            r = ps1("Start-Process -FilePath " + cmd + wd_arg + " -PassThru | ForEach-Object { $_.Id }", env=LAUNCH_ENV)
            ok = r.returncode == 0; note = "launch " + st["path"]
            try:
                launched_pid = int(((r.stdout or "").strip() or "0").splitlines()[0])
            except Exception:
                launched_pid = 0
            # t18（2026-11-24）：落归属记录，弧结束的 finally 与 收尾清扫.py 靠它只关「我们自己起的」
            if launched_pid:
                try:
                    import 卫生
                    卫生.record_launch(launched_pid, st["path"],
                                       title=(TMP_STEM + ".txt") if st.get("tmpfile") else "",
                                       run_id=os.environ.get("SPINE_RUN_ID", ""))
                except Exception:
                    pass
        elif kind == "wait_window":
            hits = None
            titles = st["title"] if isinstance(st.get("title"), list) else [st.get("title")]
            for _ in range(int(st.get("tries", 20))):
                for ttl in titles:
                    hits = find_window(ttl)
                    if hits: break
                if hits: break
                time.sleep(0.7)
            ok = bool(hits); note = "window " + str(titles)[:60] + " -> " + str(hits)[:60]
            # t28：Win11 记事本单实例——launch 返回的多是启动器 pid（随即退出），真正的窗口并进她已有的进程。
            # 用唯一标题找回真实 pid 并补一条归属记录，卫生收尾/巡扫才知道「这个 pid 里有我们的窗口」。
            if ok and launched_pid:
                try:
                    import 卫生
                    if not 卫生.alive(launched_pid):
                        for _h, _p, _t in 卫生.find_by_title(titles):
                            if _p and _p != launched_pid:
                                卫生.record_launch(_p, st.get("path") or "", title=_t[:80],
                                                   run_id=os.environ.get("SPINE_RUN_ID", ""))
                                break
                except Exception:
                    pass
        elif kind == "wait_process":
            # 按 exe 名等「有可见窗口」的进程，并把真实标题学回来（写回 弧.json）
            exe = st["exe"]
            proc_ps = (
                "$p = Get-Process -Name '" + exe + "' -ErrorAction SilentlyContinue | Where-Object { $_.MainWindowHandle -ne 0 }; "
                "if ($p) { $p | ForEach-Object { $_.MainWindowTitle } | Select-Object -First 1 } else { 'NONE' }"
            )
            title = None
            # 先给 PS 那条 4 次机会（对普通 Win32 应用够用），再立刻换 EnumWindows，别把 32s 全耗在必然返回 NONE 的路上
            for _ in range(min(int(st.get("tries", 40)), 4)):
                r = ps1(proc_ps)
                out0 = ((r.stdout or "") + "").strip()
                if out0 and out0 != "NONE":
                    title = out0.splitlines()[0].strip()
                    break
                time.sleep(0.8)
            if not title:
                # t27（2026-11-24）：Electron 应用（豆包）的窗口在 Get-Process 里 MainWindowHandle 常为 0，
                # 上面那条 PS 永远返回 NONE。改用 EnumWindows 按「属主进程 exe 名」找可见窗口。
                title = wait_process_by_exe(exe, int(st.get("tries", 40)), 0.8)
            ok = bool(title)
            note = "process " + exe + " -> " + str(title)[:50]
            if ok and st.get("learn", True) and arc:
                try:
                    with open(ARCS, encoding="utf-8") as f: d = json.load(f)
                    for a in d.get("arcs", []):
                        if a.get("name") == name:
                            for s2 in a.get("steps", []):
                                if s2.get("do") == "wait_window" and not s2.get("_learned"):
                                    s2["title"] = title; s2["_learned"] = True
                    with open(ARCS, "w", encoding="utf-8") as f: json.dump(d, f, ensure_ascii=False, indent=1)
                except Exception:
                    pass
        elif kind == "window":
            # 窗口级动作走语义（按名字点），不靠坐标：maximize / restore / close / focus
            win = st.get("window"); act0 = st.get("action", "maximize")
            name_map = {"maximize": "最大化", "restore": "还原", "close": "关闭", "minimize": "最小化"}
            target = name_map.get(act0, act0)
            pid_args = ["--pid", str(launched_pid)] if launched_pid else []
            try:
                r2 = subprocess.run([PY, os.path.join(HERE, "语义.py"), "click"] + pid_args + ["--window", win, "--name", target],
                                    capture_output=True, text=True, encoding="utf-8", errors="replace",
                                    env=ENV, creationflags=NO_WIN, timeout=60)
                blob2 = ((r2.stdout or "") + (r2.stderr or "")).strip()
                ok = '"clicked": true' in blob2
                note = "window %s -> %s %s" % (win, target, blob2[-80:])
            except subprocess.TimeoutExpired:
                # 2026-11-26：Notepad(Win11) 的标题栏按钮走 UIA InvokePattern 实测要 61s+，
                # 以前这里直接抛异常把整条弧打断。改成记一步失败，弧按既有规则收尾。
                ok = False
                note = "window %s -> %s 超时（语义.py 60s 未返回）" % (win, target)
        elif kind == "gate":
            plat = st.get("platform", "bili")
            r = subprocess.run([PY, os.path.join(HERE, "发布门禁.py"), plat], capture_output=True, text=True,
                               encoding="utf-8", errors="replace", env=ENV, creationflags=NO_WIN, timeout=300)
            blob = ((r.stdout or "") + (r.stderr or "")).strip()
            # 不只是「能不能发」，还要求门禁真的读到了页面（有 missing 字段）；
            # 读不到页面 ≠ 缺材料，不能算通过
            info = None
            for line in blob.splitlines():
                line = line.strip()
                if line.startswith("{"):
                    try: info = json.loads(line)
                    except Exception: pass
            readable = bool(info) and ("missing" in info)
            passed = ("可以发" in blob)
            expect = bool(st.get("expect_pass", True))
            ok = readable and (passed == expect)
            note = "gate %s readable=%s -> %s" % (plat, readable, (blob.splitlines()[-1][:50] if blob else "no output"))
        elif kind == "snapshot":
            note = "shot " + snapshot(name)
        elif kind == "close_own":
            # t28：按唯一标题精确关「我们自己的」窗（记事本单实例多标签），只发 WM_CLOSE、绝不 kill 属主进程；
            # 标题带 * 的未保存窗不碰（关它会弹保存框＝替她做决定）
            want = st.get("title") or TMP_STEM
            try:
                import 卫生
                all_hits = 卫生.find_by_title(want)
                hits = [x for x in all_hits if not 卫生.is_unsaved(x[2])]
                if not dry:
                    for h, _p, _t in hits:
                        卫生.close_hwnd(h)
                time.sleep(0.4)
                left = [x for x in 卫生.find_by_title(want) if not 卫生.is_unsaved(x[2])]
                ok = bool(hits) and not left
                note = "close_own %s -> 关 %d 个，跳未保存 %d，剩 %d" % (want, len(hits), len(all_hits) - len(hits), len(left))
            except Exception as _e:
                ok = False
                note = "close_own 异常：%r" % _e
        elif kind == "close_window":
            # 2026-11-19 修：title 可能是列表（wait_window 支持列表，这里也必须支持），否则 subprocess 收到 list 报 TypeError
            t0 = time.time()
            titles0 = st.get("title")
            if not isinstance(titles0, list): titles0 = [titles0]
            closed = False; how = ""
            for ttl in titles0:
                rr = subprocess.run(["pwsh", "-NoProfile", "-File", os.path.join(HERE, "_close_by_title.ps1"), "-Title", str(ttl)],
                                    capture_output=True, text=True, encoding="utf-8", errors="replace",
                                    env=ENV, creationflags=NO_WIN, timeout=90)
                if "CLOSED" in ((rr.stdout or "") + (rr.stderr or "")):
                    closed = True; how = "ps1"; break
                # t27：Electron 应用（豆包）MainWindowTitle 为空 → ps1 永远 NO_WINDOW，改用 EnumWindows 按标题关
                if close_window_by_title(str(ttl)):
                    closed = True; how = "win32"; break
            ok = closed; note = "close " + "|".join(str(x) for x in titles0) + (" [" + how + "]" if how else "")
        elif kind == "run":
            script = os.path.join(HERE, st.get("script", ""))
            args = st.get("args", [])
            # .py 直接用 Python 跑（2026-11-20 加，方便把校验器接进弧）
            runner = [PY, script] if script.lower().endswith(".py") else ["pwsh", "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass", "-File", script]
            r = subprocess.run(runner + args,
                               capture_output=True, text=True, encoding="utf-8", errors="replace",
                               env=ENV, creationflags=NO_WIN, timeout=300)
            blob_run = (r.stdout or "") + (r.stderr or "")
            exp = st.get("expect")
            ok = (r.returncode == 0) and ((exp in blob_run) if exp else True)
            note = "run " + os.path.basename(script) + " rc=" + str(r.returncode) + ((" 缺「%s」" % exp) if (exp and exp not in blob_run) else (" | " + blob_run.strip()[-60:].replace("\n", " ")))
        elif kind == "key":
            # 2026-11-20 起走 动.py（唯一执行层，带规则闸/脊髓锁/让位闸）
            r = subprocess.run([PY, os.path.join(HERE, "动.py"), "key", st["keys"]],
                               capture_output=True, text=True, encoding="utf-8", errors="replace",
                               env=ENV, creationflags=NO_WIN, timeout=60)
            ok = r.returncode == 0
            note = "key " + st["keys"] + ("" if ok else " rc=%d %s" % (r.returncode, (r.stdout or "").strip()[:80]))
        elif kind == "type":
            r = subprocess.run([PY, os.path.join(HERE, "动.py"), "type", st["text"]],
                               capture_output=True, text=True, encoding="utf-8", errors="replace",
                               env=ENV, creationflags=NO_WIN, timeout=60)
            ok = r.returncode == 0
            note = "type %d chars" % len(st["text"]) + ("" if ok else " rc=%d %s" % (r.returncode, (r.stdout or "").strip()[:80]))
        elif kind == "scroll":
            amt = int(st.get("amount", 3))
            if st.get("dir", "down") == "up":
                amt = -amt
            r = subprocess.run([PY, os.path.join(HERE, "动.py"), "scroll", str(amt)],
                               capture_output=True, text=True, encoding="utf-8", errors="replace",
                               env=ENV, creationflags=NO_WIN, timeout=60)
            r2 = type("X", (), {"returncode": r.returncode})()
            r = r2; ok = r.returncode == 0; note = "scroll" + ("" if ok else " rc=%d" % r.returncode)
        elif kind == "verify":
            # 只验不点：目标状态回读（窗口/控件/数据三层可用 all:& 串起来）
            exp = st.get("expect", "")
            wait_ms = int(st.get("wait", 2000))
            rv = subprocess.run([PY, os.path.join(HERE, "验.py"), exp, "--timeout", str(wait_ms)],
                                capture_output=True, text=True, encoding="utf-8", errors="replace",
                                env=ENV, creationflags=NO_WIN, timeout=(wait_ms / 1000.0) + 20)
            ok = rv.returncode == 0
            note = "verify " + exp[:60] + (" OK" if ok else " FAIL " + ((rv.stdout or "").strip()[:90]))
        elif kind == "click":
            # 坐标点击 + 目标状态回读 + 抑制（走 点到位.py）
            cmd2 = [PY, os.path.join(HERE, "点到位.py"), "--x", str(int(st["x"])), "--y", str(int(st["y"]))]
            if st.get("expect"):
                cmd2 += ["--expect", st["expect"], "--wait", str(int(st.get("wait", 1500)))]
            if st.get("path"):
                cmd2 += ["--path", st["path"]]
            elif arc:
                cmd2 += ["--path", name + "#" + str(i)]
            rc3 = subprocess.run(cmd2, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                 env=ENV, creationflags=NO_WIN, timeout=int(st.get("timeout", 120)))
            ok = rc3.returncode == 0
            note = "click (%d,%d) %s" % (int(st["x"]), int(st["y"]), ((rc3.stdout or "").strip()[:110]))
        elif kind == "expect":
            # 2026-11-28.19：expect = 链自己证明「结果对不对」，不是靠人看屏幕。
            # 写法：{"expect": {"window": "计算器", "text": "显示为 7"}} 或 {"expect": {"window": "计算器", "title": "计算器"}}
            # 判据只有一条：子进程 rc==0；失败归 assertion_failed（结果不对，重试没意义）。
            ex = st.get("expect") or {}
            _wtxt = str(ex.get("text") or "")
            _wwin = str(ex.get("window") or "")
            if _wtxt:
                _args = [PY, os.path.join(HERE, "脊髓统.py"), "verify", "--text", _wtxt]
                if _wwin:
                    _args += ["--window", _wwin]
                if ex.get("exact"):
                    _args += ["--exact"]
                if ex.get("by"):
                    _args += ["--by", str(ex["by"])]
                rv = subprocess.run(_args, capture_output=True, text=True, encoding="utf-8",
                                    errors="replace", env=ENV, creationflags=NO_WIN, timeout=180)
                ok = rv.returncode == 0
                note = (("expect 成立：看到「%s」" if ok else "expect 不成立：没看到「%s」") % _wtxt)
            elif _wwin:
                import 目标 as _T
                _w, _why = _T.pick_window(_wwin)
                ok = bool(_w)
                note = ("expect 成立：窗口在（%s）" % (_w or {}).get("title")) if ok else ("expect 不成立：%s" % _why)
            else:
                ok, note = False, "expect 需要 window 或 text"
        elif kind == "state":
            # 2026-11-28.31：读控件自己的状态，可带期望子集。
            # 写法：{"do":"state","window":"计算器","name":"标准","expect":{"selected":"True"}}
            import 元素状态 as _ES
            import 目标 as _T
            _w, _why = _T.pick_window(st.get("window") or "")
            if not _w:
                ok, note = False, "state 找不到窗口：%s" % _why
            else:
                _c, _cw = _ES.find_control(_w["hwnd"], st.get("name") or "",
                                           budget_ms=int(st.get("budget_ms", 1500)))
                if _c is None:
                    ok, note = False, "state 找不到控件：%s" % _cw
                else:
                    _snap = _ES.state_of(_c)
                    _exp = st.get("expect") or {}
                    ok, _bad = _ES.match_expect(_snap, _exp)
                    note = ("state 成立 %s" % _snap) if ok else ("state 不成立：%s（快照 %s）" % (_bad, _snap))
        elif kind == "wait":
            time.sleep(float(st.get("seconds", 1))); note = "waited"
        else:
            ok = False; note = "未知步骤 " + str(kind)
        # 被让位闸挡下时等一下再试（她刚好在动键鼠）
        gate_retry = 0
        if (not ok) and kind in NON_IDEMPOTENT:
            # 动手步骤失败（含 rc=3 STOP 急停）：不重试。重试只对只读步骤有意义（见 NON_IDEMPOTENT 注释）
            log("  %d 不重试：%s 不是幂等步骤（note=%s）" % (i, kind, str(note)[:80]))
        while (not ok) and kind not in NON_IDEMPOTENT and ("闸门" in note or "gate" in note.lower() or "rc=3" in note) and gate_retry < 3:
            gate_retry += 1
            time.sleep(3)
            r = ps1("& '" + os.path.join(HERE, "动作.ps1") + "' -Action probe")
            if "gate ok=True" in ((r.stdout or "") + (r.stderr or "")):
                if kind == "scroll":
                    r2 = ps1("& '" + os.path.join(HERE, "动作.ps1") + "' -Action scroll -Direction " + st.get("dir", "down") + " -Amount " + str(st.get("amount", 3)))
                    ok = r2.returncode == 0
        # ==== 2026-11-26：effect 观察值 ====
        # 弧里的步骤过去只知道自己 rc=0（动作发出去了），不知道界面有没有反应。
        # 这里量前后画面：screen=变了 / none=没变 / unknown=量不到。
        # 只有步骤显式写了 expect_effect 才当判据用（默认只记录，不改结论）——
        # 因为「点一个已选中的页签」本来就该 none，把 none 一律当失败会误杀。
        # 2026-11-27（keeper）：expect_effect=screen 且 retry_on_none>0 时，点了没效果
        # 会「重新定位再点」——步骤写了 template 就重 locate(template) 点新落点（refind），
        # 没有 template 就退回原坐标再点（same_point）。守 NON_IDEMPOTENT：只在 ok 仍真
        # （点成功但界面没变）时重试，点失败（rc=3 等）不重试。
        effect = "unknown"
        _retry_cnt = 0
        _retry_mode = None
        if _eff_h0 is not None:
            _px_need = int(st.get("effect_px", _EFFECT_PX))
            effect, _eff_px = _effect_judge(_eff_box, _eff_h0, need=_px_need)
            note = note + " ｜effect=" + effect + ("" if _eff_px is None else "(%dpx)" % _eff_px)
            exp_eff = str(st.get("expect_effect") or "").strip()
            _rtry = int(st.get("retry_on_none") or 0)
            _want_screen = exp_eff in ("screen", "change", "any")
            while (ok and _want_screen and effect == "none" and _rtry > 0 and kind == "click"):
                _rtry -= 1
                _retry_cnt += 1
                _rx, _ry = int(st["x"]), int(st["y"])
                _retry_mode = "same_point"
                if st.get("template"):
                    _rpt = _locate_tpl(st["template"])
                    if _rpt:
                        _rx, _ry = _rpt
                        _retry_mode = "refind"
                time.sleep(0.35)
                _eb2 = (_rx - 80, _ry - 60, _rx + 80, _ry + 60)
                _eh2 = _grab_gray(_eb2)
                cmd2 = [PY, os.path.join(HERE, "点到位.py"), "--x", str(_rx), "--y", str(_ry)]
                if st.get("expect"):
                    cmd2 += ["--expect", st["expect"], "--wait", str(int(st.get("wait", 1500)))]
                if st.get("path"):
                    cmd2 += ["--path", st["path"]]
                elif arc:
                    cmd2 += ["--path", name + "#" + str(i)]
                rc3 = subprocess.run(cmd2, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                     env=ENV, creationflags=NO_WIN, timeout=int(st.get("timeout", 120)))
                if rc3.returncode != 0:
                    ok = False
                    note += " ｜重试%d次(%s→%d,%d)点失败 rc=%d" % (_retry_cnt, _retry_mode, _rx, _ry, rc3.returncode)
                    break
                if _eh2 is not None:
                    effect, _eff_px = _effect_judge(_eb2, _eh2, need=_px_need)
                    note += " ｜重试%d次(%s→%d,%d)后 effect=%s" % (_retry_cnt, _retry_mode, _rx, _ry, effect)
                else:
                    note += " ｜重试%d次(%s→%d,%d)" % (_retry_cnt, _retry_mode, _rx, _ry)
            if _retry_cnt:
                note += " ｜retry_mode=%s retried=%d" % (_retry_mode, _retry_cnt)
            if exp_eff and ok:
                if _want_screen:
                    if effect != "screen":
                        ok = False
                        note += "（要界面变，但重试%d次后变化像素还没到 %d 个）" % (_retry_cnt, _px_need)
                elif exp_eff == "none" and effect != "none":
                    ok = False
                    note += "（要求界面不变，但画面变了）"
        after = blocker_after(st, kind) if not dry else ""
        if after:
            log("  步后复查（只记录，不重试）：%s" % after)
        log("  %d %s %s %5dms" % (i, "OK" if ok else "FAIL", note, (time.time() - t0) * 1000))
        _prev_ok = "1" if ok else "0"
        # 2026-11-24：弧里的每一步都落一条真实事件（不只是点击）。她的定义是「连续动作编程
        # 应对复杂场景」，所以 launch/wait/verify 这些代码步也要进样本，否则序列只有一半。
        try:
            import 真实事件
            _i = {"arc": arc.get("name", name), "step_kind": kind, "note": str(note)[:120]}
            if blocker_phase:
                _i["blocker"] = blocker_phase
            if after:
                _i["after"] = after
            if st.get("expect"):
                _i["expect"] = st["expect"]
            if effect != "unknown":
                _i["effect"] = effect
            if st.get("expect_effect"):
                _i["expect_effect"] = st.get("expect_effect")
            if st.get("path"):
                _i["path"] = str(st["path"])[:160]
            if st.get("title"):
                _i["title"] = st["title"]
            真实事件.record("arc_step", str(arc.get("name", name)), st.get("x"), st.get("y"),
                            None, None, None, _i, None, bool(ok), str(note)[:200],
                            (time.time() - t0) * 1000.0)
        except Exception:
            pass
        if not ok:
            # 链断点单独一条：哪条弧、第几步断的、前面几步都成过（给「失败后能不能续」做统计）
            try:
                import 真实事件
                真实事件.record("arc_break", arc.get("name", name), None, None, None, None, None,
                                {"step_kind": kind, "note": str(note)[:120]}, None, False,
                                str(note)[:200], (time.time() - t0) * 1000.0)
            except Exception:
                pass
            _recover_log({"ok": False, "why": str(note), "effect": effect}, kind,
                         json.dumps(st, ensure_ascii=False), str(note), target=None, step=i)
            return {"rc": 1, "step": i, "kind": kind, "st": st, "note": str(note), "effect": effect}
    return {"rc": 0, "step": 0}


def _arc_rec(name, cls, retries, next_step, r, tr):
    """弧放弃时的决策回执（一行 JSON）：分类/重试次数/建议/计数/证据在谁那。"""
    try:
        rec = {"recovery": "spine-recovery/1", "arc": name, "ok": False, "cls": cls,
               "step": int(r.get("step") or 0), "kind": r.get("kind", ""),
               "retries": retries, "next": next_step,
               "reason": str(tr.give_up_reason or r.get("note", ""))[:200],
               "tracker": {"consecutive": tr.consecutive, "target_fails": dict(tr.target_fails),
                           "total": tr.total, "gave_up": bool(tr.gave_up)}}
        print(json.dumps(rec, ensure_ascii=False), flush=True)
    except Exception:
        pass


def _run_arc_body(name, dry=False):
    """2026-11-28：弧也接跨步恢复——失败按 恢复.retry_policy 从失败步重跑，
    计数只在这里做（attach 侧不记，否则第一次失败就算成 2 次）。"""
    try:
        import 恢复 as _恢复
    except Exception:
        _恢复 = None
    if _恢复 is None:
        return _arc_body_pass(name, dry).get("rc", 1)
    tr = _恢复.Tracker()
    start = 1
    retries = 0
    while True:
        r = _arc_body_pass(name, dry, start=start)
        rc = r.get("rc", 1)
        if rc != 1:
            tr.on_success()
            return rc
        cls = _恢复.classify({"ok": False, "why": r.get("note", ""), "effect": r.get("effect", "none"), "kind": r.get("kind", "")})
        if cls == _恢复.UNKNOWN and str(r.get("kind") or "") == "verify":
            # verify 步骤失败 = 「等到的状态不是期望的状态」，不是未知动作：按「目标状态没出现」重看一次再停
            cls = _恢复.TARGET_MISSING
        target = _恢复._step_target(r.get("st") or {})
        tr.on_failure(cls, target=target)
        pol = _恢复.retry_policy(cls, r.get("kind", ""), _恢复._step_text(r.get("st") or {}))
        log("  恢复判定：%s / %s" % (cls, pol.get("why")))
        if pol.get("human_required"):
            log("  这类动作不自动重试（%s）→ 停" % pol.get("reason"))
            return 1
        if tr.should_give_up():
            _arc_rec(name, cls, retries, "give_up", r, tr)
            log("  放弃：%s" % tr.give_up_reason)
            return 1
        if retries >= int(pol.get("auto_retry") or 0):
            _arc_rec(name, cls, retries, "give_up", r, tr)
            log("  重试已用完（%d 次）→ 停" % retries)
            return 1
        retries += 1
        start = int(r.get("step") or start)
        log("  第 %d 步失败 → 从第 %d 步重跑（第 %d 次重试）" % (r.get("step"), start, retries))


def run_arc(name, dry=False):
    """最外层（t28）：临时文件清理在 finally——成功/失败/中断/STOP 都删；卫生收尾在下一层。
    2026-11-25.43：整段弧（含中间的读树/判身份空档）持续亮「我在操作」，结束才熄。"""
    _HUDTIP = None
    try:
        import 提示 as _HUDTIP
        _HUDTIP.begin("脊髓·弧", name)
    except Exception:
        _HUDTIP = None
    _tmp_begin()
    try:
        return _run_arc_inner(name, dry)
    finally:
        try:
            if _HUDTIP is not None:
                _HUDTIP.end()
        except Exception:
            pass
        _tmp_cleanup()


def _run_arc_inner(name, dry=False):
    """外层（t18）：成功/失败/中断/STOP 都在 finally 收掉本次弧启动的应用——生产弧同样生效。
    SPINE_AUTOCLEAN=0 可临时关掉（只跑弧、不收尾）。"""
    if os.environ.get("SPINE_AUTOCLEAN", "1") == "0":
        return _run_arc_body(name, dry)
    run_id = "%s#%s-%s" % (name, time.strftime("%Y%m%d-%H%M%S"), os.getpid())
    os.environ["SPINE_RUN_ID"] = run_id
    try:
        import 卫生
        卫生.begin_run(run_id)   # 弧开始前快照窗口/pid，只关「弧启动后新出现的」
    except Exception:
        pass
    try:
        return _run_arc_body(name, dry)
    finally:
        try:
            import 卫生
            res = 卫生.close_run(run_id)
            if res.get("closed"):
                log("  卫生：收掉本次弧启动的 %d 个应用（释放 %.1f MB）" % (res["closed"], res["freed_mb"]))
            lr = 卫生.light_sweep(run_id)
            if lr.get("closed"):
                log("  卫生：轻量清扫又关掉 %d 个（%dms）" % (lr["closed"], lr["ms"]))
            if res.get("skipped"):
                log("  卫生：跳过 %d 个（白名单/她在用/他人）" % res["skipped"])
            卫生.end_run(run_id)
        except Exception as e:
            log("  卫生：收尾清理异常（不影响弧结果）：%r" % e)


def record_arc(name, ok, ms, steps):
    """任务级日志：一条弧 = 一个 episode（含步骤数、成败、耗时）"""
    try:
        rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S+08:00"), "kind": "arc", "name": name,
               "task": name, "ok": bool(ok), "ms": int(ms),
               "extra": {"steps": steps}}
        p = os.path.join(BASE, "训练", "ui-detect", "实验数据.jsonl")
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "a", encoding="utf-8") as f: f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception: pass

def main():
    if len(sys.argv) < 2 or sys.argv[1] == "--list":
        with open(ARCS, encoding="utf-8") as f: d = json.load(f)
        for a in d.get("arcs", []): log("- %s ｜ %s ｜ %d 步" % (a.get("name"), a.get("trigger", ""), len(a.get("steps", []))))
        return 0
    t0 = time.time()
    rc = run_arc(sys.argv[1], "--dry" in sys.argv)
    try:
        cnt = 0
        with open(ARCS, encoding="utf-8") as fh:
            for x in json.load(fh).get("arcs", []):
                if x.get("name") == sys.argv[1]: cnt = len(x.get("steps", []))
    except Exception:
        cnt = 0
    record_arc(sys.argv[1], rc == 0, (time.time() - t0) * 1000, cnt)
    return rc

if __name__ == "__main__": sys.exit(main())