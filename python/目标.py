# -*- coding: utf-8 -*-
"""目标.py —— 脊髓统一目标解析器（默认只读，不点击）

一个目标 = 一个名字（可选：窗口 / 类型 / 第几个），按三级链依次尝试，命中即停：
  L1 语义：UIA 按 Name 精确查（引擎 uia_helper.exe：.NET UIAutomationClient，单次 10–40ms；
           python 客户端在本机沙箱里对资源管理器只看到 1 个子节点、对 DSH 会挂死，故不作默认引擎）
  L2 结构：Win32 子 HWND（class/text/rect）唯一命中；或标题栏动作名（最小化/最大化/还原/关闭）
  L3 视觉：元素库模板匹配（调 手眼.py find，保留跨界面 tag 守卫；另加「命中框必须在目标窗口内」）

命中后回填 学习到的元素.json（--dry / --no-write 不写），回执必带 source/tier/ms/why/next 与遍历元素数。

用法：
  python 目标.py resolve  --window 记事本 --name 保存 [--type Button] [--nth 1] [--by auto|uia|vision] [--fuzzy] [--dry]
  python 目标.py windows  [--window 片段] [--deep]
  python 目标.py probe    --window 记事本
  python 目标.py point    --x 100 --y 200
  python 目标.py batch    --window 记事本        # stdin 每行一个名字，逐行输出 JSON（测 p50 用）

rc：0 命中；1 没找到（why 里逐级写问过谁、为什么没成）；2 用法拒绝；3 STOP 存在。
"""
import atexit
import ctypes
import ctypes.wintypes as wt
import html
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PY = sys.executable
HELPER = os.path.join(HERE, "uia_helper.exe")
LEARNED = os.path.join(HERE, "学习到的元素.json")
STOPF = os.path.join(HERE, "STOP")
BACKFILL_BAK = os.path.join(HERE, "学习到的元素.json.bak-before-target-backfill-20261125")

u32 = ctypes.windll.user32
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        u32.SetProcessDPIAware()
    except Exception:
        pass

EnumProc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
ACTIONS = {"最大化": "maximize", "还原": "restore", "最小化": "minimize", "关闭": "close",
           "maximize": "maximize", "restore": "restore", "minimize": "minimize", "close": "close"}
NOSPAWN = 0x08000000


def _over_budget(d):
    """按注册表预算标出「这层跑得比登记时慢」的层。只进回执，不改顺序、不降级（预算不是可信度判据）。"""
    reg = d.get("registry") or {}
    budgets = reg.get("budgets") or {}
    tiers = d.get("tiers") or {}
    pairs = {"L0": None, "L1": "uia", "L1t": "text", "L2": "win32", "L3": "vision"}
    out = []
    for t, key in pairs.items():
        if not key or key not in tiers or t not in budgets:
            continue
        ms = tiers.get(key)
        if isinstance(ms, (int, float)) and budgets[t] and ms > budgets[t]:
            out.append({"tier": t, "ms": ms, "budget_ms": budgets[t]})
    return out


# 预算真生效（2026-11-29，T3）：注册表的每层预算不再只写进回执，各层按它给自己设上限。
# 子进程层（L1t/L3）的预算计「层内」，解释器启动/导入不占预算——实测文本层子进程启动 268ms、
# 手眼.py import 116ms。这段开销单列成 BUDGET_LAUNCH_MS，否则 l1t 表值 300 会把记事本
# （层内实测 3ms、启动 260ms 级）误判成超预算。L3 的预算则直接当子进程 timeout 的上限。
BUDGET_LAUNCH_MS = 400


def _tier_budgets(meta):
    """从注册表回执取「每层预算（tier -> ms）」。取不到就是空 dict，各层行为与改前一致。"""
    out = {}
    for t, b in ((meta or {}).get("budgets") or {}).items():
        try:
            b = float(b)
        except Exception:
            continue
        if b > 0:
            out[t] = b
    return out


def _budget_int(budgets, tier, default=0, floor=50):
    """把某层预算取成整数毫秒（clamp 到 >=floor）；没登记就返回 default（=不设上限）。"""
    b = (budgets or {}).get(tier)
    if b is None:
        return default
    try:
        return max(int(floor), int(b))
    except Exception:
        return default


_ROUTE_ORDER = (("selector", "L1s"), ("web", "L1w"), ("rect", "L1r"), ("text", "L1t"),
                ("uia", "L1"), ("uia_py", "L1b"), ("win32", "L2"), ("vision", "L3v"),
                ("ocr", "L3o"))


def _route_of(d):
    """这次走了哪几层、各花多少 ms、哪一层答的——一条回执就能看出路径（T5 要求）。"""
    tiers = d.get("tiers") if isinstance(d.get("tiers"), dict) else {}
    hit = d.get("layer")
    out = []
    for step, layer in _ROUTE_ORDER:
        if step in tiers:
            _l = layer
            # tiers["vision"] 有两个来源：L3v(视觉定位) 与 L3(手眼模板)；按命中的 tier 如实标。
            if step == "vision" and str(d.get("tier") or "") == "L3":
                _l = "L3"
            ok = (hit == _l) or (hit == layer)
            out.append({"step": step, "layer": layer, "ms": tiers.get(step), "hit": bool(ok)})
    return out


def _ensure_receipt(d):
    """回执必须看得见：layer（哪一层答的）/ source / ms / 降级原因。
    只补字段不改语义；ms 缺失就如实留 None，不编一个数。"""
    if not isinstance(d, dict):
        return d
    if "degraded" not in d or not isinstance(d.get("degraded"), list):
        d["degraded"] = list(d.get("degraded") or []) if isinstance(d.get("degraded"), (list, tuple)) else []
    if not d.get("layer"):
        d["layer"] = d.get("tier") or (str(d.get("source")) if d.get("source") else "none")
    if "source" not in d:
        d["source"] = None
    if "ms" not in d:
        d["ms"] = None
    if "degrade_why" not in d:
        d["degrade_why"] = "；".join(str(x) for x in d.get("degraded") or []) or None
    if "route" not in d:
        d["route"] = _route_of(d)
    if "layer_ms" not in d:
        tiers = d.get("tiers") if isinstance(d.get("tiers"), dict) else {}
        cand = [s for s, l in _ROUTE_ORDER
                if l == d.get("layer") or (s == "vision" and d.get("layer") in ("L3v", "L3"))]
        d["layer_ms"] = next((tiers[s] for s in cand if s in tiers), None)
    return d


def _json(d, rc=0):
    if isinstance(d, dict) and isinstance(d.get("registry"), dict):
        d.setdefault("over_budget", _over_budget(d))
    _ensure_receipt(d)
    print(json.dumps(d, ensure_ascii=False))
    return rc


# ==== 窗口 ====
def _pid_of(hwnd):
    pid = wt.DWORD()
    u32.GetWindowThreadProcessId(int(hwnd), ctypes.byref(pid))
    return int(pid.value)


def enum_windows():
    """可见、带标题的顶层窗口（EnumWindows 顺序 = 自顶向下 z 序）"""
    out = []

    def cb(h, lp):
        if not u32.IsWindowVisible(h):
            return True
        ln = u32.GetWindowTextLengthW(h)
        if ln <= 0:
            return True
        tb = ctypes.create_unicode_buffer(ln + 1)
        u32.GetWindowTextW(h, tb, ln + 1)
        c = ctypes.create_unicode_buffer(256)
        u32.GetClassNameW(h, c, 256)
        r = wt.RECT()
        u32.GetWindowRect(h, ctypes.byref(r))
        out.append({"hwnd": int(h), "title": tb.value, "cls": c.value,
                    "pid": _pid_of(h),
                    "rect": [r.left, r.top, r.right - r.left, r.bottom - r.top],
                    "minimized": bool(u32.IsIconic(h)), "maximized": bool(u32.IsZoomed(h))})
        return True

    u32.EnumWindows(EnumProc(cb), 0)
    return out


def pick_window(spec):
    """空=前台；全数字=hwnd；否则标题片段（精确优先，再包含，取 z 序最上）"""
    if not spec:
        h = u32.GetForegroundWindow()
        for w in enum_windows():
            if w["hwnd"] == int(h):
                return dict(w, window_from="fg"), None
        return None, "取不到前台窗口"
    spec = str(spec).strip()
    # 「桌面」不能走标题模糊匹配：桌面图标的宿主窗口叫 Program Manager，
    # 而模糊匹配会先撞上「dsh-pet 桌宠（桌面模式）」（2026-11-26 实测）。
    _ALIAS = {"桌面": "Program Manager", "desktop": "Program Manager", "程序管理器": "Program Manager"}
    if spec.lower() in (k.lower() for k in _ALIAS):
        spec = _ALIAS[[k for k in _ALIAS if k.lower() == spec.lower()][0]]
    if spec.isdigit():
        for w in enum_windows():
            if w["hwnd"] == int(spec):
                return dict(w, window_from="hwnd"), None
        return None, "hwnd=%s 不在可见窗口列表里" % spec
    wins = enum_windows()
    # 2026-11-29.61：屏幕外窗口优先排除。实测 `--window DSH` 会先撞上一个 rect=(1683,-393)
    # 的离屏窗口（标题也含 DSH），于是模板命中被判「跨窗口假阳性」、CDP 也对不上 page。
    # 判据：与虚拟屏幕有交集才算候选；全部离屏时才退回原列表（不改变原来的 z 序取舍）。
    def _on_screen(w):
        try:
            l, t, ww, hh = [int(v) for v in w["rect"]]
            vx, vy = u32.GetSystemMetrics(76), u32.GetSystemMetrics(77)
            vw, vh = u32.GetSystemMetrics(78), u32.GetSystemMetrics(79)
            return (min(l + ww, vx + vw) - max(l, vx) > 0) and (min(t + hh, vy + vh) - max(t, vy) > 0)
        except Exception:
            return True
    # 标题匹配不够用：Windows 11 记事本在本机叫「无标题 - 记事本」，写成 --window Notepad 会一个都找不到
    # （验收与交接文档里的例子全是英文名）。所以标题不中时再按「进程名 / 窗口类名」认一次。
    def _by_proc_or_class(w):
        try:
            exe = (w.get("exe") or "").lower()
            if exe and exe == spec.lower().replace(".exe", "") + ".exe":
                return True
            if (w.get("cls") or "").lower() == spec.lower():
                return True
            return spec.lower() in (w.get("exe") or "").lower()
        except Exception:
            return False
    _all = ([w for w in wins if w["title"] == spec]
            or [w for w in wins if spec.lower() in w["title"].lower()]
            or [w for w in wins if _by_proc_or_class(w)])

    def _vis_area(w):
        try:
            l, t, ww, hh = [int(v) for v in w["rect"]]
            vx, vy = u32.GetSystemMetrics(76), u32.GetSystemMetrics(77)
            vw, vh = u32.GetSystemMetrics(78), u32.GetSystemMetrics(79)
            return max(0, min(l + ww, vx + vw) - max(l, vx)) * max(0, min(t + hh, vy + vh) - max(t, vy))
        except Exception:
            return 0
    # 2026-11-29.61：屏幕外/大半在屏外的窗口会抢先命中。实测 `--window DSH` 先撞上
    # dsh-pet 桌宠（rect=1683,-393,1386x1232，屏幕内只露出一角），于是模板命中被判
    # 「跨窗口假阳性」、CDP 也对不上 page。判据：按「露在屏幕内的面积」从大到小取，
    # 面积相同才保留原来的 z 序（稳定排序）。
    hit = [w for w in _all if _vis_area(w) > 0] or _all
    hit.sort(key=lambda w: -_vis_area(w))
    if not hit:
        return None, "没有标题包含「%s」的可见窗口；当前可见：%s" % (
            spec, "、".join((w["title"][:24] or w["cls"]) for w in wins[:8]))
    return dict(hit[0], window_from="title"), None


# ==== 能力注册表（2026-11-25 卡 task_mww5xtxwizjrnw）====
# 只做「auto 时先试文本层吗」这一个决定 + 回执；不改层内算法，不改 L0/L1/L2/L3 之间的顺序。
# 注册表缺失/坏/SPINE_REGISTRY=0 → text_in_auto 为 False → 与接之前一模一样。
_REG = {"mod": None, "loaded": False}


def _exe_of(pid):
    """进程可执行文件名（不带路径、不带 .exe）。Medium IL 查自己用户的进程够用；失败返回 unknown。"""
    pid = int(pid or 0)
    if pid <= 0:
        return "unknown"
    k32 = ctypes.windll.kernel32
    h = k32.OpenProcess(0x1000, False, pid)          # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return "unknown"
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wt.DWORD(1024)
        if not k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return "unknown"
        return os.path.basename(buf.value).rsplit(".", 1)[0] or "unknown"
    except Exception:
        return "unknown"
    finally:
        k32.CloseHandle(h)


def _reg_mod():
    """按文件路径载入 注册表.py（不往 sys.path 里塞，避免和别处的同名模块撞）。"""
    if _REG["loaded"]:
        return _REG["mod"]
    _REG["loaded"] = True
    try:
        import importlib.util
        p = os.path.join(HERE, "注册表.py")
        spec = importlib.util.spec_from_file_location("spine_registry", p)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _REG["mod"] = mod
    except Exception:
        _REG["mod"] = None
    return _REG["mod"]


def _registry_plan(win, name):
    """返回 (order|None, meta)。meta 进回执；任何异常都退化成 unavailable，不影响查找。"""
    mod = _reg_mod()
    if mod is None:
        return None, {"registry": "unavailable"}
    try:
        meta = mod.explain(_exe_of(win.get("pid")), win.get("cls"), name)
        return meta.get("order"), meta
    except Exception as e:
        return None, {"registry": "error", "why": str(e)[:80]}


# ==== L1：UIA（uia_helper.exe，常驻管道）====
class Helper:
    def __init__(self):
        self.p = None
        self.q = queue.Queue()
        self.spawn_ms = None
        self.queries = 0

    def _spawn(self):
        t0 = time.perf_counter()
        self.p = subprocess.Popen([HELPER, "serve"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, bufsize=0, creationflags=NOSPAWN)
        self.spawn_ms = int((time.perf_counter() - t0) * 1000)
        q = self.q

        def rd(proc):
            while True:
                line = proc.stdout.readline()
                if not line:
                    break
                q.put(line)

        threading.Thread(target=rd, args=(self.p,), daemon=True).start()

    def kill(self):
        try:
            if self.p is not None and self.p.poll() is None:
                self.p.kill()
        except Exception:
            pass
        self.p = None
        while not self.q.empty():
            try:
                self.q.get_nowait()
            except Exception:
                break

    def call(self, cmd, timeout=4.0, first_grace=0.45):
        """常驻管道：一个进程内多次查询，只付一次启动成本。
        first_grace：进程内第一条查询要等 exe 启动，不能算进 UIA 预算，否则每次都误降级。"""
        if not os.path.exists(HELPER):
            return None, "uia_helper.exe 不存在（没编译）"
        if self.p is None or self.p.poll() is not None:
            try:
                self._spawn()
            except Exception as e:
                self.kill()
                return None, "helper 起不来：%s" % str(e)[:100]
            timeout += first_grace
        try:
            self.p.stdin.write((cmd + "\n").encode("utf-8"))
            self.p.stdin.flush()
            line = self.q.get(timeout=timeout)
        except queue.Empty:
            self.kill()
            return None, "UIA 查询超过 %sms 上限，没等它跑完（已杀掉，直接降级）" % int(round(timeout * 1000))
        except Exception as e:
            self.kill()
            return None, "helper 管道断了：%s" % str(e)[:100]
        self.queries += 1
        try:
            j = json.loads(line.decode("utf-8", "replace"))
        except Exception:
            return None, "helper 输出不是 JSON：%r" % line[:140]
        if not j.get("ok"):
            return None, "helper 报错：%s" % str(j.get("err"))[:140]
        return j, None


_HELPER_KEEP = "_spine_target_helper_v1"


def _get_helper():
    """helper 常驻对象挂在 sys.modules：脊髓统 每次 find 都用 spec 重新执行 目标.py，
    如果 Helper 跟着模块重建，每次都要重新 spawn uia_helper.exe（60–150ms）——
    那 L0 省下的 UIA 搜索又被启动成本吃掉。挂到 sys.modules 上，跨模块加载复用同一根管道。"""
    h = sys.modules.get(_HELPER_KEEP)
    if h is None:
        h = Helper()
        sys.modules[_HELPER_KEEP] = h
    return h


_HELP = _get_helper()
atexit.register(_HELP.kill)


def uia_find(win, name, type_=None, cls=None, fuzzy=False, limit=12, budget_ms=150, nth=None):
    """helper find：默认 FindFirst（服务端过滤，命中即退，不扫全树）；
    只有 --nth 指定第 k 个时才走走树计数（带节点上限）——t3 实测 FindAll(Name) 76ms/节点。
    --fuzzy 才允许「包含」回退（更慢，回执里会带走过的元素数）。
    budget_ms：单次 UIA 查询硬上限，超了就杀进程降级到视觉（Lead 2026-11-25 要求）。"""
    lim = limit
    if nth is not None:
        lim = max(lim, int(nth) + 1)   # 要第 k 个，返回数组至少得有 k 个
    parts = ["find", "--hwnd", str(win["hwnd"]), "--max", str(lim)]
    if name:
        parts += ["--name", name]
    else:
        parts += ["--name", ""]
    if type_:
        parts += ["--type", type_]
    if cls:
        parts += ["--cls", cls]
    if nth is not None:
        # helper 的 --nth 是 1-based；走走树要逐节点取 Name，按 150ms 必超时，给 3s 硬顶
        parts += ["--nth", str(int(nth) + 1)]
        budget_ms = max(budget_ms, 3000)
    elif not fuzzy:
        budget_ms = budget_ms  # 精确查询（FindFirst）受上限约束
    else:
        budget_ms = max(budget_ms, 3000)  # fuzzy 要走树，按元素数可能 2–11s，给 3s 硬顶
    t0 = time.perf_counter()
    j, err = _HELP.call(" ".join(parts), timeout=budget_ms / 1000.0)
    ms = int((time.perf_counter() - t0) * 1000)
    diag = {"engine": "uia-net", "ms": ms, "mode": None, "nodes_seen": None,
            "nodes_scanned": None, "candidates_total": None, "scan": None, "truncated": None,
            "exact_only": not fuzzy, "budget_ms": budget_ms, "timed_out": bool(err and "上限" in err)}
    if j is None:
        return [], diag, err
    diag["mode"] = j.get("mode")
    diag["nodes_seen"] = j.get("count")
    diag["nodes_scanned"] = j.get("nodes_scanned")
    diag["candidates_total"] = j.get("candidates_total")
    diag["scan"] = j.get("scan")
    diag["truncated"] = j.get("truncated")
    ax = j.get("ax")
    if isinstance(ax, dict):
        diag["ax"] = ax          # Chromium 类窗口：激活失败时这里带 before/after/verdict/why
    return j.get("nodes") or [], diag, None


_SEM_KEEP = "_spine_sem_v1"


def _sem():
    """语义.py 当模块用：它的 python UIA 客户端是第二引擎（见 py_uia_find 的注释）。
    挂在 sys.modules 上复用：脊髓统 每次 find 都会重载 目标.py，而 语义.py 里
    `import uiautomation; auto.SetGlobalSearchTimeout(...)` 的初始化 ~30–60ms——
    L0 校验只要 1–3ms，不该被这份初始化摊回来。"""
    m = sys.modules.get(_SEM_KEEP)
    if m is not None:
        return m
    import importlib.util as _ilu
    spec = _ilu.spec_from_file_location("spine_sem", os.path.join(HERE, "语义.py"))
    m = _ilu.module_from_spec(spec)
    spec.loader.exec_module(m)
    sys.modules[_SEM_KEEP] = m
    return m


_CTRL_KEEP = "_spine_ctrl_v1"


def _ctrl_store():
    """ControlFromHandle 的缓存挂在 sys.modules 上：脊髓统 每次 find 都会重新 exec 目标.py，
    模块级的 dict 会被重置，挂 sys.modules 才能跨调用复用（服务预热也往这里塞）。"""
    m = sys.modules.get(_CTRL_KEEP)
    if m is None:
        m = type(sys)(_CTRL_KEEP)
        m.cache = {}
        sys.modules[_CTRL_KEEP] = m
    return m


def _ctrl_of(win):
    """按 hwnd 复用 ControlFromHandle（实测每次 35–36ms，一次 find 里文本层与身份校验各要一次）。
    只在 hwnd 仍存活时复用；窗口换了/关了就用新的（IsWindow 是 0.1ms 级，比重新 attach 便宜两个数量级）。"""
    hwnd = int(win.get("hwnd") or 0)
    if not hwnd:
        return None
    cache = _ctrl_store().cache
    old = cache.get(hwnd)
    if old is not None:
        try:
            import ctypes as _ct
            if _ct.windll.user32.IsWindow(hwnd):
                return old
        except Exception:
            pass
        cache.pop(hwnd, None)
    try:
        ctrl = _sem().auto.ControlFromHandle(hwnd)
    except Exception:
        ctrl = None
    if ctrl:
        if len(cache) > 16:
            cache.clear()
        cache[hwnd] = ctrl
    return ctrl


def name_dfs(win, needle, cap_nodes=140, budget_ms=60):
    """深度优先 + 早退找精确同名控件。为什么不用 py_uia_find 的 BFS：同一棵 DSH 树，
    BFS 要遍历完上层所有节点才轮到侧栏（315–453ms / 774 节点），DFS 按文档顺序第 32 个节点就
    命中「插件」Button（31–38ms）。代价是目标在很深的列表里时早退拿不到（实测「已完成」
    200ms 上限内未命中），所以 cap 满了就返回 miss，让调用方回落到原来的 BFS 全树扫。
    不用 auto.Control(Name=...) 的原因：它 miss 时会按全局超时重试到 10s 才抛 LookupError
    （uiautomation.py:7185），一个不存在的名字能拖死整条 find。"""
    t0 = time.perf_counter()
    diag = {"engine": "dfs", "ms": 0, "nodes_seen": 0, "cap_nodes": cap_nodes, "budget_ms": budget_ms}
    root = _ctrl_of(win)
    if not root:
        diag["ms"] = int((time.perf_counter() - t0) * 1000)
        return [], diag, "ControlFromHandle 拿不到 hwnd=%s" % win.get("hwnd")
    want = (needle or "").strip()
    stack, seen = [root], 0
    while stack:
        if seen >= cap_nodes or (time.perf_counter() - t0) * 1000 > budget_ms:
            diag["truncated"] = True
            break
        c = stack.pop()
        seen += 1
        try:
            nm = c.Name or ""
        except Exception:
            nm = ""
        if nm.strip() == want:
            try:
                rr = c.BoundingRectangle
                rect = [int(rr.left), int(rr.top), int(rr.right - rr.left), int(rr.bottom - rr.top)]
                node = {"n": nm, "t": (c.ControlTypeName or "").replace("Control", ""),
                        "c": c.ClassName or "", "r": rect, "off": False, "en": True}
            except Exception:
                node = None
            if node and node["r"][2] > 0 and node["r"][3] > 0:
                diag.update(ms=int((time.perf_counter() - t0) * 1000), nodes_seen=seen)
                return [node], diag, None
        try:
            kids = c.GetChildren()
        except Exception:
            kids = []
        for k in reversed(kids or []):   # 逆序压栈：弹出时仍是文档顺序
            stack.append(k)
    diag.update(ms=int((time.perf_counter() - t0) * 1000), nodes_seen=seen)
    return [], diag, None


def py_uia_find(win, name, type_=None, cls=None, budget_ms=1500, from_desktop=False):
    """第二引擎：语义.py 的 python UIA 客户端（uiautomation 2.0.29）。

    t31：from_desktop=True 时从「桌面根」而不是 FromHandle(hwnd) 往下走。
    桌面图标的提供者是挂在桌面根上的 clientside provider：FromHandle(Progman) 只能看到
    「Program Manager」窗口自身（native 壳），图标 ListItem 一个都不在它的子树里；
    只有 desktop root 的 GetChildren 才拿得到（Medium IL。Low IL 下连根都是 0 个，见 t29）。

    t3 复测给的洞：explorer 文件列表 22 个「名称」单元格，.NET helper 从 FromHandle 下去
    只扫到 39 个节点（原生壳 + titlebar），python 客户端在 Medium IL 下 walk 能看到 205 个
    节点（含这 22 个 EditControl）。这是**客户端/提供者视图差异**，不是窗口没有——两个引擎
    走的是同一个 UIAutomationCore，但 FromHandle 子树和桌面根树下挂的 clientside provider
    不是同一棵树。所以默认引擎仍是 helper（快、Low IL 也能看全原生控件），只有它 0 命中
    时才来问 python（慢、Low IL 下看不到子节点，但 Medium IL 能补上虚拟化列表）。
    """
    t0 = time.perf_counter()
    diag = {"engine": "uia-py", "ms": 0, "mode": None, "nodes_seen": None,
            "nodes_scanned": None, "candidates_total": None, "scan": "bfs-GetChildren",
            "truncated": False, "budget_ms": budget_ms,
            "root": "desktop" if from_desktop else "window"}
    # 25.26：桌面图标先问 ListView 自己（LVM 消息，毫秒级、不要求桌面可见、不用 UIA）。
    # 走桌面根 BFS 每节点约 7s（实测 60s 才扫 8 个）——那条路留着当兜底。
    try:
        if str(win.get("title") or "").strip() in ("Program Manager", "桌面", "desktop", "程序管理器"):
            import 桌面项 as _DT
            _its, _dgd = (([], {}) if not name else (None, None))
            if name:
                _hit = _DT.find(name)
                _its = [{"i": _hit["i"], "name": _hit["name"], "rect": _hit["rect"]}] if _hit.get("ok") else []
                if not _hit.get("ok"):
                    diag["lvm_why"] = _hit.get("why")
                    diag["lvm_near"] = _hit.get("near") or []
            _n = _DT.count()
            if _its:
                nodes = [{"n": it["name"], "t": "ListItem", "c": "SysListView32", "aid": "",
                          "r": list(it["rect"]), "off": False, "en": True,
                          "pid": getattr(win, "pid", 0) or 0} for it in _its]
                diag.update({"engine": "desktop-lvm", "mode": "lvm", "ms": int((time.perf_counter() - t0) * 1000),
                             "nodes_seen": _n, "nodes_scanned": _n, "candidates_total": len(nodes),
                             "scan": "LVM_GETITEMTEXTW"})
                return nodes, diag, None
            diag["lvm_miss"] = True
            diag["lvm_count"] = _n
    except Exception as _e:
        diag["lvm_err"] = "%s: %s" % (type(_e).__name__, _e)
    try:
        sem = _sem()
        auto = sem.auto
        w = auto.GetRootControl() if from_desktop else _ctrl_of(win)
    except Exception as e:
        diag["ms"] = int((time.perf_counter() - t0) * 1000)
        return [], diag, "python UIA 起不来：%s: %s" % (type(e).__name__, e)
    if not w:
        diag["ms"] = int((time.perf_counter() - t0) * 1000)
        return [], diag, "python UIA ControlFromHandle 拿不到 hwnd=%s" % win["hwnd"]
    # 一次 BFS 数全（每次 Control(foundIndex=i) 都是一次全树搜，数 22 个要 22 次搜索×~200ms，
    # 这就是刚才 1.5s 只数到 2 个的原因）。GetChildren 逐层走一遍，顺带得到真实 nodes_scanned。
    nodes, scanned, queue, qi = [], 0, [w], 0
    while qi < len(queue):
        if (time.perf_counter() - t0) * 1000.0 > budget_ms or scanned >= 3000:
            diag["truncated"] = True
            break
        cur = queue[qi]
        qi += 1
        try:
            kids = cur.GetChildren()
        except Exception:
            kids = []
        if not kids:
            continue
        for c in kids:
            scanned += 1
            try:
                nm = c.Name or ""
            except Exception:
                nm = ""
            hit = False
            if name:
                hit = (nm == name)
            elif cls:
                try:
                    hit = cls.lower() in (c.ClassName or "").lower()
                except Exception:
                    hit = False
            if hit:
                t = ""
                try:
                    t = (c.ControlTypeName or "").replace("Control", "")
                except Exception:
                    pass
                if not type_ or str(t).lower() == str(type_).lower():
                    try:
                        r = c.BoundingRectangle
                        rect = [int(r.left), int(r.top), int(r.right - r.left), int(r.bottom - r.top)]
                    except Exception:
                        rect = [0, 0, 0, 0]
                    try:
                        cls_nm = c.ClassName or ""
                    except Exception:
                        cls_nm = ""
                    try:
                        aid = c.AutomationId or ""
                    except Exception:
                        aid = ""
                    nodes.append({"n": nm, "t": t, "c": cls_nm, "aid": aid, "r": rect,
                                  "off": bool(getattr(c, "IsOffscreen", False)),
                                  "en": bool(getattr(c, "IsEnabled", True)),
                                  "pid": getattr(c, "ProcessId", 0) or 0})
            queue.append(c)
    diag["ms"] = int((time.perf_counter() - t0) * 1000)
    diag["mode"] = "py-walk" if nodes else "py-none"
    diag["nodes_seen"] = scanned
    diag["nodes_scanned"] = scanned
    diag["candidates_total"] = None if diag["truncated"] else len(nodes)
    return nodes, diag, None


# ---- UIA 层（py_uia_find 第二引擎）硬超时：t6 ----------------------------------
# 病根与文本层同构：Chromium 窗口上一次 GetChildren 会阻塞 60s（实测 --by uia 61676ms，
# tiers.uia_py=60166ms），py_uia_find 的预算只在节点之间检查（BFS 循环开头），拦不住单次 COM 调用。
# 三个实测数（2026-11-29 本机，量法：同一窗口内联 py_uia_find vs py_uia_find_guarded 各跑 3 次，
# 内联那一路外面套 6–12s 硬杀；合成 Notepad 类窗口 + 三个现成窗口，脚本用完即删）：
#   ① 原生窗口 py_uia_find 层内 p50=106ms（94/102/106/107/125/167；Windows 输入体验、夸克网盘小组件），
#      套子进程后 wall 190–263ms；
#   ② DSH（Chrome_WidgetWin_1）>12000ms 仍未返回（外面 12s 硬杀）——就是那个 60s 挂死；
#   ③ python 子进程冷启动 34–42ms，import 目标.py 后 70–77ms（守卫固定开销 ~90–100ms）。
# 默认取 max(800, 106×3=318) = 800ms：正常原生窗口有 7 倍余量，Chromium 挂死最多等 800ms。
# 预算更大的层（L1 表值 1202.4）按 budget+启动宽限放大，避免「预算允许、守卫提前杀」。
# 开关：SPINE_UIA_HARD_TIMEOUT=0/off/false/no → 退回内联（旧行为）；给数字则改默认硬超时。
UIA_HARD_TIMEOUT_MS = 800

_UIA_WORKER_SRC = r'''
import importlib.util, json, os, sys
p = json.loads(sys.stdin.buffer.read().decode("utf-8"))
spec = importlib.util.spec_from_file_location("tgt", os.path.join(p["here"], p["file"]))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
win = {"hwnd": p["hwnd"], "cls": p.get("win_cls") or "", "title": p.get("title") or "",
       "rect": p.get("rect") or [0, 0, 0, 0]}
nodes, diag, err = m.py_uia_find(win, p.get("name"), p.get("type"), p.get("cls_opt"),
                                 budget_ms=p.get("budget_ms") or 1500,
                                 from_desktop=bool(p.get("from_desktop")))
sys.stdout.write("__JSON__" + json.dumps({"nodes": nodes, "diag": diag, "err": err},
                                        ensure_ascii=False, default=str) + "\n")
sys.stdout.flush()
'''


def _uia_hard_timeout_ms():
    """硬超时毫秒数；<=0 表示关闭守卫（退回旧的内联行为）。"""
    env = (os.environ.get("SPINE_UIA_HARD_TIMEOUT") or "").strip()
    if not env:
        return UIA_HARD_TIMEOUT_MS
    if env.lower() in ("0", "off", "false", "no"):
        return 0
    try:
        return max(200, min(10000, int(float(env))))
    except Exception:
        return UIA_HARD_TIMEOUT_MS


def py_uia_find_guarded(win, name, type_=None, cls=None, budget_ms=1500, from_desktop=False,
                        hard_ms=None):
    """带硬超时的 py_uia_find（对齐 text_find_guarded）。

    Chromium 窗口单次 GetChildren 会挂 60s，层内预算只在节点之间检查，拦不住——所以把整趟 BFS
    丢进子进程，主进程最多等 hard_ms。超时/子进程失败都返回 ([], diag, err) 的 miss：
    diag["kind"]="hard_timeout"（或 helper_error）、diag["guard"]="hard"、diag["hard_ms"]=hard，
    调用方照旧按 uia miss 降级。SPINE_UIA_HARD_TIMEOUT=0 → 与 py_uia_find 完全一致（diag 补 guard=off）。
    """
    hard = _uia_hard_timeout_ms()
    if hard <= 0:
        nodes, diag, err = py_uia_find(win, name, type_, cls, budget_ms=budget_ms,
                                       from_desktop=from_desktop)
        diag = dict(diag or {})
        diag["guard"] = "off"
        return nodes, diag, err
    try:
        if budget_ms and int(budget_ms) > 0:
            hard = max(hard, int(budget_ms) + BUDGET_LAUNCH_MS)
    except Exception:
        pass
    if hard_ms:
        hard = max(200, int(hard_ms))
    t0 = time.perf_counter()
    payload = json.dumps({"here": HERE, "file": os.path.basename(__file__),
                          "hwnd": int(win.get("hwnd") or 0), "win_cls": win.get("cls"),
                          "title": win.get("title"), "rect": win.get("rect"),
                          "name": name, "type": type_, "cls_opt": cls,
                          "budget_ms": budget_ms, "from_desktop": bool(from_desktop)},
                         ensure_ascii=False)
    out, err = None, None
    try:
        r = subprocess.run([PY, "-c", _UIA_WORKER_SRC], input=payload.encode("utf-8"),
                           capture_output=True, timeout=hard / 1000.0,
                           creationflags=NOSPAWN)
        txt = (r.stdout or b"").decode("utf-8", "replace")
        for line in reversed(txt.splitlines()):
            if line.startswith("__JSON__"):
                out = json.loads(line[len("__JSON__"):])
                break
        if out is None:
            err = "子进程没吐出结果（rc=%s）：%s" % (
                r.returncode, ((r.stderr or b"").decode("utf-8", "replace") or txt)[-400:])
    except subprocess.TimeoutExpired:
        err = "UIA 层硬超时 %dms：子进程 COM 调用挂死，已杀进程，按 uia miss 降级" % hard
    except Exception as e:
        err = "UIA 层子进程失败：%s: %s" % (type(e).__name__, e)
    ms = int((time.perf_counter() - t0) * 1000)
    if out is None:
        diag = {"engine": "uia-py", "ms": ms, "guard": "hard", "hard_ms": hard,
                "budget_ms": budget_ms, "truncated": False, "nodes_scanned": None,
                "root": "desktop" if from_desktop else "window",
                "kind": ("hard_timeout" if (err or "").startswith("UIA 层硬超时")
                         else "helper_error")}
        return [], diag, err
    nodes = out.get("nodes") or []
    diag = dict(out.get("diag") or {})
    diag["guard"] = "hard"
    diag["hard_ms"] = hard
    diag["wall_ms"] = ms
    return nodes, diag, out.get("err")


def _short(s, n=80):
    """回执里不放整篇文档名（RichEdit 的 Name 是全文）"""
    s = "" if s is None else str(s)
    s = s.replace("\r", " ").replace("\n", " ")
    return s if len(s) <= n else s[:n] + "…(%d字)" % len(s)


def _cand_brief(n):
    l, t, w, h = n.get("r") or [0, 0, 0, 0]
    return {"name": _short(n.get("n")), "type": n.get("t"), "class": n.get("c"),
            "rect": [l, t, w, h], "center": [l + w // 2, t + h // 2],
            "offscreen": bool(n.get("off"))}


_INTERACTIVE_TYPES = ("ListItem", "Button", "MenuItem", "TabItem", "Hyperlink", "CheckBox",
                      "RadioButton", "ComboBox", "Edit", "SplitButton", "TreeItem", "DataItem")


def _sort_reading(nodes):
    """决定「第 0 个候选」是谁：先看能不能点（有真矩形），再看是不是交互控件，最后才按阅读顺序。
    2026-11-29：零矩形的空壳以前会排在阅读顺序最前面（y=0），于是 --nth 0 拿到一个点不到的东西；
    UWP 设置窗口 4 个「系统」就是这么来的（MenuBar/MenuItem 零矩形排前，真能点的 ListItem 排第三）。"""
    def key(n):
        r = n.get("r") or [0, 0, 0, 0]
        usable = 0 if (r[2] > 0 and r[3] > 0) else 1
        inter = 0 if n.get("t") in _INTERACTIVE_TYPES else 1
        return (usable, inter, -(r[2] * r[3]), r[1] + r[3] // 2, r[0] + r[2] // 2)
    return sorted(nodes, key=key)


def _scan_fields(diag):
    """回执里交代「这次到底扫了多少节点」——t3 要求：看不出遍历量的快慢都不可信。
    null 表示没走树（FindFirst 命中即退），不是 0 个节点。"""
    return {"nodes_scanned": diag.get("nodes_scanned"),
            "candidates_total": diag.get("candidates_total"),
            "scan": diag.get("scan"),
            "truncated": diag.get("truncated")}


def _node_receipt(n):
    l, t, w, h = n.get("r") or [0, 0, 0, 0]
    return {"rect": [l, t, w, h], "center": [l + w // 2, t + h // 2],
            "visible": not bool(n.get("off")), "enabled": bool(n.get("en", 1)),
            "class": n.get("c"), "uia_name": _short(n.get("n")), "type": n.get("t")}


# ==== L2：Win32 结构 ====
def win32_children(hwnd, budget_ms=None):
    """枚举子窗口。budget_ms 给了就到点停（返回已枚举到的部分）——
    L2 是兜底层，不让一次枚举把整条 find 拖过预算（L2 预算 60ms）。"""
    rows = []
    t0 = time.perf_counter()

    def cb(h, lp):
        if budget_ms and (time.perf_counter() - t0) * 1000.0 > budget_ms:
            return False
        c = ctypes.create_unicode_buffer(256)
        u32.GetClassNameW(h, c, 256)
        t = ctypes.create_unicode_buffer(256)
        u32.GetWindowTextW(h, t, 256)
        r = wt.RECT()
        u32.GetWindowRect(h, ctypes.byref(r))
        rows.append({"n": t.value, "c": c.value, "t": "hwnd",
                     "r": [r.left, r.top, r.right - r.left, r.bottom - r.top],
                     "off": 0, "en": 1 if u32.IsWindowEnabled(h) else 0, "aid": "", "hwnd": int(h)})
        return True

    u32.EnumChildWindows(wt.HWND(hwnd), EnumProc(cb), 0)
    return rows


def _win32_match(rows, name, cls):
    tn = (name or "").strip()
    cn = (cls or "").lower()
    hits = []
    for n in rows:
        if n["r"][2] <= 0 or n["r"][3] <= 0:
            continue
        # 名字与 class 各自独立判：窗口文字为空的子窗（如 Chrome 的 D3D 窗）只能凭 class 命中
        by_name = bool(tn) and bool((n["n"] or "").strip()) and (n["n"] == tn or tn in n["n"])
        by_cls = bool(cn) and cn in (n["c"] or "").lower()
        # 没给 --cls 时，名字也可能就是这个子窗的 class（Chrome 的 D3D 窗文字为空，只有 class）
        if not by_cls and tn and not (n["n"] or "").strip():
            by_cls = (n["c"] or "").strip().lower() == tn.lower()
        if by_name or by_cls:
            hits.append(n)
    seen, dedup = set(), []
    for n in hits:
        k = (n["c"], tuple(n["r"]), n["n"])
        if k in seen:
            continue
        seen.add(k)
        dedup.append(n)
    return dedup


# ==== L3：视觉 ====
def vision_find(name, window_title, timeout_ms=120000):
    """timeout_ms：手眼.py 子进程的硬超时（默认 120s 保持老行为；resolve 里按 L3 预算收紧）。"""
    args = [PY, os.path.join(HERE, "手眼.py"), "find", name]
    if window_title:
        args += ["--window", window_title]
    t0 = time.perf_counter()
    try:
        r = subprocess.run(args, capture_output=True, timeout=max(0.2, timeout_ms / 1000.0),
                           creationflags=NOSPAWN)
    except subprocess.TimeoutExpired:
        return None, "手眼.py 超时（%dms，按 L3 预算杀进程）" % int(timeout_ms), int((time.perf_counter() - t0) * 1000)
    ms = int((time.perf_counter() - t0) * 1000)
    text = (r.stdout or b"").decode("utf-8", "replace") + "\n" + (r.stderr or b"").decode("utf-8", "replace")
    j = None
    for line in reversed(text.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                j = json.loads(line)
                break
            except Exception:
                continue
    if j is None:
        return None, "手眼.py 输出里没有 JSON：%s" % text[-160:], ms
    return j, None, ms


def _hand():
    """手眼.py 当模块用：--by tpl 要按元素库里的模板路径直接定位，不再按名字二次查库。"""
    import importlib.util as _ilu
    spec = _ilu.spec_from_file_location("spine_hand", os.path.join(HERE, "手眼.py"))
    m = _ilu.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def vision_find_template(tpl):
    """按一条模板路径做视觉定位（color → edge）。box 是屏幕绝对坐标，和 手眼.py find 一致。
    慢是有原因的，这里把耗时拆开带回去：截屏一张整屏 PNG + 匹配器（匹配器在 脊髓.py 子进程里跑，
    这是既有视觉链路的边界，不在本卡重写）。"""
    if not tpl or not os.path.exists(tpl):
        return None, "模板不存在：%s" % tpl, 0
    t0 = time.perf_counter()
    brk = {}
    try:
        han = _hand()
        t1 = time.perf_counter()
        shot = han.capture()
        brk["capture"] = int((time.perf_counter() - t1) * 1000)
        if not shot:
            return None, "截屏失败（拿不到画面，按纪律停手不猜）", int((time.perf_counter() - t0) * 1000)
        t2 = time.perf_counter()
        r = han.locate_best(shot, tpl=tpl)
        brk["match"] = int((time.perf_counter() - t2) * 1000)
    except Exception as e:
        return None, "模板定位异常：%s: %s" % (type(e).__name__, e), int((time.perf_counter() - t0) * 1000)
    ms = int((time.perf_counter() - t0) * 1000)
    if not r or not r.get("ok"):
        return None, "模板 %s 没匹配上（color<0.80，edge 也没到）" % os.path.basename(tpl), ms
    r = dict(r)
    r["tpl"] = tpl
    r["ms_break"] = brk
    return r, None, ms


def _box_inside_window(box, win_rect, pad=8):
    l, t, w, h = [int(x) for x in box]
    wl, wt_, ww, wh = win_rect
    cx, cy = l + w // 2, t + h // 2
    return (wl - pad) <= cx <= (wl + ww + pad) and (wt_ - pad) <= cy <= (wt_ + wh + pad)


def point_identity(x, y):
    """落点上的 UIA 身份（给视觉命中回填名字）"""
    j, err = _HELP.call("point --x %d --y %d" % (int(x), int(y)))
    if j is None:
        return None
    n = (j.get("nodes") or [None])[0]
    if not n:
        return None
    return {"uia_name": n.get("n"), "type": n.get("t"), "class": n.get("c"), "rect": n.get("r"),
            "engine": "uia-net"}


# ==== 网页层（CDP，2026-11-25）====
# 背景：Chromium 只在应用侧开了无障碍（AX）时才把渲染层树交给 UIA——edge://accessibility 自述
# 「UIA clients: None」，WM_GETOBJECT / UIA 事件监听 / --force-renderer-accessibility 三种外部激活
# 在本机全部失败（见 交接\脊髓-UIA统一识别层）。所以浏览器窗口里「按名字找元素」只能走 CDP：
# DOM 就是语义树（aria-label/title/placeholder/alt/文本），屏幕坐标 = 渲染视口
# (Chrome_RenderWidgetHostHWND) 左上角 + CSS 坐标 × dpr；点击用 Input.dispatchMouseEvent，
# 天然按 CSS 坐标落点，不经过 UIA 的 3 节点空壳。
# 开关：SPINE_WEB=0 关；SPINE_CDP_PORTS 覆盖端口（默认 9223,9222,9333,9300,9230,9229）。
# 2026-11-27：DSH 的调试端口是 9223（9222 留给 Edge 自动化），原来默认表里没有 9223，
# 结果 see/resolve 在 DSH 窗口上永远查不到 page，还白等一次 9222 的超时。
WEB_DEFAULT_PORTS = "9223,9222,9333,9300,9230,9229"
BROWSER_EXES = ("msedge.exe", "chrome.exe", "chromium.exe", "brave.exe")
# 2026-11-26：Electron 应用也能开 --remote-debugging-port，CDP 一样能读 AX 树/投递点击。
# 只放行明确确认过的（标题还要精确对上窗口标题才认），别把任意进程都当浏览器。
ELECTRON_EXES = ("dsh next.exe", "dsh-next.exe", "electron.exe", "kimi.exe", "qianwen.exe")
_CDP_MOD = [None]
_WEB_PORT = [None]
_PORT_DEAD = {}   # 端口 → 死刑到期时间戳（监听但不应答的端口，别每调用都等超时）
# 25.36 auto 判层：绑定失败（端口没开/标题对不上）按「窗口」缓存 60s，期间 auto 不再重探。
# 只缓存「不是这一下能变好的」原因（最小化/刚恢复的渲染子窗不缓存，用户一恢复就该立刻能试）。
_WEB_MISS = {}
_WEB_MISS_TTL = 60.0
WEB_PROBE_TIMEOUT = 0.3   # 单端口 /json/list 探测上限（候选端口逐个探，每个 <300ms，只探在监听的）
_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_k32.OpenProcess.restype = wt.HANDLE
_k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
_k32.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
_k32.CloseHandle.argtypes = [wt.HANDLE]


def web_enabled():
    return os.environ.get("SPINE_WEB", "1") != "0"


def _cdp_mod():
    """_cdp.py 只加载一次（websockets 同步客户端，不引第三方依赖）。"""
    if _CDP_MOD[0] is None:
        import importlib.util
        spec = importlib.util.spec_from_file_location("_spine_cdp", os.path.join(HERE, "_cdp.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _CDP_MOD[0] = mod
    return _CDP_MOD[0]


def _web_ports():
    raw = os.environ.get("SPINE_CDP_PORTS") or WEB_DEFAULT_PORTS
    out = []
    for p in str(raw).split(","):
        p = p.strip()
        if p.isdigit():
            out.append(int(p))
    return out


DEBUG_PORTS = os.path.join(HERE, "调试端口.json")


def _read_debug_ports():
    try:
        with open(DEBUG_PORTS, "r", encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def registered_ports():
    """读调试端口登记表：{port: {pid, exe, window, url, at, last_fail?}}。"""
    return _read_debug_ports()


def _register_debug_port(port, pid, exe, window, url):
    """web_page_for_window 成功绑定 page 后，登记这个调试端口（覆盖更新）。"""
    try:
        d = _read_debug_ports()
        d[str(port)] = {"pid": pid, "exe": exe or "", "window": (window or "")[:80],
                        "url": url or "", "at": time.strftime("%Y-%m-%d %H:%M:%S")}
        with open(DEBUG_PORTS, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
    except Exception:
        pass


def _register_debug_port_fail(port, err):
    """端口绑定失败（超时/拒绝/复位，DEAD）时记 last_fail（不覆盖成功记录）。"""
    try:
        d = _read_debug_ports()
        e = d.setdefault(str(port), {})
        e["last_fail"] = {"err": err, "at": time.strftime("%Y-%m-%d %H:%M:%S")}
        d[str(port)] = e
        with open(DEBUG_PORTS, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
    except Exception:
        pass


def _proc_exe(pid):
    """进程映像名（小写、不含路径）。取不到返回空串。"""
    h = _k32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        b = ctypes.create_unicode_buffer(1024)
        n = wt.DWORD(1024)
        if not _k32.QueryFullProcessImageNameW(h, 0, b, ctypes.byref(n)):
            return ""
        return os.path.basename(b.value).lower()
    finally:
        _k32.CloseHandle(h)


def _html_unescape(s):
    """CDP /json 里的标题是 HTML 转义过的（&amp;），窗口标题是原文；比较前先还原。"""
    try:
        return html.unescape(s or "")
    except Exception:
        return s


def _win_page_title(title):
    """浏览器窗口标题 → 当前页标题：去掉「和另外 N 个页面」（在中间也要去）与尾部 Profile/浏览器段。"""
    t = _html_unescape((title or "").replace("\u200b", "")).strip()
    t = re.sub(r"\s*和另外\s*\d+\s*个页面", "", t)
    parts = t.split(" - ")
    while len(parts) > 1:
        tail = parts[-1].strip().lower()
        if (tail in BROWSER_EXES or tail in ("microsoft edge", "google chrome", "chromium", "brave")
                or tail == "个人" or tail.startswith("profile") or tail.startswith("配置")):
            parts.pop()
        else:
            break
    return " - ".join(parts).strip()


def _web_http(port, path, timeout=0.5):
    import urllib.request
    with urllib.request.urlopen("http://127.0.0.1:%d%s" % (port, path), timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def _web_listening_ports():
    """本机 LISTEN 的 TCP 端口集合（GetExtendedTcpTable）。用来跳过没开的调试端口：
    实测对关闭的端口做 HTTP 探测，每次要等 ~500ms 才拿到拒绝（沙箱行为），4 个端口就是 1.5s。"""
    try:
        iphlp = ctypes.WinDLL("iphlpapi")
    except Exception:
        return None

    class MIB_TCPROW_OWNER_PID(ctypes.Structure):
        _fields_ = [("dwState", wt.DWORD), ("dwLocalAddr", wt.DWORD), ("dwLocalPort", wt.DWORD),
                    ("dwRemoteAddr", wt.DWORD), ("dwRemotePort", wt.DWORD), ("dwOwningPid", wt.DWORD)]

    sz = wt.DWORD(0)
    iphlp.GetExtendedTcpTable(None, ctypes.byref(sz), False, 2, 3, 0)  # AF_INET / OWNER_PID_LISTENER
    if not sz.value:
        return None
    buf = ctypes.create_string_buffer(sz.value)
    if iphlp.GetExtendedTcpTable(buf, ctypes.byref(sz), False, 2, 3, 0) != 0:
        return None
    n = ctypes.cast(buf, ctypes.POINTER(wt.DWORD)).contents.value
    rows = ctypes.cast(ctypes.byref(buf, 4), ctypes.POINTER(MIB_TCPROW_OWNER_PID))
    out = set()
    for i in range(n):
        raw = rows[i].dwLocalPort & 0xFFFF  # 低 16 位是网络序
        out.add(((raw & 0xFF) << 8) | ((raw >> 8) & 0xFF))
    return out


def web_page_for_window(win):
    """窗口 → CDP page。①进程必须是浏览器；②page 标题与窗口标题里的当前页标题对得上。
    返回 (page, None) 或 (None, why)；多个同分不猜。

    重试（2026-11-25 三修）：页面刚跳转/刚开标签时，/json/list 里这一条会短暂缺失或标题为空，
    这时立刻判 miss 会让「点了没反应」。所以「端口能查、但没有标题匹配的 page」时短退避重读
    最多 3 轮（120ms/轮），并把 retries 记进回执；端口异常（没开/连不上）不重试，直接返回原因。
    """
    exe = win.get("_exe") or _proc_exe(win.get("pid"))
    if not exe:
        return None, "取不到进程名（pid=%s）" % win.get("pid")
    if not any(b in exe for b in BROWSER_EXES) and not any(b in exe for b in ELECTRON_EXES):
        return None, "不是浏览器/Electron 进程（%s）" % exe
    want = _win_page_title(win["title"])
    ports = list(_web_ports())
    # 25.36：登记表里记过这个 pid 的端口排最前，并把表里多出来的端口一并纳入候选
    #（用户用 --remote-debugging-port=9300 这类非默认端口时，第一次绑定后就能复用）。
    try:
        _regd = win.get("_regs") or _read_debug_ports()
        _ownp = [int(p) for p, v in _regd.items()
                 if str((v or {}).get("pid") or "") == str(win.get("pid"))]
    except Exception:
        _ownp = []
    if _ownp:
        ports = _ownp + [p for p in ports if p not in _ownp]
    listen = _web_listening_ports()
    if listen is not None:
        ports = [p for p in ports if p in listen]
        if not ports:
            return None, "候选 CDP 端口 %s 都没在监听（用 --remote-debugging-port=9222 开浏览器）" % (_web_ports(),)
    if _WEB_PORT[0] in ports:
        ports.remove(_WEB_PORT[0])
        ports.insert(0, _WEB_PORT[0])
    hits, errs, attempts = [], [], 0
    # 2026-11-27：有的端口在监听但不应答（9222 被一个卡死的 Edge 占着，连一次等 1.5s），
    # 每次调用都白等一遍。超时/拒绝的端口记 60 秒死刑，期间直接跳过。
    _now = time.time()
    ports = [p for p in ports if _PORT_DEAD.get(p, 0) < _now]
    if not ports:
        return None, "候选 CDP 端口 %s 全部没应答（60 秒内不重试）" % (_web_ports(),)
    for attempt in range(3):
        attempts = attempt + 1
        hits, errs = [], []
        for port in ports:
            try:
                pages = [t for t in _web_http(port, "/json/list", timeout=WEB_PROBE_TIMEOUT) if t.get("type") == "page"]
            except Exception as e:
                errs.append("%d:%s" % (port, e.__class__.__name__))
                if e.__class__.__name__ in ("TimeoutError", "ConnectionRefusedError", "ConnectionResetError"):
                    _PORT_DEAD[port] = time.time() + 60
                    _register_debug_port_fail(port, e.__class__.__name__)
                continue
            for p in pages:
                pt = _html_unescape((p.get("title") or "").replace("\u200b", "").strip())
                if not pt:
                    continue
                score = 0
                if pt == want:
                    score = 3
                elif len(pt) >= 3 and (pt in (win["title"] or "") or (want and want in pt)):
                    score = 2
                if score:
                    hits.append((score, port, p))
        if hits:
            break
        if len(errs) == len(ports):  # 所有端口都查不了：重试也没用
            break
        if attempt < 2:
            time.sleep(0.12)
    retries = attempts - 1
    if not hits:
        return None, "CDP 端口 %s 上没有标题对得上的 page（窗口当前页标题=「%s」；端口异常=%s；重试 %d 次）" % (
            _web_ports(), want, ",".join(errs) or "无", retries)
    hits.sort(key=lambda x: (-x[0], x[1]))
    # 窗口归属校验（2026-11-25 三修补二）：标题对上的 page 未必属于这个窗口——**非活动标签页**的 target
    # 会残留（visibilityState=hidden、dev 视口还是旧尺寸 1600x900@dpr1），同站开两个窗口时标题也会撞。
    # 注意：窗口被别的窗口完全遮挡时，只要它仍是活动标签，visibilityState 依旧是 visible、视口也是新值
    #（2026-11-25 复测确认），所以 hidden≈「这页不是当前标签」，跟遮挡无关。
    # 判据：page 的 dev 视口（innerWidth/Height×dpr）必须对得上这个窗口的 Chrome_RenderWidgetHostHWND。
    sizes, tried = [], []
    try:
        for r in win32_children(win["hwnd"]):
            if (r.get("c") or "") == "Chrome_RenderWidgetHostHWND" and r["r"][2] > 0 and r["r"][3] > 0:
                sizes.append((int(r["r"][2]), int(r["r"][3])))
    except Exception:
        pass
    cands = []
    for score, port, p in hits:
        try:
            c = _cdp_mod().CDP(p.get("webSocketDebuggerUrl"), timeout=1.5)
            d = c.eval("(function(){return {iw:window.innerWidth,ih:window.innerHeight,"
                       "dpr:window.devicePixelRatio,vis:document.visibilityState,"
                       "focus:document.hasFocus(),sx:window.screenX,sy:window.screenY};})()") or {}
            try:
                c.close()
            except Exception:
                pass
            dw = int(round((d.get("iw") or 0) * (d.get("dpr") or 1)))
            dh = int(round((d.get("ih") or 0) * (d.get("dpr") or 1)))
            vis = d.get("vis")
            focus = bool(d.get("focus"))
        except Exception as e:
            tried.append({"title": _short(p.get("title"), 30), "err": e.__class__.__name__})
            continue
        size_ok = any(abs(dw - w) <= 12 and abs(dh - h) <= 12 for (w, h) in sizes)
        if not sizes:
            # 拿不到渲染子窗（Edge 158 起窗口里只剩 Intermediate D3D Window，2026-11-28 实测）：
            # 改用两条外部量认领——① 客户区宽 / innerWidth 落在 0.4–4；② screenX/Y×该比例 ≈ 窗口左上角。
            # 仍然要求两个数都对得上，比「只要标题对上」严格，不会把另一个窗口的页面认成这个窗口的。
            _cl = _web_client_rect(win["hwnd"])
            _iw = float(d.get("iw") or 0)
            _sx = float(d.get("dpr") or 1) or 1.0
            if _cl and _iw >= 50:
                _k = _cl[2] / _iw
                if not (0.4 <= _k <= 4.0):
                    _k = 0.0
                elif abs(_cl[2] - _iw * _sx) > max(24.0, 0.02 * _cl[2]):
                    _sx = _k
                if _k:
                    size_ok = (abs(float(d.get("sx") or 0) * _sx - float(win["rect"][0])) <= 24
                               and abs(float(d.get("sy") or 0) * _sx - float(win["rect"][1])) <= 24)
                    tried.append({"bind": "client", "k": round(_k, 4), "sx": round(_sx, 4)})
        tried.append({"title": _short(p.get("title"), 30), "dev": [dw, dh], "vis": vis,
                      "focus": focus, "size_ok": size_ok})
        if size_ok:
            cands.append((0 if focus else 1, -score, port, p, focus))
    if not cands:
        if not sizes:
            _why = "这个窗口没有可用的渲染子窗（Chrome_RenderWidgetHostHWND）——多半是最小化/刚恢复，先把窗口还原再试"
        else:
            _why = "标题对上的 page 尺寸都和这个窗口的渲染子窗对不上——多半是旧标签页残留（后台标签报的是旧视口），切到目标标签再试"
        return None, "%s（%s；窗口渲染子窗=%s）" % (
            _why, json.dumps(tried, ensure_ascii=False)[:300], sizes[:3])
    # 同窗口同标题的双标签（一前台一后台）尺寸完全相同，视口判据失效（2026-11-25 复核抓出）：
    # 用 document.hasFocus() 区分——后台标签 visibilityState 仍是 visible，不可靠；hasFocus 才准。
    cands.sort(key=lambda x: (x[0], x[1]))
    if len(cands) > 1 and cands[0][0] == cands[1][0]:
        return None, "同窗口有 %d 个标题、尺寸都一样的 page，document.hasFocus 区分不出前台（focus=%s）——切到目标标签再试" % (
            len(cands), [c[4] for c in cands][:4])
    _pref, _negscore, _port, _page, _focus = cands[0]
    picked = (-_negscore, _port, _page)
    score, port, p = picked
    _WEB_PORT[0] = port  # 下次先探这个端口（有命中的端口通常就是浏览器调试端口）
    _register_debug_port(port, win.get("pid"), exe, win.get("title"), p.get("url"))
    # 同标题的 page 可能开在两个窗口里（CDP 的 screenX/screenY 才能区分是谁）。web_find 会逐个
    # 试这些备选、用 screenX×dpr≈窗口左上角 来认领——所以这里把同分候选一并带出去，别只给第一个。
    alts = []
    for sc, po, pp in hits[1:]:
        if pp.get("id") == p.get("id") or len(alts) >= 3:
            continue
        alts.append({"port": po, "id": pp.get("id"), "title": pp.get("title"), "url": pp.get("url"),
                     "ws": pp.get("webSocketDebuggerUrl"), "match": sc})
    return {"port": port, "id": p.get("id"), "title": p.get("title"), "url": p.get("url"),
            "ws": p.get("webSocketDebuggerUrl"), "match": score, "retries": retries,
            "alts": alts}, None


_WEB_JS = r"""
(function () {
  var NAME = %s, FUZZY = %s;
  function norm(s) { return (s || '').replace(/\s+/g, ' ').trim(); }
  var out = [];
  var els = [];
  var all = document.querySelectorAll('*');
  for (var i = 0; i < all.length; i++) {
    var el = all[i];
    var tag0 = el.tagName.toLowerCase();
    if (tag0 === 'html' || tag0 === 'body') continue;  // 整页容器不是控件
    var attrs = [el.getAttribute('aria-label'), el.getAttribute('title'),
                 el.getAttribute('placeholder'), el.getAttribute('alt')];
    var hows = ['aria-label', 'title', 'placeholder', 'alt'];
    var cand = null, how = null, strong = false;
    for (var j = 0; j < attrs.length; j++) {
      var v = norm(attrs[j]);
      if (!v) continue;
      if (v === NAME) { cand = v; how = hows[j]; strong = true; break; }
      if (FUZZY && cand === null && v.indexOf(NAME) >= 0) { cand = v; how = hows[j]; }
    }
    if (!cand) {
      var tx = norm(el.innerText);
      if (tx && tx.length <= 80) {
        if (el.children.length === 0) {
          if (tx === NAME) { cand = tx; how = 'text'; strong = true; }
          else if (FUZZY && tx.indexOf(NAME) >= 0) { cand = tx; how = 'text'; }
        } else {
          // 非叶子（2026-11-25 三修）：React 常把按钮文案拆进多个 span（<span>确认</span><span>提交</span>），
          // 每个叶子只拿到半截，整词只能由容器命中。只接受「容器整体文本就等于这个名字」，
          // 且限长 80 字、排除 html/body，避免把整页大容器当控件；容器中心点仍会落到子节点上，
          // 事件冒泡回容器，点击语义不变。命中时 how 标成 text-container，回执里能看出走的是这条。
          if (tx === NAME) { cand = tx; how = 'text-container'; strong = true; }
          else if (FUZZY && tx.indexOf(NAME) >= 0) { cand = tx; how = 'text-container'; }
        }
      }
    }
    if (!cand) continue;
    var r = el.getBoundingClientRect();
    if (r.width < 4 || r.height < 4) continue;
    var st = getComputedStyle(el);
    if (st.visibility === 'hidden' || st.display === 'none') continue;
    var cx = r.left + r.width / 2, cy = r.top + r.height / 2;
    if (cx < 0 || cy < 0 || cx >= window.innerWidth || cy >= window.innerHeight) continue;
    var top = document.elementFromPoint(cx, cy);
    var hit = !!(top && (top === el || el.contains(top) || top.contains(el)));
    out.push({tag: el.tagName.toLowerCase(), text: norm(el.innerText).slice(0, 60),
              how: how, strong: strong, rect: [r.left, r.top, r.width, r.height],
              role: el.getAttribute('role') || '', id: el.id || '',
              cls: (el.getAttribute('class') || '').slice(0, 60),
              hit_check: hit, top_tag: top ? top.tagName.toLowerCase() : ''});
    els.push(el);
    if (out.length >= 400) break;
  }
  // 去重（2026-11-25 三修补）：同一段文字从叶子到容器逐层都会命中（<a>投稿</a> 里还有 <div>投稿</div>），
  // 只保留最深的那个，否则「精确同名 2 个，不猜」永远点不下去。
  var keepIdx = [];
  for (var qi = 0; qi < out.length; qi++) {
    var isAnc = false;
    for (var qj = 0; qj < out.length; qj++) {
      if (qi === qj) continue;
      if (out[qj].text === out[qi].text && els[qi] !== els[qj] && els[qi].contains(els[qj])) { isAnc = true; break; }
    }
    if (!isAnc) keepIdx.push(qi);
  }
  if (keepIdx.length !== out.length) {
    var o2 = [], e2 = [];
    for (var qk = 0; qk < keepIdx.length; qk++) { o2.push(out[keepIdx[qk]]); e2.push(els[keepIdx[qk]]); }
    out = o2; els = e2;
  }
  out.sort(function (a, b) {
    return (b.strong - a.strong) || (b.hit_check - a.hit_check)
      || ((a.rect[2] * a.rect[3]) - (b.rect[2] * b.rect[3]));
  });
  return {url: location.href, title: document.title, dpr: window.devicePixelRatio,
          iw: window.innerWidth, ih: window.innerHeight,
          sx: window.screenX, sy: window.screenY,
          count: out.length, elements: out.slice(0, 40)};
})()
"""


class _WebVP(list):
    """视口矩形 [x,y,w,h]（物理像素），并带上 CSS↔物理的比例 scale=(sx,sy)。

    为什么不用 dpr：Edge 158 起窗口里只留一个 `Intermediate D3D Window`，没有
    `Chrome_RenderWidgetHostHWND` 可量（2026-11-28 实测），旧办法直接判「找不到视口」。
    这时改用客户区反推比例，并把比例随视口一起交给换算函数，避免各处再假设 dpr。
    """
    scale = (1.0, 1.0)

    def __init__(self, rect, scale=None):
        super(_WebVP, self).__init__(rect)
        if scale:
            self.scale = (float(scale[0]), float(scale[1]))


def _web_client_rect(hwnd):
    """客户区在屏幕上的物理矩形 [x,y,w,h]；失败返回 None。"""
    try:
        cr = wt.RECT()
        if not u32.GetClientRect(int(hwnd), ctypes.byref(cr)):
            return None
        if cr.right <= cr.left or cr.bottom <= cr.top:
            return None
        pt = wt.POINT(0, 0)
        u32.ClientToScreen(int(hwnd), ctypes.byref(pt))
        return [int(pt.x), int(pt.y), int(cr.right - cr.left), int(cr.bottom - cr.top)]
    except Exception:
        return None


def _web_viewport(win, iw, ih, dpr, diag=None):
    """渲染视口在屏幕上的物理矩形。判据：Chrome_RenderWidgetHostHWND 的宽高 ≈ innerWidth/Height×dpr；
    同一个窗口里有多个同 class 子窗（后台标签页也在 EnumChildWindows 列表里，常在同一位置），
    所以再按「底边贴住客户区底边」（视口总在客户区最下面，工具栏在上面）挑，取底边最接近的。

    diag（2026-11-25 三修）：传入 dict 时把判定过程写进去——期望尺寸、客户区、每个候选子窗的
    类名/矩形/是否尺寸匹配、最终为什么选中或为什么没选中。视口找不到时不再只给一句「对不上」，
    回执里能直接看出是「没有 Chrome_RenderWidgetHostHWND」还是「有但尺寸对不上」。"""
    d = diag if isinstance(diag, dict) else None
    if d is not None:
        d["want"] = None
        d["client"] = None
        d["children"] = []
        d["picked"] = None
        d["reason"] = None
    try:
        want_w, want_h = float(iw) * float(dpr), float(ih) * float(dpr)
    except Exception:
        if d is not None:
            d["reason"] = "innerWidth/Height 或 dpr 不是数字（iw=%r ih=%r dpr=%r）" % (iw, ih, dpr)
        return None
    if d is not None:
        d["want"] = [round(want_w, 1), round(want_h, 1)]
    cr = wt.RECT()
    if not u32.GetClientRect(int(win["hwnd"]), ctypes.byref(cr)):
        if d is not None:
            d["reason"] = "GetClientRect 失败（hwnd=%s）" % win.get("hwnd")
        return None
    pt = wt.POINT(0, 0)
    u32.ClientToScreen(int(win["hwnd"]), ctypes.byref(pt))
    client_bottom = pt.y + (cr.bottom - cr.top)
    client_left = pt.x
    if d is not None:
        d["client"] = {"origin": [pt.x, pt.y], "size": [cr.right - cr.left, cr.bottom - cr.top],
                       "bottom": client_bottom}
    cands = []
    for r in win32_children(win["hwnd"]):
        cls = r.get("c") or ""
        if cls != "Chrome_RenderWidgetHostHWND":
            continue
        l, t, w, h = r["r"]
        ok_size = (w > 0 and h > 0 and abs(w - want_w) <= 4 and abs(h - want_h) <= 10)
        if d is not None:
            d["children"].append({"cls": cls, "rect": [int(l), int(t), int(w), int(h)],
                                  "size_ok": bool(ok_size),
                                  "bottom_gap": int(abs((t + h) - client_bottom))})
        if not ok_size:
            continue
        cands.append([int(l), int(t), int(w), int(h)])
    if not cands:
        fb = _web_viewport_from_client(win, iw, ih, dpr, d)
        if fb is not None:
            return fb
        if d is not None:
            d["reason"] = ("没有尺寸≈%.0f×%.0f 的 Chrome_RenderWidgetHostHWND（窗口里同 class 子窗 %d 个，"
                           "见 children），客户区反推也不成立（客户区=%s）——常见原因：窗口最小化/被别的窗口"
                           "完全遮住、innerWidth/Height 取错、或这个进程的页面不在这个窗口里") % (
                want_w, want_h, len(d["children"]) if d else 0, d.get("client") if d else None)
        return None
    cands.sort(key=lambda c: (abs((c[1] + c[3]) - client_bottom), abs(c[0] - client_left)))
    if d is not None:
        d["picked"] = cands[0]
        d["scale"] = [round(float(dpr), 4), round(float(dpr), 4)]
        d["match"] = "rwhw"
        d["reason"] = "按底边贴客户区挑（候选 %d 个）" % len(cands)
    return _WebVP(cands[0], (dpr, dpr))


def _web_viewport_from_client(win, iw, ih, dpr, d=None):
    """没有可量的渲染子窗时（Edge 158 只剩 Intermediate D3D Window），用客户区反推视口。

    依据：浏览器内容区宽度≈客户区宽度（可能差一条滚动条），内容区底边贴客户区底边，
    工具栏/标签栏都在它上面。比例 sx = 客户区宽 / innerWidth；若与 dpr 只差一点点
    （≤24px 或 2%，通常就是滚动条），仍用 dpr，免得把滚动条算进坐标系。
    """
    try:
        iw, ih = float(iw), float(ih)
    except Exception:
        return None
    if iw < 50 or ih < 50:
        return None
    cl = _web_client_rect(win["hwnd"])
    if not cl:
        return None
    cx, cy, cw, ch = cl
    kx = cw / iw
    if not (0.4 <= kx <= 4.0):
        return None
    sx = float(dpr or 1)
    if sx <= 0 or abs(cw - iw * sx) > max(24.0, 0.02 * cw):
        sx = kx
    hh = ih * sx
    if hh > ch + 8:
        return None
    rect = [int(cx), int(cy + ch - round(hh)), int(round(iw * sx)), int(round(hh))]
    if isinstance(d, dict):
        d["scale"] = [round(sx, 4), round(sx, 4)]
        d["match"] = "client"
        d["content"] = rect
        d["picked"] = rect
        d["reason"] = "没有渲染子窗，按客户区反推（客户区 %s，比例 %.4f）" % ([cw, ch], sx)
    return _WebVP(rect, (sx, sx))


def _web_screen_rect(css_rect, vp, dpr):
    x, y, w, h = [float(v) for v in css_rect]
    sc = getattr(vp, "scale", None) or (dpr, dpr)
    sx, sy = float(sc[0]), float(sc[1])
    return [int(round(vp[0] + x * sx)), int(round(vp[1] + y * sy)),
            int(round(w * sx)), int(round(h * sy))]


def web_text(win, maxlen=200000):
    """网页正文（CDP innerText）。给 verify --text 用：UIA 读不到网页字时走这里。
    返回 (text, info)；拿不到时 (None, why)。只看 body 正文，不读输入框 value（要读输入框用 eval）。"""
    page, why = web_page_for_window(win)
    if not page:
        return None, why
    try:
        c = _cdp_mod().CDP(page.get("ws") or page.get("webSocketDebuggerUrl"), timeout=2.5)
        try:
            d = c.eval("(function(){var b=document.body;"
                       "return {t:(b?b.innerText:'').slice(0,%d),n:document.title};})()" % int(maxlen)) or {}
        finally:
            try:
                c.close()
            except Exception:
                pass
        return str(d.get("t") or ""), {"title": d.get("n"), "port_page": _short(page.get("title"), 40)}
    except Exception as e:
        return None, "cdp:%s:%s" % (e.__class__.__name__, str(e)[:80])


def web_find_css(win, css, timeout_ms=800):
    """CDP DOM 按 CSS 选择器找元素（2026-11-28.33）。
    为什么：B站首页搜索框这类元素没有稳定名字（placeholder 随机），链里按名字找不到；
    它们有稳定结构（input.nav-search-input），选择器比名字可靠。"""
    t0 = time.perf_counter()
    page, perr = web_page_for_window(win)
    if not page:
        return {"ok": False, "why": perr, "ms": int((time.perf_counter() - t0) * 1000)}
    try:
        c = _cdp_mod().CDP(page["ws"], timeout=max(1.0, timeout_ms / 1000.0))
    except Exception as e:
        return {"ok": False, "why": "CDP 连不上（%s）：%s" % (page["ws"], e),
                "ms": int((time.perf_counter() - t0) * 1000), "page": page}
    js = ("(function(){var e=null;try{e=document.querySelector(%s);}catch(err){return {count:0,err:String(err)};}"
          "if(!e)return {count:0,iw:innerWidth,ih:innerHeight,dpr:devicePixelRatio,"
          "sx:screenX,sy:screenY,url:location.href,title:document.title};"
          "var r=e.getBoundingClientRect();"
          "return {count:1,iw:innerWidth,ih:innerHeight,dpr:devicePixelRatio,"
          "sx:screenX,sy:screenY,url:location.href,title:document.title,"
          "elements:[{tag:e.tagName,text:(e.innerText||e.value||e.placeholder||'').slice(0,60),"
          "rect:[r.left,r.top,r.width,r.height],strong:true}]};})()") % json.dumps(css, ensure_ascii=False)
    d = {}
    try:
        d = c.eval(js) or {}
    except Exception as e:
        return {"ok": False, "why": "CDP 求值失败：%s" % e, "page": page,
                "ms": int((time.perf_counter() - t0) * 1000)}
    finally:
        try:
            c.close()
        except Exception:
            pass
    ms = int((time.perf_counter() - t0) * 1000)
    if not d.get("elements"):
        return {"ok": False, "why": d.get("err") or ("DOM 里没有匹配「%s」的元素" % css),
                "page": page, "ms": ms, "url": d.get("url"), "title": d.get("title")}
    vdiag = {}
    vp = _web_viewport(win, d.get("iw") or 0, d.get("ih") or 0, d.get("dpr") or 1, vdiag)
    return {"ok": True, "page": page, "data": d, "elements": d.get("elements") or [],
            "viewport": vp, "viewport_diag": vdiag, "dpr": d.get("dpr") or 1, "ms": ms,
            "bind_ok": _bind_ok(d, win, d.get("dpr") or 1, getattr(vp, "scale", None)),
            "url": d.get("url")}


def web_click_selector(win, css_sel, dry=True):
    """按 CSS 选择器 CDP 直点（2026-11-28.33）。只对网页壳有效，点前 STOP 检查照旧。"""
    t0 = time.perf_counter()
    wf = web_find_css(win, css_sel)
    if not wf.get("ok"):
        return {"ok": False, "source": "web", "tier": "L1s", "engine": "cdp", "by": "web",
                "window": win["title"], "hwnd": win["hwnd"], "selector": css_sel,
                "ms": int((time.perf_counter() - t0) * 1000), "why": wf.get("why")}
    el = (wf.get("elements") or [{}])[0]
    page = wf["page"]
    vp = wf.get("viewport")
    rect = _web_screen_rect(el["rect"], vp, wf.get("dpr") or 1)
    center = [int(rect[0] + rect[2] // 2), int(rect[1] + rect[3] // 2)]
    css = [el["rect"][0] + el["rect"][2] / 2.0, el["rect"][1] + el["rect"][3] / 2.0]
    base = {"ok": True, "source": "web", "tier": "L1s", "engine": "cdp", "by": "web",
            "selector": css_sel, "window": win["title"], "hwnd": win["hwnd"],
            "rect": rect, "center": center, "visible": True, "enabled": True,
            "event": "MouseEvent", "kind": "mouse",
            "web": {"port": page["port"], "target_id": page["id"], "title": page["title"],
                    "url": wf.get("url"), "method": "cdp-selector",
                    "element": {"tag": el.get("tag"), "text": _short(el.get("text"), 60),
                                "rect_css": [round(v, 1) for v in el["rect"]]},
                    "viewport": vp, "dpr": wf.get("dpr")}}
    if dry:
        return dict(base, dry=True, would_click=True, click_via="cdp", at=center,
                    css_point=[round(css[0], 1), round(css[1], 1)],
                    ms=int((time.perf_counter() - t0) * 1000))
    if os.path.exists(STOPF):
        return {"ok": False, "source": "web", "tier": "L1s", "why": "STOP 文件存在，未点击",
                "ms": int((time.perf_counter() - t0) * 1000)}
    c = _cdp_mod().CDP(page["ws"], timeout=5)
    hit_after = None
    try:
        c.send("Input.dispatchMouseEvent", type="mouseMoved", x=css[0], y=css[1])
        c.send("Input.dispatchMouseEvent", type="mousePressed", x=css[0], y=css[1],
               button="left", clickCount=1)
        c.send("Input.dispatchMouseEvent", type="mouseReleased", x=css[0], y=css[1],
               button="left", clickCount=1)
        hit_after = _elem_at(c, css[0], css[1])
    except Exception as e:
        return dict(base, ok=False, why="CDP 点击失败：%s" % e,
                    ms=int((time.perf_counter() - t0) * 1000))
    finally:
        try:
            c.close()
        except Exception:
            pass
    _ha = hit_after or {}
    _same = None
    if isinstance(_ha, dict) and _ha.get("tag") and isinstance(_ha.get("rect"), list):
        _der = max(abs(float(_ha["rect"][i]) - float(el["rect"][i])) for i in range(4))
        _same = (str(_ha.get("tag") or "").upper() == str(el.get("tag") or "").upper()) and _der <= 2.0
        _ha["rect_delta"] = round(_der, 2)
    return dict(base, dry=False, clicked=True, click_via="cdp", at=center,
                css_point=[round(css[0], 1), round(css[1], 1)],
                hit_after=_ha, hit_same=_same, ms=int((time.perf_counter() - t0) * 1000))


def web_type(win, text, selector=None):
    """CDP 往网页里打字（2026-11-28.34）：Input.insertText，不走真实键盘、不抢前台。
    证据：打之前/之后读 `document.activeElement` 的值长度——读不到就如实说读不到。"""
    t0 = time.perf_counter()
    if isinstance(win, str):
        win, _w = pick_window(win)
        if not win:
            return {"ok": False, "source": "web", "why": _w}
    page, perr = web_page_for_window(win)
    if not page:
        return {"ok": False, "source": "web", "why": perr}
    c = _cdp_mod().CDP(page["ws"], timeout=5)
    try:
        if selector:
            c.eval("(function(){var e=document.querySelector(%s);if(e)e.focus();return !!e;})()"
                   % json.dumps(selector, ensure_ascii=False))
        js_len = ("(function(){var e=document.activeElement;if(!e)return {found:false};"
                  "return {found:true,tag:e.tagName,val:String(e.value==null?'':e.value).length,"
                  "ph:e.placeholder||''};})()")
        before = c.eval(js_len) or {}
        c.send("Input.insertText", text=str(text))
        after = c.eval(js_len) or {}
        return {"ok": True, "source": "web", "chars": len(str(text)),
                "field_before": before, "field_after": after,
                "changed": (before.get("val") != after.get("val")),
                "ms": int((time.perf_counter() - t0) * 1000)}
    except Exception as e:
        return {"ok": False, "source": "web", "why": "CDP 打字失败：%s" % e,
                "ms": int((time.perf_counter() - t0) * 1000)}
    finally:
        try:
            c.close()
        except Exception:
            pass


def web_key(win, key="ENTER"):
    """CDP 发一个键（2026-11-28.34）：只实现常用的 Enter/Esc/Tab/Backspace。"""
    t0 = time.perf_counter()
    if isinstance(win, str):
        win, _w = pick_window(win)
        if not win:
            return {"ok": False, "source": "web", "why": _w}
    page, perr = web_page_for_window(win)
    if not page:
        return {"ok": False, "source": "web", "why": perr}
    table = {"ENTER": (13, "Enter", "\r"), "ESC": (27, "Escape", ""),
             "TAB": (9, "Tab", ""), "BACKSPACE": (8, "Backspace", "")}
    k = str(key or "").upper()
    if k not in table:
        return {"ok": False, "source": "web", "why": "webkey 只认 ENTER/ESC/TAB/BACKSPACE",
                "key": key}
    vk, name, txt = table[k]
    c = _cdp_mod().CDP(page["ws"], timeout=5)
    try:
        c.send("Input.dispatchKeyEvent", type="rawKeyDown", windowsVirtualKeyCode=vk,
               key=name, code=name, text=txt)
        c.send("Input.dispatchKeyEvent", type="keyUp", windowsVirtualKeyCode=vk,
               key=name, code=name)
        return {"ok": True, "source": "web", "key": k,
                "ms": int((time.perf_counter() - t0) * 1000)}
    except Exception as e:
        return {"ok": False, "source": "web", "why": "CDP 按键失败：%s" % e}
    finally:
        try:
            c.close()
        except Exception:
            pass


def web_find(win, name, fuzzy=False, timeout_ms=800):
    """CDP DOM 按名字找元素。返回 pool（精确命中优先；fuzzy 时收包含命中）。"""
    t0 = time.perf_counter()
    page, perr = web_page_for_window(win)
    if not page:
        return {"ok": False, "why": perr, "ms": int((time.perf_counter() - t0) * 1000)}
    try:
        c = _cdp_mod().CDP(page["ws"], timeout=max(1.0, timeout_ms / 1000.0))
    except Exception as e:
        return {"ok": False, "why": "CDP 连不上（%s）：%s" % (page["ws"], e),
                "ms": int((time.perf_counter() - t0) * 1000), "page": page}
    d, jerr = {}, None
    try:
        js = _WEB_JS % (json.dumps(name, ensure_ascii=False), "true" if fuzzy else "false")
        d = c.eval(js) or {}
    except Exception as e:
        jerr = "CDP 求值失败：%s" % e
    finally:
        try:
            c.close()
        except Exception:
            pass
    ms = int((time.perf_counter() - t0) * 1000)
    if not (d.get("elements") or []):
        return {"ok": False, "why": jerr or "DOM 里没有能对上「%s」的元素（整页 %s 个候选节点）"
                % (name, d.get("count")), "page": page, "ms": ms,
                "url": d.get("url"), "title": d.get("title"), "elements_total": d.get("count")}
    vdiag = {}
    vp = _web_viewport(win, d.get("iw") or 0, d.get("ih") or 0, d.get("dpr") or 1, vdiag)
    bind_ok = _bind_ok(d, win, d.get("dpr") or 1, getattr(vp, "scale", None))
    used, tried = page, [page.get("id")]
    # 同标题 page 开在另一个窗口时，它的 iw/ih/dpr 与本窗子窗对不上（视口算不出来）——用 screenX/screenY
    # 认领正确的那个：CDP 的 screenX×dpr 应等于窗口左上角。逐个备选试，找到绑定成立的就换过去。
    if not bind_ok or vp is None:
        for alt in page.get("alts") or []:
            tried.append(alt.get("id"))
            ad, aj, avp, avd, abok = _web_one_page(win, alt, name, fuzzy, timeout_ms)
            if ad is None or not abok:
                continue
            if avp is not None or not bind_ok:
                d, jerr, vp, vdiag, bind_ok, used = ad, aj, avp, avd, abok, alt
                break
    exact = [e for e in (d.get("elements") or []) if e.get("strong")]
    pool = exact if exact else (list(d.get("elements") or []) if fuzzy else [])
    # 2026-11-26 试过「同名多个时优先 button」，在 DSH 侧栏反而更差：button 的中心被角标 div 盖住，
    # elementFromPoint 自检直接判 miss；点同名 span 会冒泡到 button，语义一样且更稳。故不改 pool 顺序。
    return {"ok": bool(pool), "page": used, "data": d, "elements": d.get("elements") or [],
            "pool": pool, "mode": "exact" if exact else ("contains" if pool else "none"),
            "viewport": vp, "viewport_diag": vdiag, "dpr": d.get("dpr") or 1, "ms": ms,
            "bind_ok": bind_ok, "alts_tried": tried, "url": d.get("url")}


def _bind_ok(d, win, dpr, scale=None):
    """CDP page 是否属于这个窗口：screenX/screenY（窗口左上角的 CSS 坐标）×比例 ≈ 窗口 rect 左上角。

    比例优先用视口实测的 scale（客户区反推时它未必等于 dpr）。"""
    sc = scale if scale else (dpr, dpr)
    try:
        sx, sy = float(sc[0]), float(sc[1])
    except Exception:
        sx = sy = float(dpr or 1)
    try:
        return (abs(float(d.get("sx", 0)) * sx - float(win["rect"][0])) <= 24
                and abs(float(d.get("sy", 0)) * sy - float(win["rect"][1])) <= 24)
    except Exception:
        return False


def _web_one_page(win, page, name, fuzzy, timeout_ms=800):
    """连一个 CDP page、跑 _WEB_JS、算视口。返回 (data, jerr, viewport, vdiag, bind_ok)。"""
    c = None
    try:
        c = _cdp_mod().CDP(page["ws"], timeout=max(1.0, timeout_ms / 1000.0))
        js = _WEB_JS % (json.dumps(name, ensure_ascii=False), "true" if fuzzy else "false")
        d = c.eval(js) or {}
    except Exception as e:
        return None, "CDP 求值失败：%s" % e, None, {}, False
    finally:
        if c is not None:
            try:
                c.close()
            except Exception:
                pass
    vd = {}
    dpr = d.get("dpr") or 1
    vp = _web_viewport(win, d.get("iw") or 0, d.get("ih") or 0, dpr, vd)
    return d, None, vp, vd, _bind_ok(d, win, dpr, getattr(vp, "scale", None))


_AX_INTERACTIVE = ("button", "tab", "link", "menuitem", "checkbox", "radio", "switch",
                 "combobox", "textbox", "option", "treeitem", "gridcell")


def _web_ax_hit(c, backend_id, cx, cy):
    """AX 节点也要过一遍落点自检：`elementFromPoint(cx,cy)` 是不是它自己或它的子孙。

    为什么不能信 AX：可访问树只描述「页面上有这么一个 button」，不说它是否被别的层压住。
    2026-11-26 实测——侧栏「插件」的 button 在树里矩形完全正确，但中心点被
    div.panelTitle 盖住，CDP 点下去落在覆盖层上、什么都没发生。没有这一步，
    回执会给出 ok:true 的假绿。
    """
    try:
        obj = c.send("DOM.resolveNode", backendNodeId=backend_id)
        oid = (obj.get("object") or {}).get("objectId")
        if not oid:
            return False, None
        # 2026-11-27：名字命中的常是文字节点（StaticText → DOM 里是 Text），
        # elementFromPoint 永远返回元素、不会等于 Text，所以旧写法恒为 false。
        # 取它所在的元素（Text 没有 contains），两侧都算命中；只认「压在上面的是自己的框/子孙/祖先框」。
        # 2026-11-30（维修师手测）：导航按钮里的图标是 <svg>，它压在文字上时 elementFromPoint
        # 返回的是 svg，不是 button 本身，旧判据（自己/子孙/祖先）会判「被盖住」而拒点——
        # 但它们在同一个可点容器里，真点有效。加一条：压在上面的东西和目标是同一个可点容器的后代就算命中。
        js = ("function(x,y){var el=(this.nodeType===1)?this:(this.parentElement||this.parentNode);"
              "if(!el||el.nodeType!==1) return {hit:false,top:null,icon:false};"
              "var t=document.elementFromPoint(x,y);"
              "if(!t) return {hit:false,top:null,icon:false};"
              "var q='button,a,[role=button],[role=tab],label,input,select,textarea';"
              "var k=(el.closest&&el.closest(q))||el;"
              "var kt=(t.closest&&t.closest(q))||t;"
              "var tag=t.tagName.toLowerCase();"
              "var icon=(tag==='svg'||tag==='use'||tag==='path'||tag==='g')||!!(t.closest&&t.closest('svg'));"
              "return {hit:(t===el||el.contains(t)||t.contains(el)||k===kt),top:tag,icon:icon};}")
        rr = c.send("Runtime.callFunctionOn", objectId=oid, functionDeclaration=js,
                    arguments=[{"value": cx}, {"value": cy}], returnByValue=True)
        v = ((rr.get("result") or {}).get("value") or {})
        return bool(v.get("hit") or v.get("icon")), v.get("top")
    except Exception:
        return False, None


def _web_ax_one(wf, name, timeout=1.2):
    """CDP 可访问树兜底：DOM 查不到、或查到的被别的东西盖住时，用 Accessibility.getFullAXTree
    按名字找可交互节点（button/tab/link…），再用 DOM.getBoxModel 取视口矩形。

    为什么需要它：DSH 这类 Electron 界面里侧栏行是 <button>、文字在子 span 里，
    elementFromPoint 常打在装饰性 overlay 上（实测「插件」被 div.panelTitle 盖住），
    DOM 自检直接判 miss；而 AX 树里这个 button 真实存在、名字对、矩形对。
    AX 只当「名字层」，点仍走 CDP Input，不换算屏幕坐标。
    """
    page = wf.get("page") or {}
    if not page.get("ws"):
        return None
    c = None
    try:
        c = _cdp_mod().CDP(page["ws"], timeout=max(0.8, timeout))
        c.send("Accessibility.enable")
        c.send("DOM.enable")
        nodes = c.send("Accessibility.getFullAXTree").get("nodes") or []
        cand = []
        for n in nodes:
            if n.get("ignored"):
                continue
            nm = str((n.get("name") or {}).get("value") or "").strip()
            rl = str((n.get("role") or {}).get("value") or "")
            if nm != name:
                continue
            cand.append((_AX_INTERACTIVE.index(rl) if rl in _AX_INTERACTIVE else 99,
                         n.get("nodeId") or 0, rl, n.get("backendDOMNodeId")))
        by_id = {}
        for n in nodes:
            by_id[n.get("nodeId")] = n

        def _box(bid):
            m = c.send("DOM.getBoxModel", backendNodeId=bid)["model"]["border"]
            xs, ys = m[0::2], m[1::2]
            x, y = min(xs), min(ys)
            w, h = max(xs) - x, max(ys) - y
            if w < 4 or h < 4:
                return None
            return [float(x), float(y), float(w), float(h)]

        def _in_view(rect):
            # 2026-11-27（剪辑师实测：B站稿件列表「定时发布」「编辑」都在 y≈-1269）：
            # 名字对、矩形也有，但整行在视口外——elementFromPoint 拿不到点，
            # 回执就成了 hit_check=false（看起来像「被浮层压住」）。先滚进视口再量。
            try:
                _vw, _vh = c.eval("(function(){return [innerWidth, innerHeight];})()") or (0, 0)
            except Exception:
                return rect, False
            if _vw and _vh and (rect[1] + rect[3] <= 0 or rect[1] >= _vh
                                or rect[0] + rect[2] <= 0 or rect[0] >= _vw):
                return rect, True
            return rect, False

        def _ancestor_button(n, depth=5):
            cur = n
            for _ in range(depth):
                pid = cur.get("parentId")
                p = by_id.get(pid) if pid else None
                if not p:
                    return None
                rl2 = str((p.get("role") or {}).get("value") or "")
                if rl2 in _AX_INTERACTIVE and p.get("backendDOMNodeId"):
                    return p
                cur = p
            return None

        cand.sort(key=lambda t: (t[0], t[1]))
        for _rank, _nid, rl, bid in cand:
            if not bid:
                continue
            node = by_id.get(_nid) or {}
            try:
                rect = _box(bid)
            except Exception:
                rect = None
            if not rect:
                continue
            rect, _off = _in_view(rect)
            scrolled = False
            if _off:
                try:
                    c.send("DOM.scrollIntoViewIfNeeded", backendNodeId=bid)
                    rect = _box(bid) or rect
                    scrolled = True
                except Exception:
                    pass
            ok_hit, top_tag = _web_ax_hit(c, bid, rect[0] + rect[2] / 2.0, rect[1] + rect[3] / 2.0)
            if ok_hit and rl in _AX_INTERACTIVE:
                return {"tag": rl, "role": rl, "text": name, "how": "ax", "strong": True,
                        "hit_check": True, "top_tag": top_tag, "rect": rect, "scrolled": scrolled}
            # 名字命中的是文字节点（StaticText）或被装饰层压住 → 往上找可点的祖先（a/button/tab…）。
            # 只认落点自检通过的祖先；都不过就原样回（hit_check=false，调用方会拒点）。
            anc = _ancestor_button(node)
            while anc is not None:
                abid = anc.get("backendDOMNodeId")
                arl = str((anc.get("role") or {}).get("value") or "")
                try:
                    arect = _box(abid)
                except Exception:
                    arect = None
                if arect:
                    arect, _aoff = _in_view(arect)
                    if _aoff:
                        try:
                            c.send("DOM.scrollIntoViewIfNeeded", backendNodeId=abid)
                            arect = _box(abid) or arect
                            scrolled = True
                        except Exception:
                            pass
                    ahit, atop = _web_ax_hit(c, abid, arect[0] + arect[2] / 2.0, arect[1] + arect[3] / 2.0)
                    if ahit:
                        return {"tag": arl, "role": arl, "text": name, "how": "ax-parent", "strong": True,
                                "hit_check": True, "top_tag": atop, "rect": arect, "scrolled": scrolled,
                                "via_parent": True, "text_role": rl}
                anc = _ancestor_button(anc)
            return {"tag": rl, "role": rl, "text": name, "how": "ax", "strong": True,
                    "hit_check": ok_hit, "top_tag": top_tag, "rect": rect, "scrolled": scrolled}
    except Exception:
        return None
    finally:
        if c is not None:
            try:
                c.close()
            except Exception:
                pass
    return None


def _web_suggest(pool):
    """同名多个时给一个「最可能点得中的」候选 + 理由（默认仍不点，只是把话说明白）。
    打分依据都是能核对的：中心点自检过没过、标签是不是可点控件、面积是不是「按钮那种小块」。
    2026-11-30：历史回执里 20+ 条只有「同名 N 个，不猜」，调用方还得自己拿 candidates 猜。"""
    best_i, best_sc, best_why = 0, -10 ** 9, "第一个候选"
    for i, e in enumerate(pool):
        r = e.get("rect") or [0, 0, 0, 0]
        try:
            w, h = float(r[2] or 0), float(r[3] or 0)
        except Exception:
            w, h = 0.0, 0.0
        area = w * h
        sc, why = 0, []
        if e.get("hit_check"):
            sc += 3
            why.append("中心点没被浮层盖住")
        tag = str(e.get("tag") or "").lower()
        if tag in ("button", "a", "input", "select", "textarea", "option", "li"):
            sc += 2
            why.append("是 <%s> 这类可点控件" % tag)
        if 0 < area <= 120 * 60:
            sc += 2
            why.append("面积 %d×%d（按钮那种小块）" % (int(w), int(h)))
        elif area > 0:
            sc -= 1
            why.append("面积 %d×%d 偏大，可能是整块容器" % (int(w), int(h)))
        if e.get("strong"):
            sc += 1
        if sc > best_sc:
            best_i, best_sc, best_why = i, sc, "；".join(why) or "第一个候选"
    return best_i, best_why


def _web_pick(win, name, nth, fuzzy=False, pick=None):
    """网页层解析到唯一元素。成功返回字段包；失败返回 (None, 带 why/candidates 的 dict)。"""
    _auto_pick = None
    wf = web_find(win, name, fuzzy=fuzzy)
    if not wf.get("ok"):
        return None, {"why": wf.get("why"), "wf": wf}
    pool = wf.get("pool") or []
    if not pool:
        _ax = _web_ax_one(wf, name)          # DOM 没精确命中 → 可访问树兜底（2026-11-26）
        if _ax:
            pool = [_ax]
            wf["pool"] = pool
            wf["mode"] = "ax"
        else:
            return None, {"why": "DOM 里有 %d 个含「%s」的元素，但没有一个是精确名字（要模糊就加 --fuzzy）；可访问树里也没有同名可交互节点"
                          % (len(wf.get("elements") or []), name), "wf": wf}
    if nth is not None:
        if nth >= len(pool):
            return None, {"why": "DOM 里%s同名 %d 个，--nth %d 越界"
                          % ("精确" if wf.get("mode") == "exact" else "包含", len(pool), nth),
                          "candidates": pool[:8], "wf": wf, "oob": True}
        el = pool[nth]
    elif len(pool) > 1:
        _si, _swhy = _web_suggest(pool)
        _mtxt = "精确" if wf.get("mode") == "exact" else "包含"
        if str(pick or "").lower() == "auto":
            el = pool[_si]
            _auto_pick = {"index": _si, "why": _swhy, "rule": "pick_auto",
                          "others": [_web_cand_brief(x) for x in pool[:8] if x is not el]}
        else:
            return None, {"why": "DOM 里%s同名 %d 个，不猜" % (_mtxt, len(pool)),
                          "candidates": pool[:8], "wf": wf, "ambiguous": True,
                          "pick": {"index": _si, "why": _swhy, "auto": False,
                                   "next": "确认是它：加 --nth %d，或 --pick auto 让它自己挑" % _si}}
    else:
        el = pool[0]
    vp = wf.get("viewport")
    if not vp:
        _vd = wf.get("viewport_diag") or {}
        return None, {"why": "找不到渲染视口：%s" % (_vd.get("reason") or "Chrome_RenderWidgetHostHWND 宽高与 innerWidth/Height×dpr 对不上"),
                      "wf": wf, "viewport_diag": _vd}
    dpr = wf.get("dpr") or 1
    _sc = getattr(vp, "scale", None) or (dpr, dpr)
    # 窗口↔target 的绑定复核：CDP 的 screenX/screenY 是「这个 page 所在窗口」左上角的 CSS 坐标，
    # 乘比例必须等于窗口 rect 左上角。只按标题匹配时，同一个页面在两个窗口各开一份会匹配错，
    # 换算出来的坐标就整体偏一个窗口的位移（点别处）——所以这里再核一次，不符就判 miss。
    d = wf.get("data") or {}
    try:
        if d.get("sx") is not None and d.get("sy") is not None:
            exp_x = float(win["rect"][0]) / float(_sc[0])
            exp_y = float(win["rect"][1]) / float(_sc[1])
            # 容差 24 CSS px：Chromium 报的 screenX 是窗口「内容原点」，窗口 rect 是含边框/阴影的外框，
            # 实测差 7px（DSH/Electron 上就是这样）；真属于另一个窗口时差的是整个窗宽，24 足够区分。
            if abs(float(d["sx"]) - exp_x) > 24 or abs(float(d["sy"]) - exp_y) > 24:
                return None, {"why": "同标题 page 属于另一个窗口（screenX/screenY=%.0f/%.0f，期望 %.0f/%.0f），不点"
                                      % (d["sx"], d["sy"], exp_x, exp_y), "wf": wf, "window_mismatch": True}
    except Exception:
        pass
    if not el.get("hit_check"):
        _ax = _web_ax_one(wf, name)          # DOM 自检被覆盖 → 可访问树兜底（2026-11-26）
        if _ax:
            el = _ax
            wf["mode"] = "ax"
    rect = _web_screen_rect(el["rect"], vp, dpr)
    center = [rect[0] + rect[2] // 2, rect[1] + rect[3] // 2]
    if not _box_inside_window(rect, win["rect"]):
        return None, {"why": "DOM 命中框 %s 换算到屏幕上落在窗口 %s 之外——视口/缩放置信不过，拒绝"
                      % (rect, win["rect"]), "wf": wf, "rect": rect}
    if not el.get("hit_check"):
        _mw = ("可访问树里找到了同名节点（role=%s），但它的中心点也被覆盖——是浮层/遮罩压住了，不是没找到"
               % el.get("role")) if wf.get("mode") == "ax" else "DOM 命中了"
        return None, {"why": "%s，但中心点被 <%s> 盖住（elementFromPoint 自检不过），真点会点错"
                      % (_mw, el.get("top_tag")), "wf": wf, "rect": rect, "occluded": True,
                      "occluded_by": el.get("top_tag")}
    _out = {"element": el, "rect": rect, "center": center, "wf": wf, "vp": vp, "dpr": dpr}
    if _auto_pick:
        _out["auto_picked"] = _auto_pick
    return _out, None


def _web_cand_brief(e):
    return {"tag": e.get("tag"), "text": _short(e.get("text"), 40), "how": e.get("how"),
            "rect_css": [round(v, 1) for v in (e.get("rect") or [])],
            "hit_check": e.get("hit_check")}


def _elem_at(c, x, y):
    """点完之后「这个点上现在是谁」——注入式的落地证据：elementFromPoint 读 tag/id/class/文字。
    返回 dict 或 {"why": ...}。"""
    js = ("(function(){var e=document.elementFromPoint(%f,%f);if(!e)return null;"
          "var t=(e.innerText||e.value||e.getAttribute('aria-label')||'').trim().slice(0,60);"
          "var r=e.getBoundingClientRect();"
          "return {tag:e.tagName,id:e.id||'',cls:(e.className||'').toString().slice(0,60),text:t,"
          "rect:[r.left,r.top,r.width,r.height]};})()"
          % (x, y))
    try:
        r = c.eval(js)
        return r if isinstance(r, dict) else {"why": "elementFromPoint 返回空"}
    except Exception as e:
        return {"why": "elementFromPoint 失败：%s" % e}


def web_click(win, name, nth=0, dry=True, fuzzy=False):
    """CDP 直点（Input.dispatchMouseEvent）。--dry 只回执不点；STOP 存在不点。"""
    t0 = time.perf_counter()
    pick, err = _web_pick(win, name, nth, fuzzy)
    if not pick:
        return {"ok": False, "source": "web", "tier": "L1w", "engine": "cdp", "by": "web",
                "window": win["title"], "hwnd": win["hwnd"],
                "ms": int((time.perf_counter() - t0) * 1000),
                "why": err.get("why"), "candidates": err.get("candidates"),
                "rect": err.get("rect")}
    el, wf = pick["element"], pick["wf"]
    page = wf["page"]
    css = [el["rect"][0] + el["rect"][2] / 2.0, el["rect"][1] + el["rect"][3] / 2.0]
    base = {"ok": True, "source": "web", "tier": "L1w", "engine": "cdp", "by": "web",
            "window": win["title"], "hwnd": win["hwnd"],
            "rect": pick["rect"], "center": pick["center"], "visible": True, "enabled": True,
            "event": "MouseEvent", "kind": "mouse",
            "web": {"port": page["port"], "target_id": page["id"], "title": page["title"],
                    "url": wf.get("url"), "method": "cdp-dom",
                    "element": {"tag": el["tag"], "text": _short(el.get("text"), 60),
                                "how": el.get("how"), "hit_check": el.get("hit_check"),
                                "rect_css": [round(v, 1) for v in el["rect"]]},
                    "viewport": pick["vp"], "dpr": pick["dpr"]}}
    if dry:
        return dict(base, dry=True, would_click=True, click_via="cdp",
                    at=pick["center"], css_point=[round(css[0], 1), round(css[1], 1)],
                    ms=int((time.perf_counter() - t0) * 1000))
    if os.path.exists(STOPF):
        return {"ok": False, "source": "web", "tier": "L1w", "why": "STOP 文件存在，未点击",
                "ms": int((time.perf_counter() - t0) * 1000)}
    try:
        c = _cdp_mod().CDP(page["ws"], timeout=5)
    except Exception as e:
        return dict(base, ok=False, why="CDP 连不上：%s" % e,
                    ms=int((time.perf_counter() - t0) * 1000))
    hit_after = None
    try:
        c.send("Input.dispatchMouseEvent", type="mouseMoved", x=css[0], y=css[1])
        c.send("Input.dispatchMouseEvent", type="mousePressed", x=css[0], y=css[1],
               button="left", clickCount=1)
        c.send("Input.dispatchMouseEvent", type="mouseReleased", x=css[0], y=css[1],
               button="left", clickCount=1)
        # 2026-11-28.21：点完再问一次「这个点上现在是谁」——注入式落地证据（她提的第 5 条）。
        hit_after = _elem_at(c, css[0], css[1])
    except Exception as e:
        return dict(base, ok=False, why="CDP 点击失败：%s" % e,
                    ms=int((time.perf_counter() - t0) * 1000))
    finally:
        try:
            c.close()
        except Exception:
            pass
    _ha = hit_after or {}
    _same = None
    if isinstance(_ha, dict) and _ha.get("tag") and isinstance(_ha.get("rect"), list):
        _der = max(abs(float(_ha["rect"][i]) - float(el["rect"][i])) for i in range(4))
        _same = (str(_ha.get("tag") or "").upper() == str(el.get("tag") or "").upper()) and _der <= 2.0
        _ha["rect_delta"] = round(_der, 2)
    return dict(base, dry=False, clicked=True, click_via="cdp",
                at=pick["center"], css_point=[round(css[0], 1), round(css[1], 1)],
                hit_after=_ha, hit_same=_same,
                ms=int((time.perf_counter() - t0) * 1000))


# ==== L0 目标缓存（2026-11-25）====
# 目的：同一窗口里第二次按名字查/点，不再重跑 UIA 搜索，只做一次「落点上还是那个控件吗」的
# 身份校验（ControlFromPoint），命中就 <50ms 返回。
# 为什么不缓存元素对象：UIA 元素跨查询/跨进程会 ElementNotAvailable；缓存句柄不可靠。
# 缓存的是「屏幕矩形 + name/class/type 指纹」，每次命中前用坐标回点验身份，错位就立刻重查。
# 失效策略：① 校验不过（窗口移动/控件换位/名字变了）→ 删条目重查；② TTL 30 分钟；
#           ③ 同 key 重写（窗口标题或 hwnd 变即换 key，不会串窗口）。
# 开关：SPINE_L0_CACHE=0 关掉；默认开。
L0_FILE = os.path.join(HERE, "目标缓存.json")
L0_TTL_S = 1800
_L0_KEEP = "_spine_target_l0_v1"


def _l0_store():
    """缓存容器挂在 sys.modules 上：目标.py 每次被 spec 重新加载也不会把缓存清空
    （服务进程常驻时这就是 L0 能跨任务命中的关键）。"""
    m = sys.modules.get(_L0_KEEP)
    if m is None:
        m = type(sys)(_L0_KEEP)
        m.entries = {}
        m.loaded = False
        m.dirty = False
        m.stat = {"hit": 0, "stale": 0, "miss": 0, "put": 0}
        sys.modules[_L0_KEEP] = m
    return m


def _l0_enabled():
    return os.environ.get("SPINE_L0_CACHE", "1") != "0"


def _l0_key(win, name, cls, type_, nth, fuzzy):
    return "%s|%s|%s|%s|%s|%s|%s" % (win.get("hwnd"), win.get("title") or "", name or "", cls or "",
                                     type_ or "", -1 if nth is None else nth, int(bool(fuzzy)))


def _l0_load():
    st = _l0_store()
    if st.loaded:
        return
    st.loaded = True
    try:
        with open(L0_FILE, encoding="utf-8") as f:
            d = json.load(f)
        for k, v in ((d or {}).get("entries") or {}).items():
            if isinstance(v, dict) and v.get("ts") and v.get("rect"):
                st.entries.setdefault(k, v)
    except Exception:
        pass


def _l0_save():
    st = _l0_store()
    if not st.dirty:
        return
    tmp = L0_FILE + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"v": 1, "saved_at": _now(), "stat": st.stat, "entries": st.entries},
                      f, ensure_ascii=False)
        os.replace(tmp, L0_FILE)
        st.dirty = False
    except Exception:
        try:
            os.unlink(tmp)
        except Exception:
            pass


def _py_point(x, y):
    """python 客户端的落点身份（ControlFromPoint）。它在 Medium IL 桌面会话里 1–3ms，
    但 Low IL 沙箱会抛 E_ACCESSDENIED——所以只当第一选择，失败就往下走。"""
    try:
        auto = getattr(_sem(), "auto", None)
        if auto is None:
            return None, "语义.py 没有 auto"
        c = auto.ControlFromPoint(int(x), int(y))
        if not c:
            return None, "ControlFromPoint 返回空"
        ct = ""
        try:
            ct = str(c.ControlType.ProgrammaticName or "").replace("ControlType.", "")
        except Exception:
            pass
        rc = None
        try:
            br = c.BoundingRectangle
            if br is not None and not br.isempty():
                rc = [int(br.left), int(br.top), int(br.width()), int(br.height())]
        except Exception:
            rc = None
        return {"uia_name": c.Name or "", "type": ct, "class": c.ClassName or "",
                "rect": rc, "pid": c.ProcessId}, None
    except Exception as e:
        return None, "%s: %s" % (type(e).__name__, str(e)[:80])


def _l0_validate(entry, center):
    """用落点回点验身份：还是同一个控件才算缓存有效。
    顺序：① python ControlFromPoint（Medium IL ~1–3ms）② helper point（.NET ElementFromPoint）
          ③ 两者都被拒时，退到 helper 精确 FindFirst 复核名字+矩形（~15ms，仍是有效校验，
             只是回执会注明 validator=refind，不冒充 ControlFromPoint）。"""
    x, y = int(center[0]), int(center[1])

    def compare(n, how):
        r = n.get("rect") or n.get("r") or [0, 0, 0, 0]
        if r[2] <= 0 or r[3] <= 0:
            return False, "落点元素没有有效矩形 %s" % (r,), how
        if not (r[0] <= x <= r[0] + r[2] and r[1] <= y <= r[1] + r[3]):
            return False, "落点不在元素矩形 %s 内（落点元素 %r/%r/%r pid=%s）" \
                % (r, _short(n.get("uia_name"), 24), n.get("class"), n.get("type"), n.get("pid")), how
        nm, cl, ty = n.get("uia_name"), n.get("class"), n.get("type")
        ep, np_ = int(entry.get("pid") or 0), int(n.get("pid") or 0)
        if ep and np_ and ep != np_:
            # 落点是别的进程的窗口：目标已被遮挡或挪走。这一条比名字比对更硬——
            # 名字可以重名，进程不会（本机 2026-11-25 就是靠它发现「确定」按钮被一个
            # explorer.exe 崩溃对话框盖住，落点其实属于 explorer.exe）。
            return False, "落点属于另一个进程（pid %d，目标是 pid %d）——目标被遮挡或挪走" % (np_, ep), how
        def _nn(v):
            # UIA 名字常带装饰：落点回读可能是「/确定」而缓存是「确定」（2026-11-25 实测本机
            # 崩溃对话框的按钮就是这种）。去掉首尾标点/空白后比较。
            return (v or "").strip().strip("/\\|·•-—_ ").strip()

        def _agree(a, b):
            # 点出来的元素常常读不到 class/type（ControlFromPoint 返回的元素属性是空的）；
            # 一边为空就当「不知道」，不拿它判否——名字+pid+矩形包含已经够硬。
            return (not a) or (not b) or a == b

        # 2026-11-28（全面测试）：Edit/Document 的 UIA Name 就是内容本身——记事本里打几个字，
        # name 就从「文本编辑器」变成「脊髓测试 ABC 123」，拿它做身份比对必然失效、每次都判
        # l0_stale，然后靠 class=Edit 兜底重查（多花一次搜索）。对这两类只比 pid + 矩形 + class/type。
        _CONTENT_TYPES = ("EditControl", "DocumentControl")
        _content_ident = ty in _CONTENT_TYPES and (entry.get("type") or "") in _CONTENT_TYPES
        name_ok = _content_ident or (not entry.get("name")) or (_nn(nm) == _nn(entry["name"]))
        same = (name_ok and (_content_ident or _nn(nm) != "")
                and _agree(entry.get("cls"), cl) and _agree(entry.get("type"), ty))
        if same:
            if _content_ident:
                return (True, "落点身份一致（%s，名字是控件内容、不作比对，按 pid+矩形+类型认）"
                        % (ty or entry.get("type")), how)
            return True, "落点身份一致（%s/%s）" % (ty or entry.get("type"), _short(nm, 30)), how
        # 点在树/列表/面板上时，ControlFromPoint 命中的是容器里的**子元素**（行、单元格、子窗格），
        # 不是容器本身。只要子元素矩形完整落在缓存矩形内，就说明那个容器还在原位——
        # 这时 validator 注明 +child，不冒充精确身份命中。
        # 2026-11-25（复核指出的中危）：原判据只看「包含」，于是同位置同大小但换成另一个控件
        # 也会被判命中。收紧一条：缓存矩形面积必须至少是落点元素的 4 倍，才算「容器仍在原位」；
        # 同尺寸/近尺寸的元素不再走 +child（会重查，慢一点但不会点错）。
        # 2026-11-28（全面测试）：UIA 对 Edit/Document 的回读不稳定——同一个编辑区
        # 有时给 name=「文本编辑器」、type 空，有时给 name=内容（「脊髓测试 ABC 123」）、type=Pane。
        # 名字变了但 pid 相同、矩形逐边差 ≤2px 时，就是同一个控件。标 +same-rect 说明为何放宽。
        cr = entry.get("rect") or [0, 0, 0, 0]
        if (ep and np_ and ep == np_ and cr[2] > 0 and cr[3] > 0 and r[2] > 0 and r[3] > 0
                and abs(cr[0] - r[0]) <= 2 and abs(cr[1] - r[1]) <= 2
                and abs(cr[2] - r[2]) <= 2 and abs(cr[3] - r[3]) <= 2):
            return (True, "落点矩形与缓存完全一致（%s），名字变了但仍是同一个控件"
                    % _short(nm, 24), how + "+same-rect")
        if (cr[2] > 0 and cr[3] > 0
                and r[0] >= cr[0] and r[1] >= cr[1]
                and r[0] + r[2] <= cr[0] + cr[2] and r[1] + r[3] <= cr[1] + cr[3]
                and cr[2] * cr[3] >= 4 * (r[2] * r[3])):
            return (True, "落点命中容器内的子元素（%s/%s），容器仍在原位"
                    % (ty, _short(nm, 24)), how + "+child")
        return False, "落点元素名字/类型变了（%r/%r ≠ 缓存 %r/%r）" \
            % (_short(nm, 20), ty, _short(entry.get("name"), 20), entry.get("type")), how

    n, err = _py_point(x, y)
    if n:
        return compare(n, "ControlFromPoint(py)")
    j, jerr = _HELP.call("point --x %d --y %d" % (x, y), timeout=0.35)
    if j:
        nn = (j.get("nodes") or [None])[0]
        if nn:
            n2 = {"uia_name": nn.get("n"), "class": nn.get("c"), "type": nn.get("t"), "rect": nn.get("r")}
            return compare(n2, "ControlFromPoint(net)")
        err = "落点 (x=%d,y=%d) 上没有 UIA 元素" % (x, y)
    elif jerr:
        err = jerr
    # ③ 两种落点查询都被拒（本机 Medium IL 下 .NET ElementFromPoint 报拒绝访问）：
    # 退到「精确名字再 FindFirst 一次」，名字+矩形都对得上也算还在原地；
    # validator 如实写 refind，不冒充 ControlFromPoint。
    if entry.get("name") and entry.get("hwnd"):
        j2, jerr2 = _HELP.call("find --hwnd %s --name %s" % (entry["hwnd"], entry["name"]), timeout=1.5)
        if j2:
            nodes = j2.get("nodes") or []
            if len(nodes) == 1:
                nn = nodes[0]
                n3 = {"uia_name": nn.get("n"), "class": nn.get("c"), "type": nn.get("t"), "rect": nn.get("r")}
                ok3, why3, _ = compare(n3, "refind")
                if ok3:
                    return True, "精确 FindFirst 复核一致（%s）" % _short(nn.get("n"), 30), "refind"
                return False, why3, "refind"
            if len(nodes) > 1:
                return False, "同名 %d 个，无法用 refind 定位到原控件" % len(nodes), "refind"
        elif jerr2:
            err = err or jerr2
    return False, "落点校验不可用：%s" % (err or "两种落点查询都被拒"), "none"


def _l0_put(win, name, cls_opt, type_opt, nth, fuzzy, rect, center, source, ident=None):
    if not _l0_enabled():
        return None
    try:
        l, t, w, h = [int(v) for v in rect]
    except Exception:
        return None
    if w <= 0 or h <= 0:
        return None                      # 不可见控件不进缓存：点不着，缓存它没意义
    _l0_load()
    st = _l0_store()
    k = _l0_key(win, name, cls_opt, type_opt, nth, fuzzy)
    ident = ident or {}
    st.entries[k] = {"ts": time.time(), "rect": [l, t, w, h],
                     "center": [int(center[0]), int(center[1])],
                     "name": ident.get("name") or "", "cls": ident.get("cls") or "",
                     "type": ident.get("type") or "",
                     "hwnd": int(win.get("hwnd") or 0),
                     "pid": int(ident.get("pid") or win.get("pid") or 0),
                     "source": source or "uia", "win": win.get("title") or "",
                     "hits": int((st.entries.get(k) or {}).get("hits") or 0)}
    st.stat["put"] += 1
    st.dirty = True
    _l0_save()
    return k


def l0_lookup(win, name, cls_opt, type_opt, nth_idx, fuzzy, why, degraded):
    """L0 命中返回 dict（entry/vms/why），未命中或失效返回 None（失效时会写 why/degraded）。"""
    if not _l0_enabled() or fuzzy or (not name and not cls_opt):
        return None
    _l0_load()
    st = _l0_store()
    k = _l0_key(win, name, cls_opt, type_opt, nth_idx, False)
    e = st.entries.get(k)
    if not e:
        st.stat["miss"] += 1
        return None
    if (time.time() - float(e.get("ts") or 0)) > L0_TTL_S:
        st.entries.pop(k, None)
        st.stat["miss"] += 1
        why.append("L0: 缓存过期（>%ds），重查" % L0_TTL_S)
        return None
    t0 = time.perf_counter()
    ok, vwhy, validator = _l0_validate(e, e["center"])
    vms = int((time.perf_counter() - t0) * 1000)
    if not ok:
        st.entries.pop(k, None)
        st.stat["stale"] += 1
        st.dirty = True
        _l0_save()
        degraded.append("l0_stale")
        why.append("L0: 缓存失效，重查——%s（校验 %dms）" % (vwhy, vms))
        return None
    st.stat["hit"] += 1
    e["hits"] = int(e.get("hits") or 0) + 1
    e["ts"] = time.time()
    st.dirty = True
    _l0_save()
    return {"entry": e, "vms": vms, "why": vwhy, "validator": validator}


def _l0_receipt(hit0, base, tiers, nth_idx, t0, note=""):
    """L0 命中回执。抽出来是因为文本层（--by text）现在也在开头查一次缓存。"""
    e0, vms = hit0["entry"], hit0["vms"]
    age_ms = int((time.time() - float(e0.get("ts") or 0)) * 1000)
    return _json(dict(base, ok=True, source=e0.get("source") or "uia", tier="L0", engine="cache",
                      rect=e0["rect"], center=e0["center"], visible=True, enabled=True,
                      **{"class": e0.get("cls")},
                      uia_name=_short(e0.get("name")), type=e0.get("type"),
                      ms=int((time.perf_counter() - t0) * 1000), tiers=tiers, nth=nth_idx,
                      candidates=1, cache={"state": "hit", "age_ms": age_ms,
                                           "validate_ms": vms, "validated": hit0.get("validator"),
                                           "hits": e0.get("hits")},
                      uia_identity={"uia_name": _short(e0.get("name")), "type": e0.get("type"),
                                    "class": e0.get("cls"), "engine": "l0-cache"},
                      backfill={"action": "skip", "why": "缓存里认出同一个控件（刚验过身份），不再重复回填"},
                      why="缓存里认出同一个控件，%s（缓存 %dms，省掉一次%s）"
                          % (hit0["why"], age_ms, note or " UIA 搜索"),
                      next=None), 0)


# ==== 回填元素库（v2：targets[] + windows，见 元素库.py）====
def _tag_for(win):
    return (win.get("title") or win.get("cls") or "")[:60]


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%S+08:00")


def _elib():
    """元素库.py 当模块用：v2 的读写都走它，避免两套 schema。"""
    import importlib.util as _ilu
    spec = _ilu.spec_from_file_location("spine_elem", os.path.join(HERE, "元素库.py"))
    m = _ilu.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _lib_load():
    try:
        return _elib().load(LEARNED)
    except Exception:
        try:
            with open(LEARNED, encoding="utf-8") as f:
                d = json.load(f)
            d.setdefault("items", [])
            return d
        except Exception:
            return {"items": []}


def _lib_save(d, why):
    if not os.path.exists(BACKFILL_BAK):
        try:
            with open(LEARNED, "rb") as f:
                data = f.read()
            with open(BACKFILL_BAK, "wb") as f:
                f.write(data)
        except Exception:
            pass
    try:
        _elib().save(d, LEARNED)
    except Exception:
        tmp = LEARNED + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
        os.replace(tmp, LEARNED)
    return {"action": why, "items": len(d.get("items") or []), "version": d.get("version"),
            "windows": len(d.get("windows") or {}), "backup": os.path.basename(BACKFILL_BAK)}


def _win_tag(win):
    """窗口归属 tag：优先沿用元素库里已见过的 tag（windows 索引反查），否则用窗口标题"""
    d = _lib_load()
    title = (win.get("title") or "").strip()
    for tag, w in (d.get("windows") or {}).items():
        if title and title in (w.get("titles") or []):
            return tag
    for tag, w in (d.get("windows") or {}).items():
        for a in w.get("aliases") or []:
            if a and a.lower() in title.lower():
                return tag
    return _tag_for(win)


def lib_hint(name):
    """双向用起来的那一半：元素库里有这个名字 → 借它的 class/type/template 给 L1/L3 当线索。"""
    if not (name or "").strip():
        return None
    try:
        d = _lib_load()
        hits = [it for it, _m in _elib().find_item(d, name=name)]
    except Exception:
        return None
    if not hits:
        return None
    it = hits[0]
    out = {"item": it, "count": len(hits), "tag": it.get("tag"),
           "template": it.get("template"), "class": it.get("class"),
           "ui_text": it.get("ui_text") or it.get("name"), "kind_source": it.get("kind_source")}
    return out


def backfill_uia(name, win, rect, center, dry, type_=None, cls=None):
    """命中且确有名字 → 补 ui_text/kind_source/named_at + targets/uia；不覆盖人工 name。
    type/class 也一并记下（只补空）：下次同名搜不到时，元素库能给出 class 让 L1 直接按 class 命中。"""
    if not (name or "").strip():
        return {"action": "skip", "why": "没有可信名字，不写（避免把猜的当知识）"}
    el = _elib()
    d = _lib_load()
    items = d.setdefault("items", [])
    hits = [it for it, _m in el.find_item(d, name=name)]
    if not hits:
        tag = _win_tag(win)
        it = {"template": None, "tag": tag, "status": "active", "name": name,
              "ui_text": name, "kind_source": "uia", "from": "目标.py", "learned_at": _now(),
              "named_at": _now(), "box": rect, "center": center, "used_count": 0,
              "attempts": 0, "success": 0,
              "window": (win.get("title") or "")[:80], "type": type_, "class": cls,
              "targets": [{"by": "uia", "name": name, "window": tag, "type": type_,
                           "class": cls, "source": "目标.py", "at": _now()}]}
        items.append(it)
        el.note_window(d, win.get("title"), tag)
        if dry:
            return {"action": "would_add", "tag": tag, "name": name}
        return _lib_save(d, "add")
    hit = hits[0]
    changed = []
    if not (hit.get("ui_text") or "").strip():
        hit["ui_text"] = name
        changed.append("ui_text")
    if (hit.get("kind_source") or "") in ("", "vision"):
        hit["kind_source"] = "uia"
        changed.append("kind_source")
    if not hit.get("named_at"):
        hit["named_at"] = _now()
        changed.append("named_at")
    hit["last_verified"] = _now()
    changed.append("last_verified")
    if type_ and not hit.get("type"):
        hit["type"] = type_
        changed.append("type")
    if cls and not hit.get("class"):
        hit["class"] = cls
        changed.append("class")
    tag = hit.get("tag") or _win_tag(win)
    n_t = el.add_target(hit, {"by": "uia", "name": name, "window": tag, "type": type_,
                              "class": cls, "source": "目标.py"})
    if n_t != "same":
        changed.append("targets")
    hit["window"] = (win.get("title") or "")[:80]
    el.note_window(d, win.get("title"), tag)
    if dry:
        return {"action": "would_update", "fields": changed, "name": hit.get("name"),
                "target": n_t}
    return _lib_save(d, "update")


def backfill_vision(name, win, tpl, rect, center, score, ident, dry):
    el = _elib()
    d = _lib_load()
    hits = [it for it, _m in el.find_item(d, template=tpl)]
    if not hits:
        return {"action": "skip", "why": "元素库里没有这条模板，不凭空建"}
    hit = hits[0]
    el.touch(hit, success=True, score=score)
    fields = ["hit", "last_hit", "last_score"]
    tag = hit.get("tag") or _win_tag(win)
    n_t = el.add_target(hit, {"by": "vision", "template": tpl, "box": rect, "center": center,
                              "score": score, "window": tag, "source": "目标.py"})
    if n_t != "same":
        fields.append("targets")
    if ident and (ident.get("uia_name") or "").strip() and not (hit.get("ui_text") or "").strip():
        hit["ui_text"] = ident["uia_name"]
        hit["kind_source"] = "uia+vision"
        fields += ["ui_text", "kind_source"]
        if el.add_target(hit, {"by": "uia", "name": ident["uia_name"], "window": tag,
                               "class": ident.get("class"), "source": "目标.py"}) != "same":
            fields.append("uia_target")
    el.note_window(d, win.get("title"), tag)
    if dry:
        return {"action": "would_update", "fields": fields, "name": hit.get("name")}
    return _lib_save(d, "update")


# ==== L1t：文本层（TextPattern 读整窗 + FindText 定位，--by text）====
# 2026-11-25 实测（Medium IL，经 Blender 链起 python 跑）：
# 1) TextPattern 不在窗口根上（记事本/DSH/资源管理器/设置的根节点 GetPattern 全 None），在树里的
#    Document/Edit 上——DSH(Electron) 的 DocumentControl 读整窗 4360–21606 字，GetText 3–16ms、
#    FindText 3–16ms；资源管理器只有地址栏 Edit 支持（文件列表没有文本层）。
# 2) 【关键坑】Chromium 的 FindText 会返回**文本对不上**的 range：find("插件") 拿到的
#    range.GetText() = "个子"，矩形 (129,573) 落在聊天正文；同一窗口 RangeFromPoint 又是准的。
#    所以字形框不能当身份，必须自检 range 文本里含不含查询词（_text_probe 的 glyph_trusted）。
# 3) 迭代后续命中要用 MoveEndpointByRange / ExpandToEnclosingUnit，Chromium 每次实测 500/501ms，
#    比视觉链（800–900ms）省不了多少，所以**不做迭代、不做任何 range 变异**，只取第一个命中+自检。
# 4) 计算器 TextBlock 支持 TextPattern 但 FindText 抛 COMError(-2146233067)；设置这类挂起/被 cloaked
#    的 UWP 窗连树都不建，按 unsupported/miss 处理。
TEXT_CAP_NODES = 400
TEXT_TIMEOUT_MS = 300      # 软预算：COM 步骤之间检查，超了就按 text_miss 降级（单次 COM 调用没法抢占）
TEXT_CAP_MS = 2000         # 硬天花板：文本层总耗时到这儿一定放弃
TEXT_NEAR_PX = 40          # 字形框中点离 anchor 中点多少像素内算「指的就是它」

# 2026-11-25 文本层快速否决（cls 白名单）：
# 没有 TextPattern 的窗口不值得进 UIA 遍历。本机实测 Tk 窗口（TkTopLevel）一次 _text_probe
# 卡 60092ms——单次 COM 调用会挂 60s，而软预算只在节点之间检查，拦不住；设置/NVIDIA 覆盖层
# 只有 1 个节点（86ms/0ms）。所以默认只对「已知可能有文本层」的窗口类探测，其余直接
# text_miss（不建 UIA 连接、不遍历）。开关：SPINE_TEXT_CLASSES=ALL 恢复全类探测；
# SPINE_TEXT_CLASSES=类名1,类名2 覆盖白名单（允许前缀匹配，如 HwndWrapper）。
TEXT_CLASSES = ("Chrome_WidgetWin_1", "CabinetWClass", "Notepad", "OpusApp")
TEXT_CLASS_PREFIXES = ("HwndWrapper", "WindowsForms10")


def _text_class_ok(cls):
    """窗口类是否值得做文本层探测（白名单 + 前缀 + env 覆盖）。"""
    cls = cls or ""
    env = (os.environ.get("SPINE_TEXT_CLASSES") or "").strip()
    if env:
        if env.upper() in ("ALL", "*"):
            return True
        allow = [x.strip() for x in env.split(",") if x.strip()]
        return cls in allow or any(cls.startswith(p) for p in allow)
    return cls in TEXT_CLASSES or any(cls.startswith(p) for p in TEXT_CLASS_PREFIXES)


def _merge_line_rects(rects):
    """Chromium 会把一段文字拆成多个小矩形（「插件」= 22×25 + 13×25 两块）。
    按 top 同一行聚类（±12px），取总面积最大的一簇做并集；并集仍大到离谱就不合并。"""
    if not rects:
        return None
    boxes = [list(r) for r in rects if r[2] > 0 and r[3] > 0]
    if not boxes:
        return None
    clusters = []
    for b in boxes:
        cy = b[1] + b[3] // 2
        for cl in clusters:
            if abs(cy - cl["cy"]) <= 12:
                cl["boxes"].append(b)
                cl["cy"] = (cl["cy"] + cy) // 2
                break
        else:
            clusters.append({"cy": cy, "boxes": [b]})
    best = max(clusters, key=lambda c: sum(b[2] * b[3] for b in c["boxes"]))
    bs = best["boxes"]
    l = min(b[0] for b in bs)
    t = min(b[1] for b in bs)
    r = max(b[0] + b[2] for b in bs)
    btm = max(b[1] + b[3] for b in bs)
    if r - l > 1200 or btm - t > 200:  # 并集跨了整块界面，说明聚类错了，退回最大单块
        bs = [max(bs, key=lambda b: b[2] * b[3])]
        l, t = bs[0][0], bs[0][1]
        r, btm = l + bs[0][2], t + bs[0][3]
    return [l, t, r - l, btm - t]


def _text_probe(win, needle, timeout_ms=TEXT_TIMEOUT_MS, cap=TEXT_CAP_NODES, ignore_case=True):
    """文本层探针（**主线程内联**跑，不起线程）。

    为什么不起线程：uiautomation/comtypes 的 UIA 对象在主线程建，扔进 worker 线程用会卡住
    （实测 3000ms 都不回，而内联同一窗口 50ms 出结果）——COM 套间不是跨线程随便用的。
    代价是超时只能在 COM 步骤之间检查（软预算），所以这里不做任何 500ms 级的 range 变异操作。

    返回：{ok, kind, err, chars, text_matches, range_text, glyph_trusted, rect, glyph,
           open_ms, walk_ms, text_ms, find_ms, ms, text_node}
    """
    out = {"ok": False, "kind": None, "err": None, "budget_mode": "stepwise"}
    t0 = time.perf_counter()

    def spent():
        return int((time.perf_counter() - t0) * 1000)

    def stop_if_over(limit):
        lim = min(int(limit or TEXT_TIMEOUT_MS), TEXT_CAP_MS)
        if spent() > lim:
            out.update(ok=False, kind="timeout",
                       err="文本层 %dms 软预算用尽（已走 %dms），按 text_miss 降级" % (lim, spent()))
            out["ms"] = spent()
            return True
        return False

    # 2026-11-25 文本层快速否决（cls 白名单）：不在白名单的窗口直接判 unsupported，
    # 连 ControlFromHandle 都不建——Tk 窗口实测一次探测卡 60s（单次 COM 调用挂死），
    # 白名单外的类没有任何已知收益，不值得付这个代价。
    if not _text_class_ok(win.get("cls")):
        out.update(kind="vetoed",
                   err="窗口类「%s」不在文本层白名单（%s），不做 UIA 遍历，直接按 text_miss 降级"
                       % (win.get("cls") or "", " / ".join(TEXT_CLASSES)))
        out["ms"] = spent()
        return out

    try:
        sem = _sem()
        auto = getattr(sem, "auto", None)
        if auto is None:
            out.update(kind="unsupported", err="语义.py 里没加载到 uiautomation")
            out["ms"] = spent()
            return out
    except Exception as e:
        out.update(kind="unsupported", err="uiautomation 加载失败：%s: %s" % (type(e).__name__, e))
        out["ms"] = spent()
        return out

    t = time.perf_counter()
    try:
        ctrl = _ctrl_of(win)
    except Exception as e:
        out.update(kind="unsupported", err="ControlFromHandle 失败：%s: %s" % (type(e).__name__, e))
        out["ms"] = spent()
        return out
    out["open_ms"] = int((time.perf_counter() - t) * 1000)
    if stop_if_over(timeout_ms):
        return out

    t = time.perf_counter()
    q, seen, root, tp = [ctrl], 0, None, None
    while q:
        c = q.pop(0)
        seen += 1
        if seen > cap:
            break
        try:
            p = c.GetPattern(auto.PatternId.TextPattern)
        except Exception:
            p = None
        if p is not None:
            root, tp = c, p
            break
        try:
            kids = c.GetChildren()
        except Exception:
            kids = []
        q.extend(kids or [])
        if seen % 20 == 0 and spent() > min(int(timeout_ms or TEXT_TIMEOUT_MS), TEXT_CAP_MS):
            break
    out["walk_nodes"] = seen
    out["walk_ms"] = int((time.perf_counter() - t) * 1000)
    if root is None:
        out.update(kind="unsupported",
                   err="树里 %d 个节点内没有支持 TextPattern 的控件（这类窗口没有文本层）" % seen)
        out["ms"] = spent()
        return out
    out["text_node"] = {"type": root.ControlTypeName, "name": (root.Name or "")[:60]}
    if stop_if_over(timeout_ms):
        return out

    t = time.perf_counter()
    try:
        doc = tp.DocumentRange
        txt = doc.GetText(-1)
    except Exception as e:
        out.update(kind="error", err="读整窗文本失败：%s: %s" % (type(e).__name__, e))
        out["ms"] = spent()
        return out
    out["text_ms"] = int((time.perf_counter() - t) * 1000)
    out["chars"] = len(txt or "")
    out["text_matches"] = (txt or "").lower().count((needle or "").lower()) if needle else 0
    if not out["text_matches"]:
        out.update(kind="notfound",
                   err="文本层里没有「%s」（整窗读了 %d 字）" % (needle, out["chars"]))
        out["ms"] = spent()
        return out
    if stop_if_over(timeout_ms):
        return out

    t = time.perf_counter()
    try:
        rng = doc.FindText(needle, False, bool(ignore_case))
    except Exception as e:
        out.update(kind="error", err="FindText 抛错：%s: %s" % (type(e).__name__, e))
        out["ms"] = spent()
        return out
    out["find_ms"] = int((time.perf_counter() - t) * 1000)
    if rng is None:
        out.update(kind="notfound", err="文本层有「%s」但 FindText 取不到 range" % needle)
        out["ms"] = spent()
        return out
    try:
        rtxt = rng.GetText(-1)
    except Exception:
        rtxt = ""
    out["range_text"] = _short(rtxt, 60)
    # 自检：Chromium 的 FindText 会返回文本对不上的 range，这种字形框不能当身份
    out["glyph_trusted"] = bool(rtxt and needle and needle.lower() in rtxt.lower())
    try:
        rs = rng.GetBoundingRectangles() or []
        rects = [[r.left, r.top, r.right - r.left, r.bottom - r.top] for r in rs]
    except Exception:
        rects = []
    rect = _merge_line_rects(rects)
    out["rects"] = rects[:6]
    out["rect"] = rect
    out["glyph"] = {"rect": rect, "pieces": rects[:4]} if rect else None
    if rect:
        out["center"] = [rect[0] + rect[2] // 2, rect[1] + rect[3] // 2]
    out["ok"] = True
    out["ms"] = spent()
    return out


def text_find(win, needle, nth=0, timeout_ms=TEXT_TIMEOUT_MS, cap=TEXT_CAP_NODES, ignore_case=True):
    """文本层快路（兼容旧签名）：返回 _text_probe 的结果。
    nth>0 不支持——Chromium 迭代一次 500ms，没有意义；回执里会说明。"""
    tr = _text_probe(win, needle, timeout_ms=timeout_ms, cap=cap, ignore_case=ignore_case)
    if nth:
        tr["nth_ignored"] = "文本层不做第 k 个命中（Chromium MoveEndpointByRange 每次 ~500ms）"
    return tr


# ==== L1t 硬超时守卫（2026-11-29）====
# 为什么要有它：_text_probe 只能内联跑（COM 套间），单次 COM 调用可以挂死——本机 DSH
# 实测 60136ms，而软预算只在 COM 步骤之间检查，拦不住这样的挂死。这里把整次探测扔进
# 子进程，主进程只等 TEXT_HARD_TIMEOUT_MS（默认 1500），到点 TerminateProcess，按
# text_miss 交给调用方降级。子进程自己重建 UIA 对象：本机实测解释器启动+import 目标.py
# +uiautomation 初始化+ControlFromHandle 共 268ms，1.5s 装得下。
# 开关：SPINE_TEXT_HARD_TIMEOUT=0/off/false → 退回旧的内联行为；给数字则改硬超时毫秒数。
TEXT_HARD_TIMEOUT_MS = 1500

_TEXT_WORKER_SRC = r'''
import importlib.util, json, os, sys
p = json.loads(sys.stdin.buffer.read().decode("utf-8"))
spec = importlib.util.spec_from_file_location("tgt", os.path.join(p["here"], p["file"]))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
win = {"hwnd": p["hwnd"], "cls": p.get("cls") or "", "title": p.get("title") or "",
       "rect": p.get("rect") or [0, 0, 0, 0]}
r = m._text_probe(win, p["needle"], timeout_ms=p.get("timeout_ms") or 300,
                  cap=p.get("cap") or 400, ignore_case=bool(p.get("ignore_case")))
sys.stdout.write("__JSON__" + json.dumps(r, ensure_ascii=False, default=str) + "\n")
sys.stdout.flush()
'''


def _text_hard_timeout_ms():
    """硬超时毫秒数；<=0 表示关闭守卫（退回旧行为）。"""
    env = (os.environ.get("SPINE_TEXT_HARD_TIMEOUT") or "").strip()
    if not env:
        return TEXT_HARD_TIMEOUT_MS
    if env.lower() in ("0", "off", "false", "no"):
        return 0
    try:
        return max(200, min(10000, int(float(env))))
    except Exception:
        return TEXT_HARD_TIMEOUT_MS


def text_find_guarded(win, needle, nth=0, timeout_ms=TEXT_TIMEOUT_MS, cap=TEXT_CAP_NODES,
                      ignore_case=True, hard_ms=None):
    """带硬超时的 text_find：子进程跑 _text_probe，主进程最多等 hard_ms。

    超时/子进程失败都返回 ok=False 的 miss（kind=hard_timeout / helper_error），
    调用方照旧走 text_miss 降级。SPINE_TEXT_HARD_TIMEOUT=0 → 与 text_find 完全一致（加 guard=off）。
    hard_ms：调用方给更小的上限（总预算到点时用），不给就用 _text_hard_timeout_ms()。
    """
    hard = _text_hard_timeout_ms()
    if hard_ms:
        hard = max(200, int(hard_ms))
    if hard <= 0:
        tr = text_find(win, needle, nth, timeout_ms=timeout_ms, cap=cap, ignore_case=ignore_case)
        tr["guard"] = "off"
        return tr
    t0 = time.perf_counter()
    payload = json.dumps({"here": HERE, "file": os.path.basename(__file__),
                          "hwnd": int(win.get("hwnd") or 0), "cls": win.get("cls"),
                          "title": win.get("title"), "rect": win.get("rect"),
                          "needle": needle, "timeout_ms": timeout_ms, "cap": cap,
                          "ignore_case": bool(ignore_case)}, ensure_ascii=False)
    tr, err = None, None
    try:
        r = subprocess.run([PY, "-c", _TEXT_WORKER_SRC], input=payload.encode("utf-8"),
                           capture_output=True, timeout=hard / 1000.0,
                           creationflags=NOSPAWN)
        txt = (r.stdout or b"").decode("utf-8", "replace")
        for line in reversed(txt.splitlines()):
            if line.startswith("__JSON__"):
                tr = json.loads(line[len("__JSON__"):])
                break
        if tr is None:
            err = "子进程没吐出结果（rc=%s）：%s" % (
                r.returncode, ((r.stderr or b"").decode("utf-8", "replace") or txt)[-400:])
    except subprocess.TimeoutExpired:
        err = "文本层硬超时 %dms：子进程 COM 调用挂死，已杀进程，按 text_miss 降级" % hard
    except Exception as e:
        err = "文本层子进程失败：%s: %s" % (type(e).__name__, e)
    if tr is None:
        tr = {"ok": False, "budget_mode": "hard", "hard_ms": hard, "err": err,
              "kind": "hard_timeout" if (err or "").startswith("文本层硬超时") else "helper_error"}
    tr["ms"] = int((time.perf_counter() - t0) * 1000)
    tr["guard"] = "hard"
    if nth:
        tr["nth_ignored"] = "文本层不做第 k 个命中（Chromium MoveEndpointByRange 每次 ~500ms）"
    return tr


def _name_controls(win, needle, deadline_ms=220, cap=TEXT_CAP_NODES + 200):
    """名字里含 needle 的控件框（anchor 的包含匹配兜底）。
    只认控件名，不认正文——正文里的字不是控件身份。"""
    t0 = time.perf_counter()
    diag = {"ms": 0, "nodes_seen": 0, "truncated": False}
    try:
        sem = _sem()
        auto = sem.auto
        root = _ctrl_of(win)
    except Exception as e:
        diag["ms"] = int((time.perf_counter() - t0) * 1000)
        return [], diag, "拿不到窗口控件：%s: %s" % (type(e).__name__, e)
    nd = (needle or "").lower()
    out, q, seen = [], [root], 0
    win_rect = win.get("rect") or [0, 0, 0, 0]
    while q and seen < cap:
        if (time.perf_counter() - t0) * 1000.0 > deadline_ms:
            diag["truncated"] = True
            break
        c = q.pop(0)
        seen += 1
        try:
            nm = c.Name or ""
        except Exception:
            nm = ""
        if nm and nd in nm.lower():
            try:
                r = c.BoundingRectangle
                rect = [int(r.left), int(r.top), int(r.right - r.left), int(r.bottom - r.top)]
            except Exception:
                rect = [0, 0, 0, 0]
            huge = win_rect[2] > 0 and rect[2] >= win_rect[2] - 8 and rect[3] >= win_rect[3] - 8
            if rect[2] > 8 and rect[3] > 8 and not huge:
                try:
                    t = (c.ControlTypeName or "").replace("Control", "")
                except Exception:
                    t = ""
                try:
                    cls_nm = c.ClassName or ""
                except Exception:
                    cls_nm = ""
                out.append({"n": nm, "t": t, "c": cls_nm, "r": rect, "off": False, "en": True})
        try:
            q.extend(c.GetChildren() or [])
        except Exception:
            pass
    diag["ms"] = int((time.perf_counter() - t0) * 1000)
    diag["nodes_seen"] = seen
    return out, diag, None


def _box_area(b):
    return max(0, b[2]) * max(0, b[3])


def _box_has_point(b, x, y, pad=0):
    return (b[0] - pad) <= x <= (b[0] + b[2] + pad) and (b[1] - pad) <= y <= (b[1] + b[3] + pad)


def _box_center(b):
    return (b[0] + b[2] / 2.0, b[1] + b[3] / 2.0)


def _center_dist(a, b):
    ax, ay = _box_center(a)
    bx, by = _box_center(b)
    return ((ax - bx) ** 2 + (ay - by) ** 2) ** 0.5


def _text_anchor(win, needle, tr):
    """字形框 → 控件身份校验（Lead 2026-11-25 要求；实测依据见上面的 2)）。

    为什么必须校验：FindText 返回「文档里第一个匹配」，不是想点的那个控件。DSH 实测
    FindText("插件") 落在聊天正文 (129,573)，真正可点是侧栏 ButtonControl(96,305,381,48)。

    判定分三档（strength 写进回执，调用方自己决定要不要信）：
      strong：glyph_trusted 且字形框在名字命中的控件框内，或离它 <TEXT_NEAR_PX；
      weak  ：glyph 不可信（Chromium range 文本对不上）+ 只有 1 个精确同名控件 + 整窗文本确实含该词
              —— 字形没法指认，但「文本里有这个词」和「控件名就是这个词」两条独立事实都成立；
      None  ：其余（多候选、字形可信却对不上）→ text_miss(ambiguous_or_outside)，不许点。
    返回 (anchor|None, diag, err)。"""
    t0 = time.perf_counter()
    diag = {"strength": None}
    # 引擎路由：Chromium/Electron 的 helper 走 FromHandle 只看到 8–39 个原生壳节点，
    # 名字控件在 python 客户端那头（实测 DSH「插件」helper 0 命中且白等 600ms，python 165ms 命中）。
    cls_l = (win.get("cls") or "").lower()
    chromium_like = cls_l.startswith("chrome_widgetwin") or cls_l.startswith("mozilla")
    # 2026-11-25 冷启优化：先 DFS 早退（DSH 侧栏控件在文档顺序前 40 个节点内，31–38ms，
    # 而原来等 BFS 扫完 774 节点要 315–453ms，是首个 find 245ms 的主体）。
    # cap/预算内没找到就按原顺序回落 helper / py-BFS，深层列表的情况行为不变。
    dfs, ddfs, edfs = name_dfs(win, needle)
    diag["dfs_ms"] = ddfs.get("ms")
    diag["dfs_seen"] = ddfs.get("nodes_seen")
    if ddfs.get("truncated"):
        diag["dfs_truncated"] = True
    exact = [n for n in (dfs or []) if (n.get("n") or "").strip() == needle]
    if exact:
        diag["exact_engine"] = "dfs"
    nodes, d1, e1 = [], {"ms": 0}, None
    if not exact and not chromium_like:
        nodes, d1, e1 = uia_find(win, needle, budget_ms=150)   # 原生窗口：helper 快路，实测 8–12ms
        diag["exact_ms"] = d1.get("ms")
        exact = [n for n in (nodes or []) if (n.get("n") or "").strip()]
        if exact:
            diag["exact_engine"] = "helper"
    if not exact:
        p2, pd2, pe2 = py_uia_find_guarded(win, needle, budget_ms=400)   # t6：Chromium 上 BFS 会挂 60s
        diag["py_ms"] = pd2.get("ms")
        diag["py_seen"] = pd2.get("nodes_seen")
        exact = [n for n in (p2 or []) if (n.get("n") or "").strip() == needle]
        if exact:
            diag["exact_engine"] = "uia-py"
        elif pe2:
            diag["py_err"] = pe2
    if not exact and not chromium_like:
        # 原生窗口 python 也没精确命中，再回 helper 试一次（有的提供者只在 helper 视图里）
        nodes2, d3, e3 = uia_find(win, needle, budget_ms=150)
        exact = [n for n in (nodes2 or []) if (n.get("n") or "").strip()]
        if exact:
            diag["exact_engine"] = "helper2"
        diag["exact_ms2"] = d3.get("ms")
        e1 = e1 or e3
    diag["exact_candidates"] = len(exact)
    # t26：把精确同名的名字带出去——回执要说清「是哪个名字」，只给个数等于没说。
    diag["exact_names"] = [(n.get("n") or "").strip() for n in exact if (n.get("n") or "").strip()][:6]
    cands = exact
    if not cands:
        subs, d2, e2 = _name_controls(win, needle)          # 包含匹配兜底（python BFS，220ms 上限）
        diag["substr_ms"] = d2.get("ms")
        diag["substr_truncated"] = d2.get("truncated")
        diag["substr_candidates"] = len(subs)
        cands = subs
        if e1 and e2:
            diag["ms"] = int((time.perf_counter() - t0) * 1000)
            return None, diag, "UIA 两条名字通道都失败：%s / %s" % (e1, e2)
    diag["candidates"] = len(cands)
    if not cands:
        diag["ms"] = int((time.perf_counter() - t0) * 1000)
        return None, diag, "UIA 树里没有名字含「%s」的控件（正文里的字不是控件身份）" % needle
    cands = sorted(cands, key=lambda n: _box_area(n.get("r") or [0, 0, 0, 0]))
    g = tr.get("rect")
    trusted = bool(tr.get("glyph_trusted"))
    if g and trusted:
        gx, gy = _box_center(g)
        for c in cands:
            if _box_has_point(c["r"], gx, gy, pad=2):
                diag.update(strength="strong", how="glyph_inside", glyph=g)
                diag["ms"] = int((time.perf_counter() - t0) * 1000)
                return c, diag, None
        near = [(c, _center_dist(c["r"], g)) for c in cands]
        near = [(c, dd) for c, dd in near if dd < TEXT_NEAR_PX]
        if near:
            c, dd = min(near, key=lambda x: x[1])
            diag.update(strength="strong", how="glyph_near_%dpx(%.0f)" % (TEXT_NEAR_PX, dd), glyph=g)
            diag["ms"] = int((time.perf_counter() - t0) * 1000)
            return c, diag, None
    if (not trusted) and len(exact) == 1 and (tr.get("text_matches") or 0) > 0 \
            and os.environ.get("SPINE_TEXT_WEAK", "1") != "0":
        diag.update(strength="weak", how="name_exact+doc_text(字形不可信)",
                    glyph=g, range_text=tr.get("range_text"))
        diag["ms"] = int((time.perf_counter() - t0) * 1000)
        return exact[0], diag, None
    diag["ms"] = int((time.perf_counter() - t0) * 1000)
    diag["glyph_trusted"] = trusted
    diag["glyph_rect"] = g
    diag["anchor_rects"] = [c.get("r") for c in cands[:6]]
    if trusted:
        why = "字形框 %s 不在 %d 个名字命中的控件框内、也不在 %dpx 内" % (g, len(cands), TEXT_NEAR_PX)
    else:
        why = ("字形不可信（range 文本=%r）且精确同名控件有 %d 个，无法指认"
               % (tr.get("range_text"), len(exact)))
    return None, diag, why + "——判 text_miss(ambiguous_or_outside)"


# ==== 主解析 ====
def _resolve_tpl(opt, base, win, name, dry, t_start=None):
    """--by tpl：直接用元素库里记着的模板路径定位（名字↔模板双向的那一半）。
    和 --by vision 的区别：vision 让 手眼.py 按名字再查一遍库并做 tag 守卫；
    tpl 只认「这个名字在库里挂着哪张图」，图就是唯一依据，命中框仍要过窗内校验。"""
    t0 = t_start or time.perf_counter()
    tpl = (opt.get("tpl") or "").strip()
    hint = lib_hint(name) if name else None
    src_why = ""
    if not tpl and hint:
        tpl = (hint.get("template") or "").strip()
        if tpl:
            src_why = "（模板取自元素库：%s）" % os.path.basename(tpl)
    if not tpl:
        if name:
            why_tpl = "--by tpl 需要一条模板：元素库里「%s」没有挂着模板%s" % (
                name, "，也没给 --tpl" if not opt.get("tpl") else "")
        else:
            why_tpl = "--by tpl 需要一条模板：没给 --tpl（这条元素库记录没有名字可查，只能靠图）"
        return _json(dict(base, ok=False, source="template", tier="L3",
                          ms=int((time.perf_counter() - t0) * 1000),
                          why=why_tpl,
                          next="给 --tpl <图片路径>；或先 --by auto 按名字找一次（UIA 命中会回填名字与 box），或 learn 一张该控件模板"), 1)
    v, verr, vms = vision_find_template(tpl)
    if not v:
        return _json(dict(base, ok=False, source="template", tier="L3",
                          ms=int((time.perf_counter() - t0) * 1000),
                          why="按模板 %s 定位失败：%s" % (os.path.basename(tpl), verr),
                          next="确认窗口在前台、尺寸与学模板时一致；或重新 learn 一张"), 1)
    box = [int(x) for x in v["box"]]
    center = [box[0] + box[2] // 2, box[1] + box[3] // 2]
    if not _box_inside_window(box, win["rect"]):
        return _json(dict(base, ok=False, source="template", tier="L3", rect=box, center=center,
                          ms=int((time.perf_counter() - t0) * 1000), score=v.get("score"),
                          why="模板 %s 分 %.2f 但命中框中心 (%d,%d) 在窗口 %s 之外——跨窗口假阳性，拒绝"
                              % (os.path.basename(tpl), float(v.get("score") or 0),
                                 center[0], center[1], win["rect"]),
                          next="切到该窗口并确认没被遮挡；模板可能是在旧位置/旧尺寸下学的"), 1)
    ident = point_identity(center[0], center[1])
    bf = None if opt.get("no_write") else backfill_vision(name, win, tpl, box, center,
                                                          v.get("score"), ident, dry)
    ms_total = int((time.perf_counter() - t0) * 1000)
    brk = v.get("ms_break") or {}
    slow = ""
    if ms_total >= 400:
        slow = "；慢在：截屏 %sms（整屏 PNG 落盘）+ 模板匹配 %sms（脊髓.py 子进程）+ 解释器启动 ~60ms" \
               % (brk.get("capture"), brk.get("match"))
    return _json(dict(base, ok=True, source="template", tier="L3", by="tpl", rect=box, center=center,
                      ms=ms_total, score=v.get("score"), tiers=brk,
                      tpl=os.path.basename(tpl), src=v.get("src"), uia_identity=ident, backfill=bf,
                      why="按元素库模板 %s 定位，%s 分 %.2f%s%s"
                          % (os.path.basename(tpl), v.get("src") or "template",
                             float(v.get("score") or 0), src_why, slow),
                      next=None if ident else "落点没有 UIA 身份，名字没法回填"), 0)


# ==== 2026-11-29（T5 整合）：把「矩形推算 / 视觉定位」挂进判层链 ====
# 依据（T1/T4 实测，见 坐标来源表.md）：Chromium 系窗口（Chrome_WidgetWin_*）的 UIA 树只有
# Window/TitleBar/Pane，GetChildren 120ms 不返回、单次 COM 调用还能挂 60s；所以 CDP 没命中时
# 再付 UIA/文本/Win32 全是白付。Chromium 的链改成 矩形推算(≈120ms) → 视觉定位(≈1.4s) → OCR(兜底)。
# 原生窗口不动：仍旧 UIA 优先（它快，且只有它有真控件树）。
_CHROMIUM_CLASSES = ("Chrome_WidgetWin_0", "Chrome_WidgetWin_1", "Chrome_WidgetWin_2",
                     "Chrome_RenderWidgetHostHWND")
_VISION_KEEP = "_spine_vision_locate_v1"
_RECT_KEEP = "_spine_rect_calc_v1"
_SVC_PORT = int(os.environ.get("REFLEX_PORT", "8811"))
_VREADY = {"at": 0.0, "ok": False, "why": ""}
_VETO = {"at": 0.0, "why": ""}       # 运行期否决：某一帧慢得离谱就十分钟内别再问视觉服务


def _svc_vision_ready():
    """常驻服务里有没有 /vision（有没有预热过的模型）。没有的话本进程只能冷启 ~6.4s，
    那还不如不进视觉链（改前 Chromium 的视觉兜底约 1.9s）。结果缓存 30s，一次 /health 而已。"""
    if _service_pid() == os.getpid():
        return True
    if _VETO["why"] and time.time() - _VETO["at"] < 600:
        _VREADY.update(at=time.time(), ok=False, why=_VETO["why"])
        return False
    now = time.time()
    if now - _VREADY["at"] < 30.0:
        return _VREADY["ok"]
    ok = False
    why = ""
    try:
        import urllib.request as _ur
        with _ur.urlopen("http://127.0.0.1:%d/health" % _SVC_PORT, timeout=1.0) as r:
            h = json.loads(r.read().decode("utf-8"))
        vp = (h or {}).get("vision_prewarm")
        ok = "vision_prewarm" in (h or {})
        if ok and isinstance(vp, dict):
            # 预热失败 / 服务进程拿不到 GPU（被计划任务拉起时见过）→ 视觉层会退到 CPU，
            # 本机实测 1.3s 变 11s 且预算到点截断、常常认不出字。这种情况宁可走 OCR，不占这条慢路。
            if not vp.get("done"):
                ok, why = False, "vision_prewarm_pending"
            elif vp.get("why") not in (None, "", "ok"):
                ok, why = False, "vision_prewarm_failed"
            elif str(vp.get("dev") or "").lower() == "cpu":
                ok, why = False, "vision_yolo_cpu"
            elif isinstance(vp.get("ms"), int) and vp["ms"] > 9000:
                # 预热耗时是这个进程快慢的低成本探针：交互会话里起的 4.3–4.7s，
                # 计划任务/WMI 拉起的那个 14.7–16.2s，且它的 OCR 一帧要 11s（另一份 1.3s）。
                ok, why = False, "vision_process_slow"
    except Exception:
        ok = False
    _VREADY.update(at=now, ok=bool(ok), why=why)
    return bool(ok)


def _mod_by_path(key, fname):
    """按文件路径加载同目录模块，并用固定 key 缓存在 sys.modules —— 模型对象只加载一次。"""
    m = sys.modules.get(key)
    if m is not None:
        return m
    import importlib.util as _ilu
    spec = _ilu.spec_from_file_location(key, os.path.join(HERE, fname))
    m = _ilu.module_from_spec(spec)
    m.__name__ = key
    spec.loader.exec_module(m)
    sys.modules[key] = m
    return m


def _spine_dir():
    return os.environ.get("SPINE_DIR") or HERE


def _svc_token():
    for p in (os.path.join(_spine_dir(), "spine-token.txt"), os.path.join(HERE, "服务token.txt")):
        try:
            with open(p, encoding="utf-8") as f:
                t = f.read().strip()
            if t:
                return t
        except Exception:
            continue
    return ""


def _service_pid():
    """常驻服务的 pid（spine-token.json 里写着）。读不到返回 None。"""
    try:
        p = os.path.join(_spine_dir(), "spine-token.json")
        with open(p, encoding="utf-8") as f:
            return int((json.load(f) or {}).get("pid") or 0) or None
    except Exception:
        return None


def _is_chromium(win):
    """这是不是因为 UIA 里根本没有渲染层的 Chromium 窗口。"""
    cls = str((win or {}).get("cls") or "")
    if cls in _CHROMIUM_CLASSES:
        return True
    exe = str((win or {}).get("_exe") or "").lower()
    if not exe:
        try:
            exe = (_proc_exe((win or {}).get("pid")) or "").lower()
        except Exception:
            exe = ""
    return any(b in exe for b in BROWSER_EXES + ELECTRON_EXES)


def _svc_vision(text, box, budget_ms=2500, hard_ms=5000):
    """问常驻服务要视觉命中（模型在服务进程里预热过，第一次也能 1.4s 级）。服务不通返回 None。"""
    try:
        import urllib.request as _ur
    except Exception:
        return None
    body = json.dumps({"text": text, "box": box, "budget_ms": int(budget_ms)},
                      ensure_ascii=False).encode("utf-8")
    req = _ur.Request("http://127.0.0.1:%d/vision" % _SVC_PORT, data=body,
                      headers={"Content-Type": "application/json"}, method="POST")
    tok = _svc_token()
    if tok:
        req.add_header("Authorization", "Bearer " + tok)
    try:
        with _ur.urlopen(req, timeout=max(1.0, hard_ms / 1000.0)) as r:
            j = json.loads(r.read().decode("utf-8"))
        return j if isinstance(j, dict) else None
    except Exception:
        return None


def vision_locate(name, win, budget_ms=2500, hard_ms=5000):
    """L3v：视觉定位.py（YOLO 候选框 + 框内 OCR）。
    返回 (hit, err, ms, stages, via)；hit 是 {text, rect:[l,t,w,h], score, ...}。
    优先问常驻服务（模型已预热）；服务不通才在本进程加载（冷启 ~6.4s，会如实记在 ms 里）。"""
    t0 = time.perf_counter()
    box = win.get("rect") or None
    if _service_pid() != os.getpid():          # 自己就是服务时不能再回调自己
        r = _svc_vision(name, box, budget_ms=budget_ms, hard_ms=hard_ms)
        if r is not None:
            ms = int((time.perf_counter() - t0) * 1000)
            if ms > 4000:
                # 这一帧慢得离谱（服务进程被拖慢 / OCR 掉回 CPU）：十分钟内别再问它，
                # 否则每次 CDP 没命中的 Chromium 窗口都要白等 11s。
                _VETO.update(at=time.time(), why="vision_slow_%dms" % ms)
            msx = r.get("matches") or []
            if msx:
                return msx[0], None, ms, r.get("stages") or {}, "service"
            return None, "服务端没认出「%s」（%sms）" % (name, ms), ms, r.get("stages") or {}, "service"
    try:
        m = _mod_by_path(_VISION_KEEP, "视觉定位.py")
    except Exception as e:
        return None, "视觉定位.py 加载失败：%s" % (e,), int((time.perf_counter() - t0) * 1000), {}, "local"
    q = queue.Queue()

    def _go():
        try:
            q.put(("ok", m.locate(name, box=box, budget_ms=budget_ms)))
        except Exception as e:
            q.put(("err", repr(e)[:200]))

    th = threading.Thread(target=_go, name="spine-vision-locate", daemon=True)
    th.start()
    th.join(max(400, int(hard_ms)) / 1000.0)
    ms = int((time.perf_counter() - t0) * 1000)
    if th.is_alive() or q.empty():
        return None, "视觉定位 %dms 未返回（本进程冷启或模型卡住）" % ms, ms, {}, "local"
    kind, val = q.get()
    if kind != "ok":
        return None, "视觉定位异常：%s" % (val,), ms, {}, "local"
    hits = (val or {}).get("matches") or []
    stages = (val or {}).get("stages") or {}
    if hits:
        return hits[0], None, ms, stages, "local"
    return None, (val or {}).get("err") or "本进程没认出「%s」" % name, ms, stages, "local"


def rect_calc(win, name, budget_ms=200):
    """L1r：UIA 矩形推算（自身矩形 → 可点中心 → 祖先链）。推不出就是 none，不凑坐标。
    返回 (r, err, ms)。"""
    t0 = time.perf_counter()
    try:
        m = _mod_by_path(_RECT_KEEP, "矩形推算.py")
    except Exception as e:
        return None, "矩形推算.py 加载失败：%s" % (e,), int((time.perf_counter() - t0) * 1000)
    try:
        r = m.locate(hwnd=int(win.get("hwnd") or 0), name=name, exact=True, budget_ms=budget_ms)
    except Exception as e:
        return None, "矩形推算抛错：%s" % (repr(e)[:160],), int((time.perf_counter() - t0) * 1000)
    return r, None, int((time.perf_counter() - t0) * 1000)


def ocr_text_guarded(win, name, timeout_ms=3000, exact=False):
    """整窗认字找文字：子进程跑 识屏.py，超时就杀掉。

    为什么不在主进程里直接 import：服务进程里同一段 Windows OCR 实测 5.4s
    （CLI 里 0.6s），会把一次 find 拖过 4s 死线；子进程可以杀，超时回 miss。
    """
    cmd = [PY, os.path.join(HERE, "识屏.py"),
           "--rect", ",".join(str(int(x)) for x in (win.get("rect") or [0, 0, 0, 0])),
           "--text", name]
    if win.get("hwnd"):
        cmd += ["--hwnd", str(int(win["hwnd"]))]
    if exact:
        cmd.append("--exact")
    t0 = time.perf_counter()
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=max(0.6, timeout_ms / 1000.0),
                           creationflags=NOSPAWN)
    except subprocess.TimeoutExpired:
        return None, {"err": "OCR 超时（%dms 没跑完，已杀）" % int(timeout_ms),
                      "ms": int((time.perf_counter() - t0) * 1000)}
    txt = (r.stdout or b"").decode("utf-8", "replace")
    for line in reversed(txt.splitlines()):
        if not line.startswith("{"):
            continue
        try:
            j = json.loads(line)
        except Exception:
            continue
        return (j.get("hits") or None), (j.get("meta") or {"err": j.get("why")})
    return None, {"err": "OCR 子进程没吐出结果（rc=%s）" % r.returncode,
                  "ms": int((time.perf_counter() - t0) * 1000)}


def resolve(opt):
    t0 = time.perf_counter()
    name = (opt.get("name") or "").strip()
    cls_opt = (opt.get("cls") or "").strip()
    tpl_opt = (opt.get("tpl") or "").strip()
    sel_opt = (opt.get("selector") or "").strip()
    if not name and not cls_opt and not tpl_opt and not sel_opt:
        return _json({"ok": False, "why": "name 为空：空名字不当通配", "next": "给一个真实控件名，如 --name 保存；只给模板就加 --tpl <图片路径>"}, 2)
    by = (opt.get("by") or "auto").lower()
    if by not in ("auto", "uia", "vision", "template", "tpl", "text", "web", "ocr"):
        return _json({"ok": False, "why": "不认识的 --by=%s" % by, "next": "用 auto|uia|web|vision|tpl|text|ocr"}, 2)
    # 只有 --tpl（没有名字/class）时，auto 只能是模板路：元素库 204 条里 201 条没名字，只能靠图找
    if by == "auto" and tpl_opt and not name and not cls_opt:
        by = "tpl"
    nth_raw = opt.get("nth")
    nth_idx = None
    if nth_raw is not None and str(nth_raw).strip() != "":
        try:
            nth_idx = int(nth_raw)
            if nth_idx < 0:
                raise ValueError
        except Exception:
            return _json({"ok": False, "why": "nth=%s 不是非负整数" % nth_raw, "next": "--nth 0"}, 2)
    dry = bool(opt.get("dry"))
    # 2026-11-30：整次查找的总预算（毫秒）。脊髓统.py 传下来；到点就跳过后面更贵的层，
    # 而不是让「视觉冷启 5s / 文本扫描 3s」把一条 find 拖到十几秒。
    try:
        _dl_ms = int(str(opt.get("deadline_ms") or opt.get("timeout_find") or 0).strip() or 0)
    except Exception:
        _dl_ms = 0
    if not _dl_ms:
        try:
            _dl_ms = int(float(os.environ.get("SPINE_FIND_DEADLINE_S", "0") or 0) * 1000)
        except Exception:
            _dl_ms = 0

    def _dl_left():
        if not _dl_ms:
            return 10 ** 9
        return int(_dl_ms - (time.perf_counter() - t0) * 1000)
    win, werr = pick_window(opt.get("window"))
    if not win:
        return _json({"ok": False, "name": name, "source": None, "tier": None,
                      "ms": int((time.perf_counter() - t0) * 1000),
                      "why": "窗口没定位到：" + str(werr), "next": "用 python 目标.py windows 看可见窗口"}, 1)
    tiers = {}
    degraded = []
    try:
        uia_budget = int(opt.get("uia_timeout") or 150)
    except Exception:
        uia_budget = 150
    base = {"name": name, "window": win["title"], "window_from": win.get("window_from"),
            "hwnd": win["hwnd"], "cls": win["cls"], "degraded": degraded}
    why = []

    # 2026-11-28.33：按 CSS 选择器定位网页元素（链里无稳定名字的控件走这条）
    if sel_opt and web_enabled():
        _swf = web_find_css(win, sel_opt)
        if _swf.get("ok"):
            _sel_el = (_swf.get("elements") or [{}])[0]
            _svp = _swf.get("viewport")
            _srect = _web_screen_rect(_sel_el["rect"], _svp, _swf.get("dpr") or 1)
            _scx = int(round(_srect[0] + _srect[2] / 2.0))
            _scy = int(round(_srect[1] + _srect[3] / 2.0))
            return _json(dict(base, ok=True, source="web", tier="L1s", engine="cdp", by="web",
                              selector=sel_opt, rect=_srect, center=[_scx, _scy],
                              visible=True, enabled=True,
                              cls="dom:" + str(_sel_el.get("tag") or ""),
                              type=str(_sel_el.get("tag") or ""),
                              uia_name=_short(_sel_el.get("text") or sel_opt, 60),
                              ms=int((time.perf_counter() - t0) * 1000), tiers={"web": _swf.get("ms")},
                              candidates=1, candidates_total=1,
                              web={"port": (_swf.get("page") or {}).get("port"),
                                   "target_id": (_swf.get("page") or {}).get("id"),
                                   "title": (_swf.get("page") or {}).get("title"),
                                   "url": _swf.get("url"), "method": "cdp-selector",
                                   "viewport": _svp, "dpr": _swf.get("dpr")},
                              why="L1s(selector): 命中「%s」（%s「%s」）；屏幕矩形 %s"
                                  % (sel_opt, _sel_el.get("tag"), _short(_sel_el.get("text"), 40), _srect),
                              next=None), 0)
        why.append("L1s(selector): %s" % (_swf.get("why") or "没命中"))
        degraded.append("selector_miss")

    # 2026-11-28（OCR 层进 resolve）：--by ocr 直接用窗口画面认字。
    # 放在 auto 判层之前：显式要 OCR 就不该再付 UIA/CDP 的探测成本。
    if by == "ocr":
        try:
            import 识屏 as _OCRm
        except Exception as _eo:
            return _json({**base, "ok": False, "source": "ocr", "tier": "L3o",
                          "ms": int((time.perf_counter() - t0) * 1000),
                          "why": "OCR 模块加载失败：%s" % _eo,
                          "next": "确认 rapidocr_onnxruntime 已装：python -m pip install rapidocr_onnxruntime"}, 1)
        # 2026-11-28.13 轨迹缓存：同一个窗口同一句话认过一次就不再认。
        # 先用「那一小块画面」的指纹验证它还在原地，再直接用坐标；验不过就退回 OCR。
        try:
            import 轨迹 as _tracem
            _hit = _tracem.recall(win, name)
            if _hit:
                return _json({**base, "ok": True, "source": "trace", "tier": "L0t",
                              "at": _hit["at"], "center": _hit["at"], "box": _hit["box"],
                              "hits": _hit["hits"], "anchor": _hit["anchor"],
                              "ms": int((time.perf_counter() - t0) * 1000),
                              "note": "坐标来自轨迹缓存（窗口画面指纹验证过），不是这次重新识别的",
                              "state": "ok"}, 0)
        except Exception:
            pass
        _hits, _meta = _OCRm.find_text(win["rect"], name, exact=False, hwnd=win.get("hwnd"))
        if not _hits:
            return _json({**base, "ok": False, "source": "ocr", "tier": "L3o",
                          "ms": int((time.perf_counter() - t0) * 1000),
                          "why": "窗口画面里没认出「%s」" % name, "ocr": _meta,
                          "next": "换更短的字、把窗口最大化，或 --by ocr 前先 --by auto 看名字层有没有"}, 2)
        _h = _hits[0]
        try:
            import 轨迹 as _tracem2
            _tracem2.remember(win, name, _h["center"], _h["box"], source="ocr")
        except Exception:
            pass
        return _json({**base, "ok": True, "source": "ocr", "tier": "L3o",
                      "at": _h["center"], "center": _h["center"], "box": _h["box"],
                      "text": _h["text"], "score": _h["score"], "n_hits": len(_hits),
                      "candidates": [[c["text"], c["center"]] for c in _hits[:5]],
                      "ms": int((time.perf_counter() - t0) * 1000), "ocr": _meta,
                      "note": "坐标来自窗口画面里的文字（OCR），不是控件身份；同一文字多命中时只取最上面一条",
                      "state": "ok"}, 0)

    # 25.36 auto 判层：先看窗口进程是不是浏览器/Electron，再决定要不要付 CDP 探测。
    # 判据是一次 OpenProcess（≈0ms）；不是网页壳 → 零探测走本地层。
    # 回执给 auto_pick（web/win32）与 auto_why（一句话），调用方不必知道窗口是什么壳。
    _auto_why = ""
    _web_try = (by == "web")
    if by == "auto":
        _auto_exe = _proc_exe(win.get("pid"))
        if _auto_exe:
            win["_exe"] = _auto_exe          # 交给 web_page_for_window 复用，别重复 OpenProcess
        _auto_exe = _auto_exe or "unknown"
        _is_web_proc = any(b in _auto_exe for b in BROWSER_EXES + ELECTRON_EXES)
        base["auto_pick"] = "win32"
        if not name:
            _auto_why = "没有 --name（网页层按 DOM 文本找）→ 本地层"
        elif tpl_opt:
            _auto_why = "带 --tpl：走模板路，不探网页层"
        elif not web_enabled():
            _auto_why = "SPINE_WEB=0，网页层已关 → 本地层"
        elif not _is_web_proc:
            _auto_why = "进程 %s 不在浏览器/Electron 名单 → 本地层（未探 CDP）" % _auto_exe
        else:
            _regs = win.get("_regs") or _read_debug_ports()
            win["_regs"] = _regs
            _own = [p for p, v in _regs.items()
                    if str((v or {}).get("pid") or "") == str(win.get("pid"))
                    and not (v or {}).get("last_fail")]
            base["auto_pick"] = "web"
            _web_try = True
            if _own:
                _auto_why = "进程 %s + 端口 %s 已登记 → 先试 CDP" % (_auto_exe, ",".join(sorted(_own)))
            else:
                _auto_why = "进程 %s 是网页壳，登记表没有它的端口 → 探 %s" % (
                    _auto_exe, ",".join(str(p) for p in _web_ports()))
        base["auto_why"] = _auto_why

    # L1w：网页层（CDP）。auto 时只在「进程是网页壳」时才探；显式 --by web 不受名单限制。
    # 排在文本层/UIA 之前：Chromium 的 UIA 只有窗口级 3–8 个空壳节点（AX 不自开），DOM 才是它的真实语义树。
    if name and not tpl_opt and _web_try and web_enabled():
        _win_key = (win["hwnd"], win["title"])
        _miss = _WEB_MISS.get(_win_key)
        if by == "auto" and _miss and _miss[0] > time.time():
            _wp, _wperr = None, _miss[1] + "（60 秒内不重试）"
        else:
            _wp, _wperr = web_page_for_window(win)
            if _wp:
                _WEB_MISS.pop(_win_key, None)
            elif by == "auto" and any(k in (_wperr or "") for k in ("没在监听", "没有标题对得上", "全部没应答")):
                _WEB_MISS[_win_key] = (time.time() + _WEB_MISS_TTL, _wperr)
        if _wp:
            _pickw, _werr = _web_pick(win, name, nth_idx, bool(opt.get("fuzzy")), opt.get("pick"))
            if _pickw:
                tiers["web"] = _pickw["wf"].get("ms")
            else:
                tiers["web"] = (_werr.get("wf") or {}).get("ms") if _werr else None
            if _pickw:
                _elw = _pickw["element"]
                _cntw = len(_pickw["wf"].get("pool") or [])
                if by == "auto":
                    base["auto_why"] = _auto_why + "；L1w 命中（%sms）" % (tiers.get("web") or 0)
                return _json(dict(base, ok=True, source="web", tier="L1w", engine="cdp", by="web",
                                  rect=_pickw["rect"], center=_pickw["center"],
                                  visible=True, enabled=True,
                                  cls="dom:" + _elw["tag"], type=_elw.get("role") or _elw["tag"],
                                  uia_name=_short(_elw.get("text") or name, 60),
                                  ms=int((time.perf_counter() - t0) * 1000), tiers=tiers,
                                  nth=nth_idx, candidates=_cntw, candidates_total=_cntw,
                                  web={"port": _wp["port"], "target_id": _wp["id"],
                                       "title": _wp["title"], "url": _pickw["wf"].get("url"),
                                       "method": "cdp-dom", "mode": _pickw["wf"].get("mode"),
                                       "retries": _wp.get("retries"),
                                       "viewport_diag": _pickw["wf"].get("viewport_diag"),
                                       "element": {"tag": _elw["tag"],
                                                   "text": _short(_elw.get("text"), 60),
                                                   "how": _elw.get("how"),
                                                   "rect_css": [round(v, 1) for v in _elw["rect"]],
                                                   "hit_check": _elw.get("hit_check"),
                                                   "top_tag": _elw.get("top_tag")},
                                       "viewport": _pickw["vp"], "dpr": _pickw["dpr"]},
                                  why="L1w(web): CDP DOM 里%s命中「%s」（%s「%s」，%s）；屏幕矩形 %s = 视口 %s + CSS×%s"
                                      % ("精确" if _pickw["wf"].get("mode") == "exact" else "包含",
                                         name, _elw["tag"], _short(_elw.get("text"), 40),
                                         _elw.get("how"), _pickw["rect"], _pickw["vp"],
                                         _pickw["dpr"]),
                                  auto_picked=_pickw.get("auto_picked"),
                                  next=None), 0)
            why.append("L1w(web): %s" % ((_werr or {}).get("why") or "没命中"))
            degraded.append("web_miss")
            if by == "auto":
                base["auto_pick"] = "win32"
                base["auto_why"] = _auto_why + "；L1w 0 命中（%s）→ 退回本地层" % _short(
                    (_werr or {}).get("why") or "没命中", 80)
            if by == "web":
                return _json(dict(base, ok=False, source="web", tier="L1w", engine="cdp", by="web",
                                  ms=int((time.perf_counter() - t0) * 1000), tiers=tiers,
                                  why="；".join(why),
                                  candidates=[_web_cand_brief(x) for x in (_werr or {}).get("candidates") or []],
                                  pick=(_werr or {}).get("pick"),
                                  retries=_wp.get("retries"),
                                  viewport_diag=(_werr or {}).get("viewport_diag"),
                                  next="换 --fuzzy 或给更精确的名字；别把页面文案当控件名"), 1)
        else:
            why.append("L1w(web): %s" % _wperr)
            if by == "auto":
                base["auto_pick"] = "win32"
                base["auto_why"] = _auto_why + "；CDP 绑不上（%s）→ 退回本地层" % _short(_wperr, 80)
            if by == "web":
                return _json(dict(base, ok=False, source="web", tier="L1w", engine="cdp", by="web",
                                  ms=int((time.perf_counter() - t0) * 1000), tiers=tiers,
                                  why="；".join(why),
                                  next="确认 Edge/Chrome 带 --remote-debugging-port=9222 启动，且这是当前可见标签页"), 1)

    # ==== T5（2026-11-29）：Chromium 窗口在 CDP 之后的判层链 ====
    # 只给 Chromium 加：实测这台机器上 Chromium（DSH/Edge/豆包）的 UIA 树里只有
    # Window/TitleBar/Pane，GetChildren 120ms 不返回、单次 COM 还能挂 60s（--by uia 61.7s 的成因）。
    # 所以 CDP 没命中时继续付 UIA/文本/Win32 全是白付 → 改走 矩形推算(≈120ms) → 视觉(≈1.4s) → OCR 兜底。
    # 原生窗口不进这个分支，仍旧 UIA 优先（它快，而且只有它有真控件树）。
    # 视觉层只有常驻服务里才有预热过的模型。服务还是旧版（没有 /vision）时如实说一声，
    # 然后走原来的层序——不要在这条路上现付 6.4s 冷启。
    if by == "auto" and name and not tpl_opt and _is_chromium(win) and not _svc_vision_ready():
        _vw = _VREADY.get("why") or ""
        if _vw in ("vision_ocr_cpu", "vision_yolo_cpu", "vision_process_slow"):
            base["vision_service"] = ("不可用（%s 上的反射服务视觉层在 CPU / 进程太慢：实测一帧约 11s 且常认不出；"
                                      "该进程请在交互会话里重启，别用计划任务/WMI 拉起）" % _SVC_PORT)
        elif _vw:
            base["vision_service"] = "%s（%s 上的反射服务视觉预热未就绪）" % (_vw, _SVC_PORT)
        else:
            base["vision_service"] = ("absent（%s 上的反射服务没有 /vision；重启反射服务后视觉兜底才启用）"
                                      % _SVC_PORT)
        degraded.append(_vw if _vw.startswith("vision_") else "vision_service_" + (_vw or "absent"))

    if by == "auto" and name and not tpl_opt and _is_chromium(win) and _svc_vision_ready():
        base["auto_chain"] = ["L1w(web/cdp)", "L1r(矩形推算)", "L3v(视觉)", "L3o(ocr)"]

        # L1r：UIA 矩形推算。Chromium 上通常如实返回 none，但只花 ~120ms，比挂死的 UIA 便宜得多。
        rr, rerr, rms = rect_calc(win, name)
        tiers["rect"] = rms
        if rr and rr.get("usable") and rr.get("rect"):
            _r1 = [int(v) for v in rr["rect"]]
            _c1 = [_r1[0] + _r1[2] // 2, _r1[1] + _r1[3] // 2]
            if _box_inside_window(_r1, win["rect"]):
                _l0_put(win, name, cls_opt, opt.get("type"), nth_idx, bool(opt.get("fuzzy")),
                        _r1, _c1, "rect")
                return _json(dict(base, ok=True, source="rect", tier="L1r", engine="uia-rect",
                                  rect=_r1, center=_c1, visible=True, enabled=True,
                                  how=rr.get("how"), depth=rr.get("depth"),
                                  ms=int((time.perf_counter() - t0) * 1000), tiers=tiers,
                                  candidates=1, nth=nth_idx,
                                  why="L1r(矩形推算): 「%s」的矩形来自 %s（第 %s 层）；屏幕 %s"
                                      % (name, rr.get("how"), rr.get("depth"), _r1),
                                  next=None), 0)
            why.append("L1r(矩形推算): 推出的矩形 %s 中心不在窗口内，拒绝" % (_r1,))
            degraded.append("rect_outside_window")
        else:
            why.append("L1r(矩形推算): %s" % (rerr or (rr or {}).get("note") or "推不出矩形"))
            degraded.append("rect_miss")

        # L3v：视觉定位（YOLO 候选框 + 框内 OCR）。优先问常驻服务，模型在那边预热过。
        # 2026-11-30：预算不够就别付这条（本进程冷启实测 5s），交给更便宜的 OCR 兜底。
        if _dl_left() < 2600:
            _vh, _verr, _vms, _vst, _via = None, "预算不够（剩 %dms），跳过视觉层" % _dl_left(), 0, {}, "skipped"
            degraded.append("vision_skipped_deadline")
        else:
            _vh, _verr, _vms, _vst, _via = vision_locate(name, win, budget_ms=min(2500, max(600, _dl_left() - 800)),
                                                         hard_ms=min(5000, max(900, _dl_left() - 400)))
        tiers["vision"] = _vms
        if _vh:
            _v2 = [int(x) for x in _vh["rect"]]
            _c2 = [_v2[0] + _v2[2] // 2, _v2[1] + _v2[3] // 2]
            if _box_inside_window(_v2, win["rect"]):
                _l0_put(win, name, cls_opt, opt.get("type"), nth_idx, bool(opt.get("fuzzy")),
                        _v2, _c2, "vision")
                return _json(dict(base, ok=True, source="vision", tier="L3v", engine="yolo+ocr",
                                  rect=_v2, center=_c2, visible=True, enabled=True,
                                  text=_vh.get("text"), score=_vh.get("score"), via=_via,
                                  stages=_vst, ms=int((time.perf_counter() - t0) * 1000),
                                  tiers=tiers, candidates=1,
                                  why="L3v(视觉): 矩形推算没给（%s），视觉认出「%s」（%.2f，%s）；屏幕框 %s"
                                      % (degraded[-1] if degraded else "", _vh.get("text"),
                                         float(_vh.get("score") or 0), _via, _v2),
                                  next=None), 0)
            why.append("L3v(视觉): 命中框 %s 中心不在窗口内，拒绝" % (_v2,))
            degraded.append("vision_outside_window")
        else:
            why.append("L3v(视觉): %s" % (_verr or "没认出"))
            degraded.append("vision_miss")

        # L3o：OCR 兜底。整窗认字 3–8s，只有前面全空才付。
        # 2026-11-30：整窗认字再快也要 0.6–1.5s，剩余预算不够就别付（服务路径 8s 的另一半来源）。
        if not opt.get("no_ocr") and _dl_left() < 1500:
            _hits2, _meta2 = None, {"err": "预算不够（剩 %dms），跳过 OCR 层" % _dl_left()}
            degraded.append("ocr_skipped_deadline")
        elif not opt.get("no_ocr"):
            _hits2, _meta2 = ocr_text_guarded(
                win, name, timeout_ms=min(2600, max(800, _dl_left() - 200)))
            if not isinstance(_meta2, dict):   # ocr_box 有几种失败路径只回一个字符串
                _meta2 = {"note": str(_meta2)[:300]}
            tiers["ocr"] = _meta2.get("ms")
            if _hits2:
                _h2 = _hits2[0]
                return _json(dict(base, ok=True, source="ocr", tier="L3o", engine="rapidocr",
                                  at=_h2["center"], center=_h2["center"],
                                  rect=_h2["box"], box=_h2["box"],
                                  text=_h2["text"], score=_h2["score"],
                                  visible=True, enabled=True, ocr=_meta2,
                                  candidates=[[c["text"], c["center"]] for c in _hits2[:5]],
                                  ms=int((time.perf_counter() - t0) * 1000), tiers=tiers,
                                  why="L3o(OCR): 矩形推算与视觉都没命中，改整窗认字；认出「%s」" % _h2["text"],
                                  note="坐标来自窗口画面里的文字（OCR），不是控件身份",
                                  next="点前先验身份：point 一下看落点是不是它"), 0)
            why.append("L3o(OCR): %s" % ((_meta2 or {}).get("err") or "窗口画面里没认出「%s」" % name))
            degraded.append("ocr_miss")

        return _json(dict(base, ok=False, source=None, tier=None,
                          ms=int((time.perf_counter() - t0) * 1000), tiers=tiers,
                          why="；".join(why), candidates=0,
                          next="给这个窗口开 CDP 端口（--remote-debugging-port=9223），"
                               "或 --by vision 人工看图"), 1)

    # 能力注册表：auto 时算一次选层顺序，并决定是否把文本层提到 UIA 前面。
    # 只挂这一处；显式 --by text/uia 只读预算、不读顺序（见下面 budgets 段）。回执里给 registry 段，方便事后对账。
    budgets = {}
    if by == "auto" and name and not opt.get("no_registry"):
        _plan, _rmeta = _registry_plan(win, name)
        base["registry"] = _rmeta
        base["registry"]["plan"] = _plan
        budgets = _tier_budgets(_rmeta)
        if _rmeta.get("text_in_auto"):
            by = "text"
            _rmeta["promoted"] = "L1t"
            why.append("能力表：先试文字层再试控件树（%s）" % ", ".join(
                "%s=%sms" % (r.get("tier"), r.get("p50_ms")) for r in _rmeta.get("ranked") or []))
    if by == "tpl":
        return _resolve_tpl(opt, base, win, name, dry, t0)
    # 显式 --by text / --by uia 也读同一张预算表（§13.6 未做项 3）：预算只当该层上限，
    # 不选层、不改顺序、不写 registry 段（显式指定就是不许自动选层）。
    if by in ("text", "uia") and name and not budgets and not opt.get("no_registry"):
        try:
            _p2, _rm2 = _registry_plan(win, name)
            budgets = _tier_budgets(_rm2)
            if budgets:
                base["layer_budgets"] = {k: budgets[k] for k in sorted(budgets)}
        except Exception:
            budgets = {}
    # 2026-11-30：总预算到点后各层自己收手。服务进程里 COM 一挂，文本层和控件树各要 1.5s，
    # 三层叠加就是服务路径 8s 的来源（cli 4s / 服务 8s 的差）。按剩余时间压每层上限，
    # 只压上限、不取消层——保证整个 resolve 落在总预算内。
    if _dl_ms:
        _left0 = _dl_left()
        budgets = dict(budgets)
        budgets["L1t"] = max(250, min(int(budgets.get("L1t") or 1500), int(_left0 * 0.45)))
        budgets["L1"] = max(150, min(int(budgets.get("L1") or 600), int(_left0 * 0.20)))
        budgets["L2"] = max(100, min(int(budgets.get("L2") or 300), int(_left0 * 0.10)))
        base["deadline_budgets"] = {k: budgets[k] for k in sorted(budgets)}

    # L1t：文本层快路（只在显式 --by text 时走；默认 auto 不碰它，行为与以前一致）
    if by == "text":
        if not name:
            return _json(dict(base, ok=False, why="--by text 需要 --name（要查的文本片段，不是控件名）",
                              next="--by text --name 插件"), 2)
        try:
            text_timeout = int(opt.get("text_timeout") or 0) or TEXT_TIMEOUT_MS
        except Exception:
            text_timeout = TEXT_TIMEOUT_MS
        text_timeout = max(50, min(3000, text_timeout))
        # 预算真生效：文本层软预算与注册表预算统一取小者（§13.6 未做项 3）。
        # 只收紧 _text_probe 的层内 deadline；硬超时守卫（1500ms）仍在外面兜 COM 挂死。
        _bt = _budget_int(budgets, "L1t", 0, 50)
        if _bt:
            text_timeout = max(50, min(text_timeout, _bt))
            base["text_budget_ms"] = _bt
        # L0 先查：同窗口同名字刚验过身份的，直接回缓存（校验 <10ms），不必再跑文本层。
        # 2026-11-25 之前缓存只写在 UIA 精确路，文本路（DSH 最常用的那条）每次都重付 ~350ms。
        hitT = l0_lookup(win, name, cls_opt, opt.get("type"), nth_idx, False, why, degraded)
        if hitT:
            return _l0_receipt(hitT, base, tiers, nth_idx, t0, note="文本层查找")
        # 硬超时守卫：COM 挂死只死在子进程里，主进程最多等 1.5s（SPINE_TEXT_HARD_TIMEOUT=0 退回旧行为）
        tr = text_find_guarded(win, name, nth_idx or 0, timeout_ms=text_timeout,
                               hard_ms=(max(500, min(1500, text_timeout + 400)) if _dl_ms else None))
        tiers["text"] = tr.get("ms")
        if tr.get("ok"):
            # 关键：FindText 给的是「文档里第一个匹配的字形框」，不是控件框；Chromium 还可能返回
            # 文本对不上的 range（实测 find("插件") 的 range_text="个子"，矩形落在聊天正文）。
            # 所以字形框只当证据/消歧，点击框必须来自名字命中的控件；对不上就判 text_miss，不许按字形点。
            anc, adiag, aerr = _text_anchor(win, name, tr)
            if adiag.get("ms") is not None:
                tiers["text_anchor"] = adiag.get("ms")
            if not anc:
                why.append("L1t(text): 文本层有「%s」（整窗 %s 字、%s 个同名文本），但身份校验不过：%s"
                           % (name, tr.get("chars"), tr.get("text_matches"), aerr))
                degraded.append("text_miss")
                by = "auto"
            elif not _box_inside_window(anc["r"], win["rect"]):
                why.append("L1t(text): 控件框 %s 在窗口 %s 之外——跨窗口假阳性，拒绝"
                           % (anc["r"], win["rect"]))
                degraded.append("text_outside_window")
                by = "auto"
            else:
                rect = anc["r"]
                center = [rect[0] + rect[2] // 2, rect[1] + rect[3] // 2]
                glyph = adiag.get("glyph") or tr.get("rect")
                if adiag.get("strength") != "strong":
                    degraded.append("text_weak_anchor")
                ident = point_identity(center[0], center[1])
                bf = None
                if not opt.get("no_write"):
                    tname = (ident or {}).get("uia_name") or anc.get("n")
                    if tname:
                        bf = backfill_uia(tname, win, rect, center, dry,
                                          type_=(ident or {}).get("type") or anc.get("t"),
                                          cls=(ident or {}).get("class") or anc.get("c"))
                    else:
                        bf = {"action": "skip", "why": "命中控件没有名字，不回填（不把查的文本当控件名）"}
                # 进 L0：强锚（字形可信）或弱锚但「单个精确同名控件」都写缓存。
                # 弱锚的矩形来自名字命中的控件本身（不是字形框），命中时会用 ControlFromPoint
                # 再验一次身份，验不过就丢条目重查——所以写缓存不会把错坐标变成长效假知识。
                _strength = adiag.get("strength")
                _aname = (anc.get("n") or "").strip()
                if (_strength == "strong"
                        or (_strength == "weak" and adiag.get("exact_candidates") == 1
                            and _aname == (name or "").strip())):
                    # 2026-11-25（复核指出的一行 bug）：这里曾写 `nth_idx or 0`，无 --nth 时
                    # 把键写成 `…|0|0`，而 l0_lookup 用 `_l0_key` 把 None 映射成 `…|-1|0`，
                    # 两边键不同 → 文本路第二次永远查不到自己写的缓存。统一传 None。
                    _l0_put(win, name, cls_opt, opt.get("type"), nth_idx, False,
                            rect, center, "text",
                            ident={"name": _aname, "cls": anc.get("c") or "",
                                   "type": anc.get("t") or "",
                                   "pid": (ident or {}).get("pid")})
                return _json(dict(base, ok=True, source="text", tier="L1t", by="text",
                                  rect=rect, center=center, visible=True, enabled=True,
                                  glyph_rect=glyph, glyph_trusted=bool(tr.get("glyph_trusted")),
                                  range_text=tr.get("range_text"),
                                  anchor_rect=rect, anchor_name=anc.get("n"),
                                  anchor_type=anc.get("t"), anchor_class=anc.get("c"),
                                  anchor_how=adiag.get("how"),
                                  anchor_strength=adiag.get("strength"),
                                  anchor_candidates=adiag.get("candidates"),
                                  anchor_exact=adiag.get("exact_candidates"),
                                  text=name, text_chars=tr.get("chars"),
                                  text_matches=tr.get("text_matches"),
                                  text_node=tr.get("text_node"),
                                  ms=int((time.perf_counter() - t0) * 1000), tiers=tiers,
                                  nth=nth_idx or 0, uia_identity=ident, backfill=bf,
                                  why="L1t: 文本层有「%s」（整窗 %s 字、%s 个、文本节点 %s）；"
                                      "点击框取名字命中的控件 %s「%s」%s，校验=%s/%s"
                                      % (name, tr.get("chars"), tr.get("text_matches"),
                                         (tr.get("text_node") or {}).get("type"),
                                         anc.get("t"), _short(anc.get("n"), 40), rect,
                                         adiag.get("strength"), adiag.get("how")),
                                  next=(None if adiag.get("strength") == "strong"
                                        else "字形框不可信（range 文本=%r），这条是弱校验：只有单个精确同名控件"
                                             % tr.get("range_text"))), 0)
        else:
            why.append("L1t(text): %s" % (tr.get("err") or "没命中"))
            degraded.append("text_miss")
            by = "auto"

    # L0：目标缓存。只服务「按名字/class 精确查」；fuzzy 与模板路不参与（语义不同，缓不了）。
    # 命中不重跑 UIA，只做一次 ControlFromPoint 身份校验——这是「第二次 <50ms」的来源。
    if by in ("auto", "uia"):
        hit0 = l0_lookup(win, name, cls_opt, opt.get("type"), nth_idx, bool(opt.get("fuzzy")), why, degraded)
        if hit0:
            return _l0_receipt(hit0, base, tiers, nth_idx, t0)

    if by in ("auto", "uia"):
        # 预算真生效：默认 150ms 本身就是 L1 的表值下限；这里保证显式 --uia-timeout 给得更大时
        # 也不越过注册表预算（--nth/--fuzzy 的 3s 硬顶仍由 uia_find 自己兜，那是计数路，另算）。
        _b1 = _budget_int(budgets, "L1", 0, 50)
        if _b1:
            uia_budget = min(uia_budget, _b1)
        nodes, diag, perr = uia_find(win, name, opt.get("type"), opt.get("cls"),
                                     fuzzy=bool(opt.get("fuzzy")), budget_ms=uia_budget,
                                     nth=nth_idx if (nth_idx is not None and name) else None)
        tiers["uia"] = diag.get("ms")
        if perr:
            why.append("L1(uia): %s" % perr)
            if diag.get("timed_out"):
                degraded.append("uia_timeout")
        elif name:
            why.append("L1(uia): %d 个命中（%s，扫 %s 节点，候选 %s）"
                       % (len(nodes), diag.get("mode"), diag.get("nodes_scanned"),
                          diag.get("candidates_total")))
        axd = diag.get("ax") or {}
        if axd.get("verdict") == "blocked":
            degraded.append("uia_ax_blocked")
            why.append("L1ax: 该窗口是 Chromium 类（%s），只暴露 %s 个窗口级节点，没有把渲染层无障碍树交给 UIA"
                       "（试过 WM_GETOBJECT，UIA 监听标志=%s；热路径不注册事件监听，因为注册后同窗查询会阻塞约 60s）"
                       " → 只能应用侧开 AX，外部打不开"
                       % (axd.get("class"), axd.get("after"), axd.get("uia_listening")))
        else:
            why.append("L1(uia): 按 class=%s 命中 %d 个（%s）" % (cls_opt, len(nodes), diag.get("mode")))
        # 元素库借一条线索重试：库里有这个名字且记过 class → 用它按 class 唯一命中。
        # 这是「名字↔库」双向里的另一半：不是重新造 UIA，而是让旧知识省一次模糊搜。
        hint = lib_hint(name) if (not nodes and name) else None
        if hint and (hint.get("class") or "").strip():
            n2, d2, e2 = uia_find(win, None, None, hint["class"].strip(), budget_ms=uia_budget)
            if n2 and len(n2) == 1:
                # 2026-11-28：class 借线索只在「命中的不是容器」时才采信。
                # 桌面「此电脑」就这样被坑过：元素库记的 class=SysListView32，按 class
                # 唯一命中拿到的是整张桌面列表 [0,0,2560,1440]（面积≈整窗），
                # 回执却 ok:true —— 真点会点到屏幕正中，最坏的一种错。
                _r0 = n2[0].get("r") or n2[0].get("rect") or [0, 0, 0, 0]
                _wr = win.get("rect") or [0, 0, 0, 0]
                _a0 = max(0, int(_r0[2])) * max(0, int(_r0[3]))
                _aw = max(1, int(_wr[2])) * max(1, int(_wr[3]))
                _cover = (_a0 / float(_aw)) if _aw else 0.0
                if _cover >= 0.85:
                    why.append("L1(uia): 元素库记的 class=%s 只命中一个容器（[%d,%d,%d,%d]，%.0f%% 窗口面积）"
                               "，不是目标本身——这条线索不用，继续用名字找"
                               % (hint.get("class"), _r0[0], _r0[1], _r0[2], _r0[3], _cover * 100))
                    base["lib_hint_rejected"] = {"class": hint.get("class"), "rect": list(_r0),
                                                 "cover": round(_cover, 3), "why": "命中是容器"}
                else:
                    # 2026-11-28.47：class 唯一命中但名字不一样，不能当目标（干净会话里
                    # find --name 不保存 拿到的是「保存(S)」，这种误命中比 0 命中危险）。
                    _nm = str(n2[0].get("name") or "").strip()
                    _w0 = str(name or "").strip()
                    if _w0 and _nm and _w0 not in _nm and _nm not in _w0:
                        why.append("L1(uia): class=%s 唯一命中叫「%s」，和目标「%s」不是一个——这条线索不用"
                                   % (hint.get("class"), _nm, _w0))
                        base["lib_hint_rejected"] = {"class": hint.get("class"), "name": _nm,
                                                     "why": "名字不同（name_mismatch）", "rect": list(_r0)}
                        n2 = []
                    else:
                        nodes, diag = n2, d2
                        tiers["uia"] = int(tiers.get("uia") or 0) + int(d2.get("ms") or 0)
                        base["lib_hint"] = {"class": hint.get("class"), "tag": hint.get("tag"),
                                            "from": "元素库.py"}
                        why.append("L1(uia): 名字没命中，按元素库记的 class=%s 唯一命中（名字一致）" % hint.get("class"))
        # 第二引擎：helper 0 命中时问 python 客户端（Medium IL 能看到 explorer 虚拟化列表里的单元格，
        # helper 的 FromHandle 子树看不到——t3 #2）。代价 ~0.4–1.5s，只在 miss 时付。
        ax_blocked = ((diag.get("ax") or {}).get("verdict") == "blocked")
        # Chromium 类窗口 helper 都打不开渲染层树，python 客户端在 Low IL 下对 GetChildren 单次就会阻塞
        # 60s（实测），所以这种情况下不问第二引擎——问了也 0 命中，只白等一分钟。
        if not nodes and name and not ax_blocked and os.environ.get("SPINE_TARGET_PY_UIA", "1") != "0":
            net_scanned = diag.get("nodes_scanned")
            # 预算真生效：第二引擎只花 L1 预算里剩下的那部分（helper 已花掉的要扣），最少 200ms。
            _b1 = _budget_int(budgets, "L1", 0, 50)
            _py_budget = 1500
            if _b1:
                _py_budget = int(max(200, min(1500, _b1 - int(tiers.get("uia") or 0))))
            p2, pd2, pe2 = py_uia_find_guarded(win, name, opt.get("type"), opt.get("cls"),
                                               budget_ms=_py_budget,
                                               hard_ms=(max(300, min(1500, _dl_left() - 500))
                                                        if _dl_ms else None))
            tiers["uia_py"] = pd2.get("ms")
            # t6：回执里能看出这一层走的是硬超时还是正常路径（子进程/内联/超时被杀）
            base["uia_py_guard"] = {"mode": pd2.get("guard") or "inline",
                                    "hard_ms": pd2.get("hard_ms"),
                                    "wall_ms": pd2.get("wall_ms"),
                                    "result": ("timeout" if pd2.get("kind") == "hard_timeout"
                                               else ("error" if pd2.get("kind") else "ok"))}
            if p2:
                nodes, diag = p2, pd2
                degraded.append("uia_helper_miss")
                why.append("L1b(py-uia): helper 0 命中（扫 %s 节点），python 客户端精确命中 %d 个（%sms）"
                           % (net_scanned, len(p2), pd2.get("ms")))
            elif pe2:
                why.append("L1b(py-uia): %s" % pe2)
            else:
                why.append("L1b(py-uia): 也 0 命中（%sms，候选 0）" % pd2.get("ms"))
        if nodes:
            cand = _sort_reading(nodes) if len(nodes) > 1 else list(nodes)
            total = diag.get("candidates_total")
            if nth_idx is not None:
                if total is not None and nth_idx >= total:
                    return _json(dict(base, ok=False, source="uia", tier="L1", engine=diag.get("engine"),
                                      ms=int((time.perf_counter() - t0) * 1000), tiers=tiers,
                                      nth=nth_idx, **_scan_fields(diag),
                                      why="同名 %d 个，--nth %d 越界（候选总数是数出来的）" % (total, nth_idx),
                                      candidates=[_cand_brief(x) for x in cand[:8]],
                                      next="给 --nth 0..%d 或 --type 消歧" % (total - 1)), 1)
                if nth_idx >= len(cand):
                    return _json(dict(base, ok=False, source="uia", tier="L1", engine=diag.get("engine"),
                                      ms=int((time.perf_counter() - t0) * 1000), tiers=tiers,
                                      nth=nth_idx, **_scan_fields(diag),
                                      why="--nth %d 超出已返回的 %d 个候选（候选总数 %s，%s）"
                                          % (nth_idx, len(cand), "数不出来" if total is None else total,
                                             "扫描触到节点上限，没数全" if diag.get("truncated") else "扫描已完成"),
                                      candidates=[_cand_brief(x) for x in cand[:8]],
                                      next="减小 --nth 或加 --type 缩小同名集合"), 1)
                nodes = [cand[nth_idx]]
            elif len(nodes) > 1:
                # 自动挑选（2026-11-29）：排第一的是可点的交互控件，且候选里只有它是交互控件、
                # 或者它比第二名大三倍以上，就直接用它——别把「N 个同名」原样交回。
                # 这是「失败自己换招」的第一招：没消歧时自己挑最可能点中的那个。
                _c0 = cand[0]
                _r0 = _c0.get("r") or [0, 0, 0, 0]
                _a0 = _r0[2] * _r0[3]
                _a1 = 0
                for _cx in cand[1:]:
                    _rx = _cx.get("r") or [0, 0, 0, 0]
                    _a1 = max(_a1, _rx[2] * _rx[3])
                _inter = [x for x in cand
                          if x.get("t") in _INTERACTIVE_TYPES and (x.get("r") or [0, 0, 0, 0])[2] > 0]
                if _c0.get("t") in _INTERACTIVE_TYPES and _a0 > 0 and (
                        len(_inter) == 1 or _a0 >= max(1, _a1) * 3):
                    why.append("同名 %d 个（%s），自动挑第 1 个：%s %d×%d%s"
                               % (len(cand), diag.get("mode"), _c0.get("t"), _r0[2], _r0[3],
                                  "（唯一可点）" if len(_inter) == 1 else "（比第二名大 3 倍以上）"))
                    base["auto_picked"] = {"name": _short(_c0.get("n")), "type": _c0.get("t"),
                                           "rect": _r0[:],
                                           "rule": "only_interactive" if len(_inter) == 1 else "area_3x",
                                           "others": [_cand_brief(x) for x in cand[1:8]]}
                    nodes = [_c0]
                else:
                    # 2026-11-30：给 top-1 + 理由，但默认还是不动手（她定的：同名默认不点）。
                    _pwhy = []
                    _pwhy.append("第 1 个是 %s %d×%d" % (_c0.get("t"), _r0[2], _r0[3]))
                    _pwhy.append("可点控件有 %d 个" % len(_inter))
                    if _a1 > 0:
                        _pwhy.append("最大候选 %d×%d" % (
                            max((x.get("r") or [0, 0, 0, 0])[2] for x in cand[1:]),
                            max((x.get("r") or [0, 0, 0, 0])[3] for x in cand[1:])))
                    _pick = {"index": 0, "name": _short(_c0.get("n")), "type": _c0.get("t"),
                             "rect": _r0[:], "why": "；".join(_pwhy), "auto": False,
                             "next": "确认是它：加 --nth 0，或 --pick auto 让它自己挑"}
                    if str(opt.get("pick") or "").lower() == "auto":
                        base["auto_picked"] = {"name": _short(_c0.get("n")), "type": _c0.get("t"),
                                               "rect": _r0[:], "rule": "pick_auto_forced",
                                               "why": "；".join(_pwhy),
                                               "others": [_cand_brief(x) for x in cand[1:8]]}
                        why.append("同名 %d 个（%s），--pick auto 取第 1 个（%s）"
                                   % (len(cand), diag.get("mode"), "；".join(_pwhy)))
                        nodes = [_c0]
                    else:
                        return _json(dict(base, ok=False, source="uia", tier="L1", engine=diag.get("engine"),
                                          ms=int((time.perf_counter() - t0) * 1000), tiers=tiers,
                                          nth=None, **_scan_fields(diag),
                                          why="同名 %d 个（%s），不猜" % (len(nodes), diag.get("mode")),
                                          candidates=[_cand_brief(x) for x in cand[:8]],
                                          pick=_pick,
                                          next="加 --type 或 --nth 0 消歧"), 1)
            n = nodes[0]
            r = _node_receipt(n)
            hint_all = lib_hint(name) if name else None
            bf = None if opt.get("no_write") else backfill_uia(n.get("n"), win, r["rect"], r["center"], dry,
                                                               type_=n.get("t"), cls=n.get("c"))
            if r["rect"][2] <= 0 or r["rect"][3] <= 0:
                return _json(dict(base, ok=False, source="uia", tier="L1", engine=diag.get("engine"),
                                  ms=int((time.perf_counter() - t0) * 1000), tiers=tiers,
                                  nth=nth_idx, **_scan_fields(diag),
                                  why="L1: 命中「%s」但 rect 为零（不可见/不可点）" % n.get("n"),
                                  candidates=[_cand_brief(n)], backfill=bf, next="窗口最小化或被遮挡，先恢复再找"), 1)
            # 命中即进 L0：下次同窗口同名字直接走缓存校验，省一次 UIA 搜索。
            _l0_put(win, name, cls_opt, opt.get("type"), nth_idx, bool(opt.get("fuzzy")),
                    r["rect"], r["center"], "uia",
                    ident={"name": n.get("n") or "", "cls": n.get("c") or "", "type": n.get("t") or ""})
            return _json(dict(base, ok=True, source="uia", tier="L1", engine=diag.get("engine"), **r,
                              ms=int((time.perf_counter() - t0) * 1000), tiers=tiers,
                              nth=nth_idx, **_scan_fields(diag),
                              candidates=len(nodes), why="; ".join(why),
                              tpl_hint=(hint_all or {}).get("template"),
                              next=None if r["visible"] else "控件 UIA 标为 offscreen，点前先滚动/恢复窗口",
                              uia_identity={"uia_name": _short(n.get("n")), "type": n.get("t"), "class": n.get("c")},
                              backfill=bf), 0)

        # L2：Win32 子窗口（预算真生效：枚举到点就停，返回已枚举到的部分）
        t2 = time.perf_counter()
        _b2 = _budget_int(budgets, "L2", 0, 10)
        rows = win32_children(win["hwnd"], budget_ms=_b2 or None)
        w2 = _win32_match(rows, name, opt.get("cls"))
        tiers["win32"] = int((time.perf_counter() - t2) * 1000)
        if len(w2) == 1:
            n = w2[0]
            l, t, w, h = n["r"]
            r2 = {"rect": [l, t, w, h], "center": [l + w // 2, t + h // 2], "visible": True,
                  "enabled": bool(n["en"]), "class": n["c"], "uia_name": n["n"] or None, "type": "hwnd"}
            bf = None if opt.get("no_write") else backfill_uia(n["n"], win, r2["rect"], r2["center"], dry,
                                                               cls=n["c"])
            _l0_put(win, name, cls_opt, opt.get("type"), nth_idx, bool(opt.get("fuzzy")),
                    r2["rect"], r2["center"], "win32",
                    ident={"name": n["n"] or "", "cls": n["c"] or "", "type": ""})
            return _json(dict(base, ok=True, source="win32", tier="L2", **r2,
                              ms=int((time.perf_counter() - t0) * 1000), tiers=tiers, candidates=1,
                              why="L1 没有同名 UIA 控件；L2 用 Win32 子窗口 class/text 唯一命中（hwnd=%s，%d 个子窗里）"
                                  % (n["hwnd"], len(rows)), backfill=bf, next=None), 0)
        if len(w2) > 1:
            why.append("L2(win32): %d 个候选（class/text 同时命中），不猜" % len(w2))

        # L2b：标题栏动作名（Win11 记事本这类 UIA 不给按钮的窗口）
        act = ACTIONS.get(name.lower()) or ACTIONS.get(name)
        if act:
            return _json(dict(base, ok=True, source="win32", tier="L2", action=act, clickable=False,
                              rect=win["rect"], center=None,
                              ms=int((time.perf_counter() - t0) * 1000), tiers=tiers, candidates=1,
                              why="UIA 树里没有「%s」按钮（Win11 已知缺口）；Win32 动作 %s 可执行，但不存在按钮坐标"
                                  % (name, act),
                              next="用 语义.py click --window \"%s\" --name %s 走 Win32 兜底" % (win["title"], name)), 0)
        why.append("L1/L2: 元素库/树里没找到「%s」" % name)
        if by == "uia":
            return _json(dict(base, ok=False, source="uia", tier="L1",
                              ms=int((time.perf_counter() - t0) * 1000), tiers=tiers,
                              why="；".join(why), next="改用 --by auto 让视觉兜底，或 --fuzzy 放宽名字"), 1)

    # L3：视觉（预算真生效：L3 预算 + 启动宽限当子进程硬超时；120s 只留给没登记预算的窗口）
    if os.path.exists(STOPF):
        return _json(dict(base, ok=False, source=None, tier=None, ms=0, why="STOP 文件存在", next="先清 STOP"), 3)
    _b3 = _budget_int(budgets, "L3", 0, 100)
    _v_timeout = 120000
    if _b3:
        _v_timeout = _b3 + BUDGET_LAUNCH_MS
        base["vision_budget_ms"] = _b3
    v, verr, vms = vision_find(name, win["title"], timeout_ms=_v_timeout)
    tiers["vision"] = vms
    if v and v.get("ok") and v.get("box"):
        box = [int(x) for x in v["box"]]
        center = [box[0] + box[2] // 2, box[1] + box[3] // 2]
        if not _box_inside_window(box, win["rect"]):
            return _json(dict(base, ok=False, source="template", tier="L3", rect=box, center=center,
                              ms=int((time.perf_counter() - t0) * 1000), tiers=tiers, score=v.get("score"),
                              why="L3: 模板 %s 分 %.2f 但命中框中心 (cx=%d,cy=%d) 在窗口 %s 之外——跨窗口假阳性，拒绝"
                                  % (os.path.basename(v.get("tpl") or ""), float(v.get("score") or 0),
                                     center[0], center[1], win["rect"]),
                              next="先切到该窗口并确认它没被别的窗口盖住/移动；模板可能是在旧尺寸下学的"), 1)
        ident = point_identity(center[0], center[1])
        bf = None if opt.get("no_write") else backfill_vision(name, win, v.get("tpl"), box, center,
                                                              v.get("score"), ident, dry)
        return _json(dict(base, ok=True, source="template", tier="L3", rect=box, center=center,
                          ms=int((time.perf_counter() - t0) * 1000), tiers=tiers, candidates=1,
                          score=v.get("score"), tpl=os.path.basename(v.get("tpl") or ""),
                          tag=v.get("tag"), warn=v.get("warn"), uia_identity=ident, backfill=bf,
                          why="L3: 模板 %s 分 %.2f%s" % (os.path.basename(v.get("tpl") or ""),
                                                         float(v.get("score") or 0),
                                                         "；" + str(v.get("warn")) if v.get("warn") else ""),
                          next=None if ident else "落点没有 UIA 身份，名字没法回填"), 0)
    vwhy = "L3: %s" % ((v or {}).get("why") or verr or "模板没匹配上")
    if v and v.get("best_score") is not None:
        vwhy += "（最高分 %.2f < 0.80）" % float(v["best_score"])
    why.append(vwhy)
    return _json(dict(base, ok=False, source=None, tier=None,
                      ms=int((time.perf_counter() - t0) * 1000), tiers=tiers, why="；".join(why),
                      next="先 learn 一次该界面模板；或确认窗口在前台、没被遮挡"), 1)


def cmd_windows(opt):
    wins = enum_windows()
    spec = opt.get("window")
    if spec:
        wins = [w for w in wins if str(spec).lower() in (w["title"] or "").lower()]
    wins = wins[:40]
    if opt.get("deep"):
        for w in wins:
            j, err = _HELP.call("tree --hwnd %d --max 1200" % w["hwnd"])
            if j is None:
                w["uia"] = {"err": err}
            else:
                nodes = j.get("nodes") or []
                w["uia"] = {"nodes": len(nodes),
                            "named": len([n for n in nodes if (n.get("n") or "").strip()]),
                            "buttons": len([n for n in nodes if (n.get("t") or "") == "Button"])}
    return _json({"ok": True, "count": len(wins), "windows": wins}, 0)


def cmd_probe(opt):
    win, werr = pick_window(opt.get("window"))
    if not win:
        return _json({"ok": False, "why": werr}, 1)
    out = {"ok": True, "window": win["title"], "hwnd": win["hwnd"], "cls": win["cls"], "rect": win["rect"]}
    j, err = _HELP.call("tree --hwnd %d --max 1200" % win["hwnd"], timeout=10)
    if j is None:
        out["uia"] = {"err": err}
    else:
        nodes = j.get("nodes") or []
        named = [n for n in nodes if (n.get("n") or "").strip()]
        out["uia"] = {"nodes": len(nodes), "named": len(named),
                      "buttons": len([n for n in nodes if (n.get("t") or "") == "Button"]),
                      "ms": j.get("ms"), "sample": [_cand_brief(n) for n in named[:12]]}
    out["win32_children"] = len(win32_children(win["hwnd"]))
    return _json(out, 0)


def cmd_point(opt):
    if opt.get("x") is None or opt.get("y") is None:
        return _json({"ok": False, "why": "point 需要 --x 与 --y"}, 2)
    ident = point_identity(int(opt["x"]), int(opt["y"]))
    if not ident:
        return _json({"ok": False, "why": "落点没有 UIA 身份"}, 1)
    return _json(dict(ok=True, x=int(opt["x"]), y=int(opt["y"]), **ident), 0)


def cmd_batch(opt):
    """stdin 每行一个名字 → 逐行 JSON，用来量热路径 p50（helper 只起一次）"""
    win, werr = pick_window(opt.get("window"))
    if not win:
        return _json({"ok": False, "why": werr}, 1)
    names = [ln.strip() for ln in sys.stdin if ln.strip()]
    t_all = time.perf_counter()
    for nm in names:
        o = dict(opt)
        o["name"] = nm
        o["no_write"] = True
        t = time.perf_counter()
        nodes, diag, perr = uia_find(win, nm, o.get("type"), o.get("cls"))
        print(json.dumps({"name": nm, "ok": not perr and bool(nodes), "hits": len(nodes),
                          "mode": diag.get("mode"), "seen": diag.get("nodes_seen"),
                          "ms": int((time.perf_counter() - t) * 1000), "err": perr}, ensure_ascii=False))
    print(json.dumps({"ok": True, "batch_ms": int((time.perf_counter() - t_all) * 1000),
                      "n": len(names), "spawn_ms": _HELP.spawn_ms}, ensure_ascii=False))
    return 0


def cmd_webclick(opt):
    name = (opt.get("name") or "").strip()
    sel = (opt.get("selector") or "").strip()
    if not name and not sel:
        return _json({"ok": False, "why": "webclick 需要 --name 或 --selector"}, 2)
    win, werr = pick_window(opt.get("window"))
    if not win:
        return _json({"ok": False, "why": "窗口没定位到：" + str(werr)}, 1)
    if sel:
        r = web_click_selector(win, sel, dry=bool(opt.get("dry")))
        return _json(r, 0 if r.get("ok") else 1)
    try:
        nth = int(opt.get("nth") or 0)
    except Exception:
        return _json({"ok": False, "why": "nth 不是整数"}, 2)
    r = web_click(win, name, nth, dry=bool(opt.get("dry")), fuzzy=bool(opt.get("fuzzy")))
    return _json(r, 0 if r.get("ok") else 1)


def _parse(argv):
    opt = {"cmd": None}
    i = 0
    while i < len(argv):
        a = argv[i]
        if not a.startswith("-"):
            if opt["cmd"] is None:
                opt["cmd"] = a
            i += 1
            continue
        k = a.lstrip("-").replace("-", "_")
        if k in ("dry", "no_write", "json", "fuzzy", "deep"):
            opt[k] = True
            i += 1
            continue
        if i + 1 < len(argv):
            opt[k] = argv[i + 1]
            i += 2
            continue
        opt[k] = True
        i += 1
    return opt


def main(argv):
    if len(argv) < 2:
        print((__doc__ or "").strip())
        return 2
    opt = _parse(argv[1:])
    if argv[1].startswith("-"):
        opt["cmd"] = "resolve"
    cmd = opt.get("cmd") or "resolve"
    # 解析器 v0（2026-11-26）：默认关闭，只有 SPINE_RESOLVER=1 时 resolve 才走新链路；
    # resolve0 是独立入口（不受开关影响，专给 dry 采样用）。v0 起不来时旧链照跑，不阻断。
    if cmd == "resolve0" or (cmd == "resolve" and str(os.environ.get("SPINE_RESOLVER", "0")).strip().lower()
                             in ("1", "on", "true", "yes")):
        try:
            import 解析器v0
            return 解析器v0.main(argv[1:], mod=sys.modules[__name__])
        except Exception as _e:
            if cmd == "resolve0":
                return _json({"ok": False, "why": "解析器v0 起不来：%s: %s" % (type(_e).__name__, _e),
                              "next": "python 目标.py resolve --by text --name <片段>（旧链）"}, 1)
    if cmd == "resolve":
        return resolve(opt)
    if cmd == "windows":
        return cmd_windows(opt)
    if cmd == "probe":
        return cmd_probe(opt)
    if cmd == "point":
        return cmd_point(opt)
    if cmd == "batch":
        return cmd_batch(opt)
    if cmd == "webclick":
        return cmd_webclick(opt)
    return _json({"ok": False, "why": "未知命令：%s" % cmd, "next": "resolve|windows|probe|point|batch|webclick"}, 2)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
