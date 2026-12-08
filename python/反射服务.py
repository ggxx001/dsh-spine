# 反射服务.py —— 本机常驻，执行器只读 界面.json（world），不再每套界面写死坐标。
# 用法：pythonw 反射服务.py   默认 127.0.0.1:8811
# 路由：GET /status /interfaces /health /epoch /tasks /task/<id>   POST /run /input /perceive /icons /locate /locate2
# 2026-11-25 t30 多会话协作（改前备份 *.bak-before-ownerlock-20261125）：
#   窗口归属表 脊髓归属.json（谁的窗口谁在用）；POST /claim /release；POST /task 提交即返回 + GET /task/<id> 取结果
#   单 worker 串行跑，执行前自动 claim 目标窗口、执行后释放；别的 owner 占着 -> 409 / 任务 failed 并带剩余秒数
# 2026-11-24 运行期加固（改前备份：*.bak-before-harden-20261124）：
#   ① 单 worker 串行化：会动手/会用手的 POST 全进一个队列，一个 worker 逐个跑；日志写 SER 排队/开始/完成
#      全局单调 epoch：每个改状态的活干完 +1，GET /epoch 可读；手眼.py 点击前后对比 epoch，变了就判「环境已变」
#   ② STOP 前置检查：/input /run 在入队时和真正 spawn 前各查一次 STOP，命中直接返回 {"stopped": true}，不动鼠标
#   ③ 启动生成随机 token → SPINE_DIR/spine-token.txt；/input 和 /run 在 SPINE_AUTH=on 时强制
#      Authorization: Bearer <token>（默认 auto：生成+上报但先不拦，等插件改了、DSH 重启过一次再切 on）
#      兼容旧 服务token.txt（X-Spine-Token 头也认）；SPINE_AUTH=off 可整体关掉校验（逃生开关）
#      所有响应带 X-Spine-Version / X-Spine-Epoch / X-Spine-Pid 头
import hashlib, hmac, io, itertools, json, os, queue, secrets, socket, subprocess, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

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

BASE = os.environ.get("SPINE_BASE") or r"D:\嘎嘎大鱼"
HERE = os.environ.get("SPINE_HOME") or os.path.join(BASE, "工具", "界面反射")
TABLE = os.path.join(HERE, "界面.json")
LOG = os.path.join(HERE, "反射日志.txt")
DATA = os.path.join(BASE, "训练", "ui-detect", "实验数据.jsonl")
# 子进程是 python 时，强制它用 UTF-8 输出（否则管道下默认 GBK，中文会乱码）
CHILD_ENV = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
PORT = int(os.environ.get("REFLEX_PORT", "8811"))
PWSH = os.environ.get("SPINE_PWSH") or r"C:\Program Files\PowerShell\7\pwsh.exe"

# ==== 加固②③用到的路径/开关 ====
# SPINE_DIR：token、epoch 快照、STOP 的落地目录。没有这个环境变量时就是本目录（旧行为不变）
SPINE_DIR = os.environ.get("SPINE_DIR") or HERE
os.environ["SPINE_IN_SERVICE"]="1"  # 2026-11-28.43：子步骤据此跳过会回调服务的动作（单 worker 会自锁）
STOPF = os.path.join(SPINE_DIR, "STOP")
STOPF_ALT = os.path.join(HERE, "STOP")            # 动作_本地.py 的 STOPF 永远在本目录，两个都认
TOKEN_FILE = os.path.join(SPINE_DIR, "spine-token.txt")
TOKEN_META = os.path.join(SPINE_DIR, "spine-token.json")
LEGACY_TOKEN_FILE = os.path.join(HERE, "服务token.txt")
# AUTH_MODE：auto（默认）/ on / off
#   auto —— token 照样生成、/health 照样带版本头，但**不拦**请求。理由：DSH 插件 dsh-spine-console 的
#           Host 代理只转发 content-type，不带 Authorization；本轮不改插件、不重启 DSH 的话，
#           一上来就 on 会让 reflex_status/reflex_run 直接 401。
#           → 插件 index.js 的 call() 已在 2026-11-24 改成带 Bearer（由 lead 手工补，engineer 那版没落盘）；
#             DSH 重启加载新插件后，把 spine-auth.txt 写成 on（或设 SPINE_AUTH=on）才真正强制校验。
#   on  —— 强制 Authorization: Bearer <token>（token 在 SPINE_DIR/spine-token.txt），不通过 401
#   off —— 谁都不拦（逃生开关，调试用）
# 取值顺序：环境变量 SPINE_AUTH > SPINE_DIR/spine-auth.txt > auto。
# 为什么多一个文件：反射服务-重启.ps1 用 WMI Win32_Process.Create 起进程，不继承调用方环境变量，
# 所以「改脚本里的 $env:」不会生效；落文件才可靠（看门.ps1 / 她手动重启 / 自愈都能读到）。
def _auth_setting():
    v = (os.environ.get("SPINE_AUTH") or "").strip().lower()
    if v:
        return v
    try:
        with open(os.path.join(SPINE_DIR, "spine-auth.txt"), "r", encoding="utf-8") as f:
            return (f.read().strip().lower() or "auto")
    except Exception:
        return "auto"


_AUTH_CACHE = {"t": 0.0, "v": "auto", "p": ""}


def auth_mode():
    """每次请求现读 spine-auth.txt（2 秒缓存）：切 on/off 不用重启服务。

    环境变量 SPINE_AUTH 仍在则优先（一次性进程/调试用），否则看文件。
    """
    env = (os.environ.get("SPINE_AUTH") or "").strip().lower()
    if env:
        return env
    p = os.path.join(SPINE_DIR, "spine-auth.txt")
    now = time.time()
    if now - _AUTH_CACHE["t"] < 2.0 and _AUTH_CACHE["p"] == p:
        return _AUTH_CACHE["v"]
    v = _auth_setting()
    _AUTH_CACHE.update({"t": now, "v": v, "p": p})
    return v


AUTH_MODE = _auth_setting()   # 仅启动日志/兼容旧引用；判定一律走 auth_mode()
MOVING = ("click", "rclick", "dbl", "drag", "hover", "move", "scroll", "key", "type")
TOKEN = ""          # main() 里生成
T_START = time.time()


def _read_version():
    for p in (os.path.join(SPINE_DIR, "VERSION"), os.path.join(HERE, "VERSION")):
        try:
            v = open(p, encoding="utf-8").read().strip()
            if v:
                return v
        except Exception:
            pass
    return "0"


VERSION = _read_version()


def _stop_exists():
    return os.path.exists(STOPF) or os.path.exists(STOPF_ALT)


def _legacy_token():
    try:
        return open(LEGACY_TOKEN_FILE, encoding="utf-8").read().strip()
    except Exception:
        return ""


def _token_ok(headers):
    """Authorization: Bearer <token> 为准；X-Spine-Token 头和旧 服务token.txt 也认（兼容老脚本）"""
    if auth_mode() in ("off", "auto"):
        return True   # 见上面 AUTH_MODE 注释：auto = 只是准备着，不拦
    got = (headers.get("Authorization") or "").strip()
    if got[:7].lower() == "bearer ":
        got = got[7:].strip()
    if not got:
        got = (headers.get("X-Spine-Token") or "").strip()
    if not got:
        return False
    for want in (TOKEN, _legacy_token()):
        if want and hmac.compare_digest(got, want):
            return True
    return False


def _token_ok_str(got):
    """8814 长连接用：直接比对 token 字符串（与 _token_ok 同一套 TOKEN/_legacy_token/auth_mode 判定）。
    auth=auto 时不拦（和 HTTP 一致），auth=on 时才真正 401。"""
    if auth_mode() in ("off", "auto"):
        return True
    got = str(got or "").strip()
    if not got:
        return False
    for want in (TOKEN, _legacy_token()):
        if want and hmac.compare_digest(got, want):
            return True
    return False



# ==== t30：窗口归属表（谁的窗口谁在用）====
# 为什么单独一张表：单 worker 队列只保证「不并发」，不能保证 «B 不去点 A 正在看的窗口»。
# 文件：工具\界面反射\脊髓归属.json
#   {"windows": {"<hwnd>": {"owner": "<会话名>", "task": "<任务号>", "at": <epoch秒>, "ttl": 180, "pid": <int>}}}
# 容错：半写坏/空文件一律当空表（宁放行不崩）；写入走 tmp + os.replace 原子替换。
OWNF = os.path.join(HERE, "脊髓归属.json")
OWN_TTL = 120          # t30：默认 120s（她 2026-11-24 定：越方便越好，动作自动续期）
# t31（剪辑师实测 P4）：死条目阈值按条目自己的 ttl 算——max(ttl*2, 300)s。
# 原来固定 3600s 太宽：文件里留着一堆早就不算数的条目，/tasks 的 total 和 live 对不上。
def _own_dead_keep(e):
    try:
        return max(float((e or {}).get("ttl") or OWN_TTL) * 2.0, 300.0)
    except Exception:
        return 300.0
_OWN_LOCK = threading.RLock()


def _own_load():
    try:
        with open(OWNF, encoding="utf-8") as f:
            d = json.load(f)
        w = d.get("windows") if isinstance(d, dict) else None
        if not isinstance(w, dict):
            return {"windows": {}}
        now = time.time()
        keep, dead = {}, 0
        for k, v in w.items():
            if not isinstance(v, dict):
                continue
            try:
                if now - float(v.get("at") or 0) > _own_dead_keep(v):
                    dead += 1
                    continue
            except Exception:
                dead += 1
                continue
            keep[str(k)] = v
        if dead:
            try:
                _own_save({"windows": keep})
                log("归属表清理死条目 %d 条（按条目 ttl：max(ttl*2,300)s）" % dead)
            except Exception:
                pass
        return {"windows": keep}
    except Exception:
        return {"windows": {}}


def _own_save(t):
    try:
        tmp = OWNF + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(t, f, ensure_ascii=False, indent=1)
        os.replace(tmp, OWNF)
    except Exception as e:
        log("归属表写盘失败：" + str(e))


def _own_live(e, now=None):
    """归属是否还活着：now - at <= ttl；过期=空闲，谁都能抢"""
    if not isinstance(e, dict) or not e.get("owner"):
        return False
    now = time.time() if now is None else now
    try:
        return (now - float(e.get("at") or 0)) <= float(e.get("ttl") or OWN_TTL)
    except Exception:
        return False


def _own_claim(owner, hwnd, task="", ttl=OWN_TTL):
    """成功 -> (True, entry)；被别人占着 -> (False, {code:owner_busy, owner, remaining_s})"""
    hwnd = int(hwnd)
    now = time.time()
    with _OWN_LOCK:
        t = _own_load()
        e = t["windows"].get(str(hwnd))
        was_live = _own_live(e, now)
        if was_live and str(e.get("owner")) != owner:
            remain = max(0, int(float(e.get("ttl") or OWN_TTL) - (now - float(e.get("at") or 0))))
            return False, {"ok": False, "code": "owner_busy", "hwnd": hwnd, "owner": e.get("owner"),
                           "task": e.get("task", ""), "remaining_s": remain,
                           "why": "窗口被 %s 占用（剩 %ds）；要排队请用 POST /task"
                                  % (e.get("owner"), remain)}
        t["windows"][str(hwnd)] = {"owner": owner, "task": task, "at": now,
                                   "ttl": int(ttl), "pid": os.getpid()}
        _own_save(t)
        return True, {"ok": True, "hwnd": hwnd, "owner": owner, "task": task, "ttl": int(ttl),
                      "refreshed": bool(was_live and str(e.get("owner")) == owner), "at": now}


def _own_release(hwnd=None, owner=None):
    with _OWN_LOCK:
        t = _own_load()
        n = 0
        for k, e in list(t["windows"].items()):
            if hwnd is not None and str(int(hwnd)) != k:
                continue
            if owner and str(e.get("owner")) != owner:
                continue
            t["windows"].pop(k, None)
            n += 1
        if n:
            _own_save(t)
        return n


def _own_stats(windows=None):
    """t31（P4）：total=归属文件里（清完尸体后）的条目数，live=其中没过期的。
    传 windows 进来就按同一份快照算，避免「读两次文件、中间被 release 掉」导致 total/live 互相矛盾。"""
    w = _own_load()["windows"] if windows is None else windows
    now = time.time()
    live = {k: e for k, e in w.items() if _own_live(e, now)}
    return {"total": len(w), "live": len(live), "file": OWNF,
            "owners": sorted({str(e.get("owner")) for e in live.values()})}


def _fg_hwnd():
    """前台窗口 hwnd；拿不到返回 0"""
    try:
        import ctypes
        return int(ctypes.windll.user32.GetForegroundWindow() or 0)
    except Exception:
        return 0


def _win_title(hwnd):
    try:
        import ctypes
        u = ctypes.windll.user32
        n = u.GetWindowTextLengthW(int(hwnd))
        if not n:
            return ""
        b = ctypes.create_unicode_buffer(n + 1)
        u.GetWindowTextW(int(hwnd), b, n + 1)
        return b.value
    except Exception:
        return ""


def _find_hwnd(title):
    """按标题片段找第一个可见窗口（包含匹配），找不到返回 0"""
    try:
        import ctypes
        u = ctypes.windll.user32
        want = str(title or "").lower().strip()
        if not want:
            return 0
        hit = {"h": 0}
        EP = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        def cb(h, l):
            try:
                if u.IsWindowVisible(h):
                    n = u.GetWindowTextLengthW(h)
                    if n:
                        b = ctypes.create_unicode_buffer(n + 1)
                        u.GetWindowTextW(h, b, n + 1)
                        if want in b.value.lower():
                            hit["h"] = int(h)
                            return False
            except Exception:
                pass
            return True
        u.EnumWindows(EP(cb), 0)
        return hit["h"]
    except Exception:
        return 0


# ==== t30：任务队列（提交即返回，单 worker 串行跑）====
TASKS = {}
_TASK_LOCK = threading.Lock()
TASK_KEEP_S = 3600


def _task_snap(rec):
    return {k: rec.get(k) for k in ("task_id", "owner", "verb", "window", "status", "at", "ms", "epoch", "error")}


def _task_set(tid, status, **kw):
    with _TASK_LOCK:
        rec = TASKS.get(tid)
        if not rec:
            return
        ev = rec.get("ev")
        rec["status"] = status
        rec.update(kw)
        if ev:
            ev.set()


_SPINE = {"mod": None, "why": ""}


def _spine_mod():
    """脊髓统.py 当模块常驻：/task 默认在服务进程内跑动词，省掉每条任务 150–440ms 的 python 启动。
    失败/超时/异常一律回退子进程（SPINE_INPROC=0 可整体关掉），保证服务不会因为内联而卡死。"""
    if _SPINE["mod"] is not None:
        return _SPINE["mod"]
    import importlib.util as _ilu
    spec = _ilu.spec_from_file_location("spine_cli", os.path.join(HERE, "脊髓统.py"))
    m = _ilu.module_from_spec(spec)
    spec.loader.exec_module(m)
    _SPINE["mod"] = m
    return m


def _task_exec_inproc(rec, argv_tail):
    """在服务进程里跑一次 脊髓统.main()：抓 stdout/stderr 当回执，rc 与 blob 跟子进程一致。"""
    mod = _spine_mod()
    old_argv = sys.argv[:]
    old_owner = os.environ.get("SPINE_OWNER")
    old_out, old_err = sys.stdout, sys.stderr
    buf, ebuf = io.StringIO(), io.StringIO()
    t0 = time.time()
    # 2026-11-25.43 她 m16615：整段任务常亮——服务路径（在进程内跑 main）也要亮
    _hudtip = None
    if str(rec.get("verb") or "") in ("click", "type", "key", "scroll", "drag", "hover", "rclick", "dbl", "msg", "ops", "selfcheck"):
        try:
            import 提示 as _hudtip
            _hudtip.begin("脊髓·" + str(rec.get("verb")), str(rec.get("owner") or ""))
        except Exception:
            _hudtip = None
    try:
        sys.argv = ["脊髓统.py"] + list(argv_tail)
        os.environ["SPINE_OWNER"] = str(rec["owner"])
        sys.stdout, sys.stderr = buf, ebuf
        try:
            rc, blob = mod.main()
        except SystemExit as e:
            rc, blob = (int(e.code) if isinstance(e.code, int) else 1), ""
        except Exception as e:
            rc, blob = 1, json.dumps({"ok": False, "why": "未捕获异常：%s" % str(e)[:300]}, ensure_ascii=False)
    finally:
        try:
            if _hudtip is not None:
                _hudtip.end()
        except Exception:
            pass
        sys.stdout, sys.stderr = old_out, old_err
        sys.argv = old_argv
        if old_owner is None:
            os.environ.pop("SPINE_OWNER", None)
        else:
            os.environ["SPINE_OWNER"] = old_owner
    out = (buf.getvalue() + "\n" + (blob or "")).strip()
    err = ebuf.getvalue().strip()
    d = None
    for line in reversed((out + chr(10) + err).splitlines()):
        s = line.strip()
        if s.startswith("{"):
            try:
                d = json.loads(s)
                break
            except Exception:
                continue
    return {"rc": rc, "result": d, "out": out[-1500:], "err": err[-1500:],
            "ms": int((time.time() - t0) * 1000), "inproc": True}


def _task_exec(rec):
    """在工作线程/队列里真正跑一条脊髓指令（默认服务进程内，SPINE_INPROC=0 回子进程），
    SPINE_OWNER 传下去让 脊髓统 做归属校验"""
    argv = [sys.executable, os.path.join(HERE, "脊髓统.py"), str(rec["verb"])]
    args = rec.get("args") or []
    if isinstance(args, dict):
        for k, v in args.items():
            if v is True:
                argv.append("--" + k)
            elif v not in (None, False):
                argv += ["--" + k, str(v)]
    elif isinstance(args, str):
        import shlex
        argv += shlex.split(args)
    else:
        argv += [str(x) for x in args]
    env = dict(CHILD_ENV, SPINE_OWNER=str(rec["owner"]))
    log("TASK %s 执行 owner=%s %s" % (rec["task_id"], rec["owner"], " ".join(argv[2:])))
    t0 = time.time()
    if os.environ.get("SPINE_INPROC", "1") != "0":
        try:
            return _task_exec_inproc(rec, argv[2:])
        except Exception as e:
            log("TASK %s 内联失败，回退子进程：%r" % (rec["task_id"], e))
    try:
        p = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           creationflags=0x08000000, timeout=300, env=env)
    except subprocess.TimeoutExpired:
        return {"rc": -9, "result": None, "out": "", "err": "超时 300s",
                "ms": int((time.time() - t0) * 1000), "error": "超时 300s"}
    # t31（P3）：stdout / stderr 分开留，失败回执才能给 out_tail 与 err_tail 两份尾巴
    out = (p.stdout or "").strip()
    err = (p.stderr or "").strip()
    d = None
    for line in reversed((out + chr(10) + err).splitlines()):
        s = line.strip()
        if s.startswith("{"):
            try:
                d = json.loads(s)
                break
            except Exception:
                continue
    return {"rc": p.returncode, "result": d, "out": out[-1500:], "err": err[-1500:],
            "ms": int((time.time() - t0) * 1000)}


def _task_tail(s, n=200):
    return str(s or "")[-n:]


def _task_fail(tid, error, rc=None, out="", err="", ms=None, extra=None):
    """t31（P3）：失败回执不再只有一句 error——补 ms / rc / out_tail / err_tail。
    STOP、归属冲突、脚本自己报的错都走这里；原来只写 error，stdout 里那句「STOP 存在…」就丢了。"""
    res = {"ok": False, "why": error, "rc": rc, "ms": ms,
           "out_tail": _task_tail(out), "err_tail": _task_tail(err)}
    if extra:
        res.update(extra)
    _task_set(tid, "failed", result=res, out=(str(out)[-1500:] or None), err=(str(err)[-1500:] or None),
              rc=rc, ms=ms, error=error)
    log("TASK %s failed ｜ %s（rc=%s %sms）" % (tid, str(error)[:120], rc, ms))


def _task_run(tid):
    with _TASK_LOCK:
        rec = TASKS.get(tid)
    if not rec:
        return
    # t30：不传 window 就认「执行这一刻的前台窗口」当目标（调用方不用先查 hwnd、先 claim）；
    # 只读动词（status/probe）不占窗口，免得白占一阵挡住别人。
    _is_move = str(rec.get("verb") or "").split("/")[0] in MOVING
    hwnd = _find_hwnd(rec.get("window")) if rec.get("window") else (_fg_hwnd() if _is_move else 0)
    _t0 = float(rec.get("t0") or time.time())
    if rec.get("window") and not hwnd:
        # t31（P3）：失败也带 ms/rc/out_tail/err_tail，调用方不用再猜「跑了多久、卡在哪」
        _task_fail(tid, "找不到窗口：" + str(rec.get("window")), rc=4,
                   ms=int((time.time() - _t0) * 1000),
                   extra={"window": rec.get("window"), "stage": "resolve_window"})
        return
    if hwnd:
        ok, info = _own_claim(rec["owner"], hwnd, tid)
        if not ok:
            _task_fail(tid, info["why"], rc=7, ms=int((time.time() - _t0) * 1000),
                       extra={"conflict": info, "stage": "claim", "hwnd": hwnd})
            log("TASK %s 被归属挡住：%s" % (tid, info["why"]))
            return
    try:
        # t30：只有真正会动界面的动词才推进 epoch；status/probe 这类只读活不该让手眼误判「环境已变」
        _mut = str(rec.get("verb") or "").split("/")[0] in MOVING
        r, ep = serial(lambda: _task_exec(rec), "task/" + str(rec["verb"]) + "@" + str(rec["owner"]), mut=_mut)
    except Exception as e:
        _task_fail(tid, "队列里抛异常：" + str(e), ms=int((time.time() - _t0) * 1000),
                   extra={"stage": "serial"})
        if hwnd:
            _own_release(hwnd=hwnd)
        return
    out = r.get("result") or {}
    okk = (r.get("rc") == 0) and bool(out.get("ok", True))
    # t31（P3）：不管成败，result 里都带上 ms/rc/out_tail/err_tail——
    # 失败时尤其重要（STOP 的说明只落在 stdout，以前这份尾巴直接丢了）。
    _res = dict(out) if isinstance(out, dict) else {}
    _res.update({"ok": bool(okk), "ms": r.get("ms"), "rc": r.get("rc"),
                 "out_tail": _task_tail(r.get("out")), "err_tail": _task_tail(r.get("err"))})
    if not okk and not _res.get("why"):
        _res["why"] = r.get("error") or ("rc=%s" % r.get("rc"))
    _task_set(tid, "done" if okk else "failed", result=_res, out=(r.get("out") or None), err=(r.get("err") or None),
              rc=r.get("rc"), ms=r.get("ms"), epoch=ep, error=(None if okk else _res.get("why")))
    log("TASK %s %s rc=%s %dms" % (tid, "done" if okk else "failed", r.get("rc"), r.get("ms") or 0))
    if hwnd:
        _own_release(hwnd=hwnd)


def _task_submit(owner, verb, args, window=""):
    tid = "tk_" + secrets.token_hex(4)
    rec = {"task_id": tid, "owner": owner, "verb": verb, "window": str(window or ""), "args": args,
           "status": "queued", "at": time.strftime("%Y-%m-%dT%H:%M:%S+08:00"),
           "t0": time.time(), "ms": None, "epoch": EPOCH["n"], "result": None, "error": None,
           "ev": threading.Event()}   # 8814 长连接用它等终态（不轮询）
    with _TASK_LOCK:
        now = time.time()
        for k in [k for k, v in TASKS.items() if now - float(v.get("t0") or 0) > TASK_KEEP_S]:
            TASKS.pop(k, None)
        TASKS[tid] = rec
    threading.Thread(target=_task_run, args=(tid,), name="spine-task-" + tid, daemon=True).start()
    return _task_snap(rec)


def log(m):
    line = time.strftime("%m-%d %H:%M:%S") + "  " + m
    try:
        with open(LOG, "a", encoding="utf-8") as f: f.write(line + "\n")
    except Exception: pass
    print(line, flush=True)

def record(kind, name, ok, ms, extra=None):
    """实验数据：每跑一次记一行 JSONL（论文用）。字段固定，别乱加。"""
    rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S+08:00"), "kind": kind, "name": name,
           "ok": bool(ok), "ms": int(ms), "extra": extra or {}}
    try:
        os.makedirs(os.path.dirname(DATA), exist_ok=True)
        with open(DATA, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass

def table():
    with open(TABLE, encoding="utf-8") as f: return json.load(f)

def run(iface, action, params, dry):
    t = table()["interfaces"].get(iface)
    if not t: return {"ok": False, "error": "没有这个界面：" + iface}
    script = os.path.join(HERE, t.get("script", ""))
    if not os.path.exists(script): return {"ok": False, "error": "脚本还没写：" + script}
    if iface == "钉钉" and not (params.get("path")):
        return {"ok": False, "error": "钉钉需要 params.path（要发的文件），否则脚本参数绑定会失败"}
    cmd = [PWSH, "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass", "-File", script]
    if params.get("path"): cmd += ["-Path", params["path"]]
    if dry: cmd += ["-DryRun"]
    log("RUN " + iface + "/" + action + (" [dry]" if dry else "") + " " + json.dumps(params, ensure_ascii=False))
    t0 = time.time()
    p = subprocess.run(cmd, capture_output=True, creationflags=0x08000000, text=True, encoding="utf-8", errors="replace", timeout=180)
    record("run", iface + "/" + action, p.returncode == 0, (time.time() - t0) * 1000, {"dry": dry})
    out = ((p.stdout or "") + (p.stderr or "")).strip()
    ok = (p.returncode == 0)
    log(("OK  " if ok else "FAIL ") + iface + "/" + action + " rc=" + str(p.returncode))
    return {"ok": ok, "rc": p.returncode, "out": out[-4000:]}

# ==== 加固①：单 worker 串行队列 + 全局单调 epoch ====
_Q = queue.Queue()
EPOCH = {"n": 0, "at": "", "why": "", "pid": os.getpid()}
_EP_LOCK = threading.Lock()
_SEQ = itertools.count(1)


def _bump_epoch(why):
    with _EP_LOCK:
        EPOCH["n"] += 1
        EPOCH["at"] = time.strftime("%Y-%m-%dT%H:%M:%S+08:00")
        EPOCH["why"] = why
        return EPOCH["n"]


def _worker_loop():
    """全程只有一个线程碰手/碰状态：队列里一个个来，出日志 SER 排队/开始/完成"""
    while True:
        job = _Q.get()
        try:
            waited = time.time() - job["t_in"]
            if waited >= 0.02:
                log("SER 排队 seq=%d %s 等了 %dms（单 worker，前面还有活）" % (job["seq"], job["tag"], int(waited * 1000)))
            log("SER 开始 seq=%d %s 队列剩 %d" % (job["seq"], job["tag"], _Q.qsize()))
            t0 = time.time()
            r = job["fn"]()
            job["box"]["r"] = r
            ms = int((time.time() - t0) * 1000)
            ep = _bump_epoch(job["tag"]) if job["mut"] else EPOCH["n"]
            job["box"]["epoch"] = ep
            log("SER 完成 seq=%d %s %dms epoch=%d" % (job["seq"], job["tag"], ms, ep))
        except Exception as e:
            job["box"]["e"] = e
            log("SER 失败 seq=%d %s %r" % (job["seq"], job["tag"], e))
        finally:
            _Q.task_done()
            job["ev"].set()


def serial(fn, tag, mut=False):
    """把一个活丢进单 worker 队列，等它跑完 -> (结果, epoch)；异常原样抛回调用方"""
    job = {"seq": next(_SEQ), "tag": tag, "fn": fn, "mut": bool(mut),
           "ev": threading.Event(), "box": {}, "t_in": time.time()}
    depth = _Q.qsize()
    _Q.put(job)
    if depth:
        log("SER 入队 seq=%d %s 前面 %d 个（串行等待）" % (job["seq"], tag, depth))
    job["ev"].wait()
    box = job["box"]
    if "e" in box:
        raise box["e"]
    return box.get("r"), box.get("epoch", EPOCH["n"])

PANEL_HTML = '''<!doctype html><meta charset=utf-8><title>反射台</title>
<style>body{font-family:system-ui;background:#0f1420;color:#e6eefc;margin:24px}
button{background:#1d2a44;color:#e6eefc;border:1px solid #35507d;border-radius:8px;padding:8px 14px;margin:4px;cursor:pointer}
button:hover{background:#274067}pre{background:#0b1018;padding:12px;border-radius:8px;overflow:auto;max-height:60vh}</style>
<h2>反射台（本机 8811）</h2>
<div id=btns></div><h3>输出</h3><pre id=out>点上面按钮</pre>
<script>
const TOKEN='__SPINE_TOKEN__';
function ah(b){const h={'Content-Type':'application/json'};if(TOKEN)h['Authorization']='Bearer '+TOKEN;return h}
async function j(u,b){const r=await fetch(u,b?{method:'POST',headers:ah(b),body:JSON.stringify(b)}:{});return await r.text()}
async function load(){const s=JSON.parse(await j('/status'));const d=document.getElementById('btns');
 d.innerHTML=Object.keys(s.interfaces).map(function(k){return '<button data-k="'+k+'">'+k+' · dry</button>'}).join('');
 d.querySelectorAll('button').forEach(function(b){b.onclick=function(){run(b.getAttribute('data-k'))}});
 document.getElementById('out').textContent=JSON.stringify(s,null,2)}
async function run(k){document.getElementById('out').textContent='跑 '+k+' ...';
 const t=await j('/run',{interface:k,action:'run',params:{},dry:true});document.getElementById('out').textContent=t;load()}
load()
</script>'''

_SY2 = None
def _sy2():
    """懒加载 脊髓2（常驻进程只加载一次，避免每次重开 Python 再加载模型）"""
    global _SY2
    if _SY2 is None:
        import importlib.util
        spec = importlib.util.spec_from_file_location("sy2", os.path.join(HERE, "脊髓2.py"))
        m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
        _SY2 = m
    return _SY2


def _input_job(body):
    """真正调 动作.ps1 的活：spawn 前最后一刻再查一次 STOP（加固②）"""
    act_name = str(body.get("action", "probe"))
    if act_name in MOVING and _stop_exists():
        log("INPUT-STOP 拦下 " + json.dumps(body, ensure_ascii=False) + "（STOP=" + STOPF + "）")
        record("input", act_name, False, 0, {"stopped": True, "why": "STOP 存在（注入前最后一次检查）"})
        return {"ok": False, "stopped": True, "why": "STOP 存在（注入前最后一次检查），没有产生任何动作"}
    act = [PWSH, "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass", "-File", os.path.join(HERE, "动作.ps1"), "-Action", act_name]
    for k, flag in (("x", "-X"), ("y", "-Y"), ("count", "-Count"), ("amount", "-Amount")):
        if body.get(k) is not None: act += [flag, str(body[k])]
    for k, flag in (("button", "-Button"), ("keys", "-Keys"), ("text", "-Text"), ("direction", "-Direction")):
        if body.get(k): act += [flag, str(body[k])]
    # 2026-11-24：text 不再明文进日志（可能是她打的字/隐私），只记长度 + sha256 前 12 位
    _lb = dict(body)
    if isinstance(_lb.get("text"), str):
        _t = _lb["text"]
        _lb["text"] = "<%d chars sha256:%s>" % (len(_t), hashlib.sha256(_t.encode("utf-8")).hexdigest()[:12])
    log("INPUT " + json.dumps(_lb, ensure_ascii=False))
    t0 = time.time()
    try:
        p = subprocess.run(act, capture_output=True, creationflags=0x08000000, text=True, encoding="utf-8", errors="replace", timeout=60)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "动作超时"}
    out = ((p.stdout or "") + (p.stderr or "")).strip()
    stopped = (p.returncode == 3) or ('"stopped":true' in out.replace(" ", "").replace("\n", ""))
    _el = body.get("element")
    if _el:
        try:
            import importlib.util as _il4
            _spe = _il4.spec_from_file_location("elem_fb3", os.path.join(HERE, "元素反馈.py"))
            _fbe = _il4.module_from_spec(_spe); _spe.loader.exec_module(_fbe)
            _fbe.record(_el, p.returncode == 0, "反射服务/input")
        except Exception:
            pass
    record("input", str(body.get("action", "probe")), p.returncode == 0, (time.time() - t0) * 1000,
           {"stopped": bool(stopped), "why": (out[-120:] if p.returncode else "")})
    r = {"ok": p.returncode == 0, "rc": p.returncode, "out": out[-2000:]}
    if stopped:
        r["stopped"] = True
    return r


def _run_job(body):
    """界面脚本的活（careful 先 dry）：spawn 前也查 STOP，理由同 _input_job"""
    if _stop_exists():
        log("RUN-STOP 拦下 " + json.dumps(body, ensure_ascii=False)[:200])
        return {"ok": False, "stopped": True, "why": "STOP 存在（派活前检查），没有调任何界面脚本"}
    try:
        mode = str(body.get("mode") or "").lower()
        if mode in ("fast", "careful"):
            os.environ["SHRE_MODE"] = mode
        if os.environ.get("SHRE_MODE") == "careful" and not body.get("dry"):
            pre = run(body.get("interface", ""), body.get("action", ""), body.get("params") or {}, True)
            if not pre.get("ok"):
                return {"ok": False, "why": "careful：dry 检查没过，没真做", "dry": pre}
            r = run(body.get("interface", ""), body.get("action", ""), body.get("params") or {}, False)
            r["careful_dry_ok"] = True
        else:
            r = run(body.get("interface", ""), body.get("action", ""), body.get("params") or {}, bool(body.get("dry")))
        if r is not None: r["mode"] = os.environ.get("SHRE_MODE", "fast")
    except subprocess.TimeoutExpired:
        r = {"ok": False, "error": "脚本超过 180 秒没结束"}
    except Exception as e:
        r = {"ok": False, "error": str(e)}
    return r


def _perceive_job(body):
    sy2 = _sy2()
    return sy2.perceive(float(body.get("seconds", 3)), float(body.get("every", 0.25)), body.get("kind"))


def _icons_job(body):
    sy2 = _sy2()
    t0 = time.time()
    boxes = sy2.from_icons(conf=float(body.get("conf", 0.25)), want=int(body.get("want", 40)))
    return {"ok": True, "count": len(boxes), "icons": boxes, "ms": int((time.time() - t0) * 1000)}


def _locate2_job(body):
    kind = body.get("kind"); tpl = body.get("template"); win = body.get("window")
    sy2 = _sy2()
    t0 = time.time()
    r = sy2.locate(kind=kind, tpl=tpl, window=win, models=body.get("models"))
    r["ms"] = int((time.time() - t0) * 1000)
    return r


def _locate_job(body):
    cmd = [sys.executable, os.path.join(HERE, "脊髓.py"), "find", body.get("shot"), body.get("template"), str(body.get("thresh", 0.8))]
    p = subprocess.run(cmd, capture_output=True, creationflags=0x08000000, text=True, encoding="utf-8", errors="replace", timeout=60)
    # 2026-11-20 红队 F8：脚本 rc=0 只说明"跑完了"，不代表"命中了"。把内层 ok 透出来。
    _out = (p.stdout or "").strip()
    _inner = None
    for _line in _out.splitlines():
        _line = _line.strip()
        if _line.startswith("{"):
            try:
                _inner = json.loads(_line)
            except Exception:
                _inner = None
    _ok = (p.returncode == 0) if _inner is None else (bool(_inner.get("ok")) and p.returncode == 0)
    return {"ok": _ok, "inner_ok": (None if _inner is None else _inner.get("ok")),
            "run_ok": p.returncode == 0, "out": _out, "err": (p.stderr or "").strip()[-500:]}


def _fix_owner_text(s):
    """HTTP 头是 latin-1 解码的：中文 owner 常被「UTF-8 字节按 latin-1 读出」→ 修回来"""
    try:
        return s.encode("latin-1").decode("utf-8")
    except Exception:
        return s


def _req_owner(handler, body):
    """t30：调用方零负担——owner 不传就用 X-Spine-Owner 头，再退到「调用方-<端口>」"""
    o = str((body or {}).get("owner") or "").strip()
    if o:
        return o
    h = _fix_owner_text((handler.headers.get("X-Spine-Owner") or "").strip())
    if h:
        return h
    try:
        return "调用方-%d" % int(handler.client_address[1])
    except Exception:
        return "调用方"


class H(BaseHTTPRequestHandler):
    server_version = "SpineReflex"
    sys_version = ""

    def _hdr(self):
        self.send_header("X-Spine-Version", VERSION)
        self.send_header("X-Spine-Epoch", str(EPOCH["n"]))
        self.send_header("X-Spine-Pid", str(os.getpid()))

    def _send(self, obj, code=200):
        b = json.dumps(obj, ensure_ascii=False, indent=2).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self._hdr()
        self.end_headers()
        self.wfile.write(b)

    def _auth(self):
        """写接口校验 token；不通过直接 401（带版本头，方便对端判是哪版）"""
        if _token_ok(self.headers):
            return True
        self._send({"ok": False, "error": "需要 Authorization: Bearer <token>（token 在 " + TOKEN_FILE + "）",
                    "auth": "bearer"}, 401)
        log("AUTH-401 " + self.path + " 来自 " + str(self.client_address))
        return False

    def do_GET(self):
        path = self.path.split("?")[0]
        if path.startswith("/panel"):
            b = PANEL_HTML.replace("__SPINE_TOKEN__", TOKEN).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(b)))
            self._hdr()
            self.end_headers()
            self.wfile.write(b)
            return
        if path.startswith("/health"):
            # 快路径：不进队列，服务活着就能答（看门狗/监控用）
            self._send({"ok": True, "port": PORT, "pid": os.getpid(), "version": VERSION,
                        "epoch": EPOCH["n"], "epoch_at": EPOCH["at"], "stop": _stop_exists(), "stop_file": STOPF,
                        "auth": AUTH_MODE, "queue": _Q.qsize(), "uptime_s": int(time.time() - T_START),
                        "token_file": TOKEN_FILE, "spine_dir": SPINE_DIR,
                        "owners": _own_stats(), "tasks": len(TASKS),
                        "prewarm": _PREWARM,
                        "ms": int(time.time() * 1000) % 100000})
            return
        if path.startswith("/epoch"):
            self._send({"ok": True, "epoch": EPOCH["n"], "epoch_at": EPOCH["at"], "why": EPOCH["why"],
                        "pid": os.getpid(), "version": VERSION})
            return
        if path == "/tasks":
            with _TASK_LOCK:
                items = [_task_snap(v) for v in TASKS.values()]
            items.sort(key=lambda x: x.get("at") or "")
            # t30：每个存活归属给一句话（面板直接显示，不用自己拼 JSON）
            _now = time.time()
            _wl = _own_load()["windows"]
            _humans = []
            for _k, _e in sorted(_wl.items()):
                if not _own_live(_e, _now):
                    continue
                try:
                    _rem = max(0, int(float(_e.get("ttl") or OWN_TTL) - (_now - float(_e.get("at") or 0))))
                except Exception:
                    _rem = 0
                _t = _win_title(_k)[:40] or ("窗口 " + _k)
                _humans.append({"hwnd": int(_k), "owner": str(_e.get("owner")), "window": _t,
                                "task": _e.get("task", ""), "remaining_s": _rem,
                                "human": "%s 正在用 %s，剩 %ds" % (_e.get("owner"), _t, _rem)})
            self._send({"ok": True, "count": len(items), "tasks": items[-50:], "owners": _own_stats(_wl),
                        "humans": _humans})
            return
        if path.startswith("/task/"):
            tid = path[len("/task/"):].strip()
            with _TASK_LOCK:
                rec = TASKS.get(tid)
                snap = dict(rec) if rec else None
            if not snap:
                self._send({"ok": False, "error": "没有这个任务：" + tid}, 404)
                return
            self._send({"ok": True, "task_id": tid, "status": snap.get("status"),
                        "result": snap.get("result"), "out": snap.get("out"), "rc": snap.get("rc"),
                        "ms": snap.get("ms"), "epoch": snap.get("epoch"),
                        "error": snap.get("error"), "owner": snap.get("owner"),
                        "verb": snap.get("verb"), "window": snap.get("window"),
                        "at": snap.get("at")})
            return
        if path.startswith("/status"):
            try:
                t = table()
                ifs = {k: {"kind": v.get("kind"), "script": v.get("script"), "status": v.get("status", "待写")} for k, v in t["interfaces"].items()}
                self._send({"ok": True, "port": PORT, "count": len(ifs), "interfaces": ifs,
                            "epoch": EPOCH["n"], "version": VERSION})
            except Exception as e:
                self._send({"ok": False, "error": str(e)}, 500)
        elif path.startswith("/interfaces"):
            try: self._send(table())
            except Exception as e: self._send({"ok": False, "error": str(e)}, 500)
        else:
            self._send({"ok": False, "error": "未知路由，试 /status /interfaces /health /epoch"}, 404)

    def do_POST(self):
        path = self.path.split("?")[0]
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n) or b"{}")
        except Exception as e:
            self._send({"ok": False, "error": "body 不是 JSON：" + str(e)}, 400)
            return
        # /authcheck：只验 token、不动鼠标不打字。切 SPINE_AUTH 前后用它自检（切token.ps1 调）
        if path == "/authcheck":
            if not self._auth():
                return
            self._send({"ok": True, "auth": auth_mode(), "token_seen": bool(
                (self.headers.get("Authorization") or self.headers.get("X-Spine-Token") or "").strip())})
            return
        if path == "/claim":
            if not self._auth():
                return
            owner = _req_owner(self, body)
            hwnd = int(body.get("hwnd") or 0)
            if not hwnd and body.get("window"):
                hwnd = _find_hwnd(body.get("window"))
            if not hwnd:
                hwnd = _fg_hwnd()   # t30：不传目标就认当前前台——调用方不用先查 hwnd
            if not hwnd:
                self._send({"ok": False, "code": "window_not_found",
                            "why": "没找到窗口：" + str(body.get("window") or body.get("hwnd") or "前台")}, 404)
                return
            ok, info = _own_claim(owner, hwnd, str(body.get("task") or ""), int(body.get("ttl") or OWN_TTL))
            log("OWN-CLAIM %s hwnd=%s by %s -> %s" % (owner, hwnd, "ok" if ok else "busy", info.get("owner")))
            self._send(info, 200 if ok else 409)
            return
        if path == "/release":
            if not self._auth():
                return
            hwnd = body.get("hwnd")
            n = _own_release(hwnd=int(hwnd) if hwnd else None, owner=str(body.get("owner") or "") or None)
            log("OWN-RELEASE hwnd=%s owner=%s 释放 %d 条" % (hwnd, body.get("owner"), n))
            self._send({"ok": True, "released": n, "owners": _own_stats()})
            return
        if path == "/task":
            if not self._auth():
                return
            owner = _req_owner(self, body)   # t30：不传 owner 自动认（header / 会话端口）
            verb = str(body.get("verb") or "").strip()
            if not verb:
                self._send({"ok": False, "error": "task 需要 verb"}, 400)
                return
            snap = _task_submit(owner, verb, body.get("args") or [], body.get("window") or "")
            self._send({"ok": True, "task_id": snap["task_id"], "status": "queued",
                        "owner": owner, "verb": verb, "window": snap["window"],
                        "poll": "/task/" + snap["task_id"]})
            return
        # /do：一次 HTTP 串起一串动作（25.24）。原来 N 个动作 = N 次提交 + N 次轮询，
        # 现在是 1 个 task（verb=ops），逐步回执在 result.steps 里；每步仍各自过 STOP/归属/让位闸。
        if path == "/do":
            if not self._auth():
                return
            ops = body.get("ops")
            if not isinstance(ops, list) or not ops:
                self._send({"ok": False, "error": "需要 ops 数组，形如 [{\"do\":\"click\",\"window\":\"计算器\",\"name\":\"7\"}]"}, 400)
                return
            owner = _req_owner(self, body)
            snap = _task_submit(owner, "ops", {"ops": json.dumps(ops, ensure_ascii=False)},
                                body.get("window") or "")
            self._send({"ok": True, "task_id": snap["task_id"], "status": "queued",
                        "owner": owner, "verb": "ops", "n_ops": len(ops),
                        "poll": "/task/" + snap["task_id"]})
            return
        if path.startswith("/input"):
            if not self._auth():
                return
            act = str(body.get("action", "probe"))
            # 两道 STOP：入队前早退 + _input_job 里 spawn 前最后一次
            if act in MOVING and _stop_exists():
                log("INPUT-STOP(early) 拦下 " + json.dumps(body, ensure_ascii=False))
                self._send({"ok": False, "stopped": True, "epoch": EPOCH["n"],
                            "why": "STOP 存在（入队前检查），没有产生任何动作"})
                return
            try:
                r, ep = serial(lambda: _input_job(body), "input/" + act, mut=True)
            except Exception as e:
                self._send({"ok": False, "error": str(e)}, 500)
                return
            if isinstance(r, dict):
                r["epoch"] = ep
            self._send(r)
            return
        if path.startswith("/perceive"):
            try: r, ep = serial(lambda: _perceive_job(body), "perceive", mut=False)
            except Exception as e:
                self._send({"ok": False, "error": str(e)}); return
            self._send(r); return
        if path.startswith("/icons"):
            try: r, ep = serial(lambda: _icons_job(body), "icons", mut=False)
            except Exception as e:
                self._send({"ok": False, "error": str(e)}); return
            self._send(r); return
        if path.startswith("/locate2"):
            try: r, ep = serial(lambda: _locate2_job(body), "locate2", mut=False)
            except Exception as e:
                self._send({"ok": False, "error": str(e)}); return
            self._send(r); return
        if path.startswith("/locate"):
            if not body.get("shot") or not body.get("template"):
                self._send({"ok": False, "error": "要 shot 和 template 两个路径"}); return
            try: r, ep = serial(lambda: _locate_job(body), "locate", mut=False)
            except Exception as e:
                self._send({"ok": False, "error": str(e)}); return
            self._send(r); return
        # 其余一律当界面脚本（写操作）：要 token，进队列
        if not self._auth():
            return
        try:
            r, ep = serial(lambda: _run_job(body), "run/" + str(body.get("interface", "?")), mut=True)
        except Exception as e:
            self._send({"ok": False, "error": str(e)}, 500)
            return
        if isinstance(r, dict):
            r["epoch"] = ep
        self._send(r)

    def log_message(self, *a): pass


def _gen_token():
    """加固③：每次启动换一个随机 token，写 SPINE_DIR/spine-token.txt（+ 元信息 json 记 pid/端口/版本）"""
    tok = secrets.token_hex(24)
    try:
        os.makedirs(SPINE_DIR, exist_ok=True)
        with open(TOKEN_FILE, "w", encoding="utf-8") as f:
            f.write(tok + "\n")
        # 2026-11-28.43：旧客户端还读 服务token.txt（X-Spine-Token）；不同步它，重启后一律 401
        try:
            with open(LEGACY_TOKEN_FILE, "w", encoding="utf-8") as f:
                f.write(tok + "\n")
        except Exception:
            pass
        try:
            os.chmod(TOKEN_FILE, 0o600)
        except Exception:
            pass
        with open(TOKEN_META, "w", encoding="utf-8") as f:
            json.dump({"pid": os.getpid(), "port": PORT, "version": VERSION, "token_len": len(tok),
                       "at": time.strftime("%Y-%m-%dT%H:%M:%S+08:00"), "file": TOKEN_FILE}, f, ensure_ascii=False, indent=2)
    except Exception as e:
        log("token 写盘失败：" + str(e))
    return tok


def warmup():
    """预热：启动就把模型加载 + 跑一张空图，避免第一次 /locate2 等 12 秒"""
    try:
        t0 = time.time()
        sy = _sy2()
        import numpy as np
        sy._m = None
        sy.from_det("input_box", None, img_arr=np.zeros((720, 1280, 3), dtype="uint8"))
        log("预热完成 %.1fs" % (time.time() - t0))
    except Exception as e:
        log("预热失败：" + str(e))


# ==== UIA 冷启预热（2026-11-25）：首个 find 245ms 里，56–61ms 是 import uiautomation、
# 28–30ms 是 exec 脊髓统、35–36ms 是 ControlFromHandle、30–60ms 是 语义.py 首次加载。
# 这些成本跟「找哪个窗口」无关，放到启动时做掉，第一个真实任务就只剩文本层 + 身份校验。
# SPINE_PREWARM=0 关掉（关掉就等于回到改前的懒加载行为）。
_PREWARM = {"done": False, "ms": None, "why": ""}


def _prewarm_now():
    """必须在 worker 线程里跑：UIA 对象和用它的是同一个线程，换线程用会卡死（实测 worker 版 3s 不返回）。"""
    t0 = time.time()
    out = {}
    try:
        m = _spine_mod()                   # exec 脊髓统.py（28–30ms）
        out["spine_ms"] = int((time.time() - t0) * 1000)
        # 2026-11-25（冷启实测）：prewarm 之后 find1 仍要 206ms，tiers 只占 ~78ms——
        # 剩下 ~128ms 是 目标.py 第一次被 importlib exec（1873 行源码现场编译）+ 元素库.py
        # 第一次 exec + 117KB JSON 首次解析。这三样跟窗口无关，一并放到启动时做掉。
        try:
            tm = m._target_mod()
            out["target_ms"] = int((time.time() - t0) * 1000)
            tm._lib_load()
            out["lib_ms"] = int((time.time() - t0) * 1000)
        except Exception as e:
            out["target_err"] = repr(e)[:200]
    except Exception as e:
        out["spine_err"] = repr(e)[:200]
        return out
    try:
        import importlib.util as _ilu
        spec = _ilu.spec_from_file_location("spine_sem", os.path.join(HERE, "语义.py"))
        sem = _ilu.module_from_spec(spec)
        sem.__name__ = "spine_sem"         # 不叫 _spine_sem_v1，避免 dataclass/自省踩到奇怪名字
        spec.loader.exec_module(sem)       # import uiautomation + comtypes 初始化（57–61ms）
        sys.modules["_spine_sem_v1"] = sem  # 目标.py 的 _sem() 认这个 key，直接复用，不再重载
        out["sem_ms"] = int((time.time() - t0) * 1000)
    except Exception as e:
        out["sem_err"] = repr(e)[:200]
        return out
    try:
        hwnd = _fg_hwnd()
        if hwnd:
            ctrl = sem.auto.ControlFromHandle(hwnd)   # COM attach 一次（35–36ms）
            if ctrl:
                st = sys.modules.get("_spine_ctrl_v1")
                if st is None:
                    st = type(sys)("_spine_ctrl_v1")
                    st.cache = {}
                    sys.modules["_spine_ctrl_v1"] = st
                st.cache[int(hwnd)] = ctrl
                out["ctrl_hwnd"] = int(hwnd)
        out["ctrl_ms"] = int((time.time() - t0) * 1000)
    except Exception as e:
        out["ctrl_err"] = repr(e)[:200]
    # 2026-11-25（cProfile 实测）：find1 里还有 62ms 在 ControlFromPoint——comtypes 第一次
    # 用会现场生成 UIAutomationClient 类型包装（33–41ms）。这里只读地摸一个角落点，
    # 把类型生成做掉；不点任何按钮，不影响界面。
    try:
        sem.auto.ControlFromPoint(4, 4)
        out["point_ms"] = int((time.time() - t0) * 1000)
    except Exception as e:
        out["point_err"] = repr(e)[:200]
    # 2026-11-25（cProfile 实测）：find1 里还有 ~100ms 在 point_identity —— uia_helper.exe
    # serve 子进程第一次被拉起。同样只读地摸一个角落点，把 helper 进程拉起并跑通一次。
    try:
        tm._HELP.call("point --x 4 --y 4")
        out["helper_ms"] = int((time.time() - t0) * 1000)
    except Exception as e:
        out["helper_err"] = repr(e)[:200]
    return out


def _start_prewarm():
    if os.environ.get("SPINE_PREWARM", "1") == "0":
        log("UIA 预热已关（SPINE_PREWARM=0），首个 find 回到懒加载")
        return
    def _run():
        t0 = time.time()
        try:
            r, _ep = serial(_prewarm_now, "prewarm")
        except Exception as e:
            r = {"err": repr(e)[:200]}
        _PREWARM.update(done=True, ms=int((time.time() - t0) * 1000),
                        why=json.dumps(r, ensure_ascii=False))
        log("UIA 预热 %s" % _PREWARM["why"])
    threading.Thread(target=_run, name="spine-prewarm", daemon=True).start()


# ==== 8814 长连接（JSON-lines，2026-11-27 daemon）====
# 为什么：动词真正的固定成本是「每个动词起一个 python 进程」（约 250ms），那条 25.24 已用
# _task_exec_inproc 内联掉了。8814 这条通道解决剩下的重复成本：HTTP 每次 accept + 解析 + 序列化的
# 开销，并给跨语言客户端一条稳定长连接（连上就保持，逐行发请求、逐行回收执）。
# 协议：一行 JSON 请求 → 一行 JSON 响应。请求三种：
#   {"token":"<spine-token.txt>","owner":"名字","verb":"click","args":"--handle H1.xxx --dry"}
#   {"token":"...","owner":"名字","ops":[{...},...]}          # 同 HTTP /do，内部 verb=ops
#   {"ping":1}                                                 # 存活探针（同样要 token）
# 复用 _task_submit → _task_run → serial → _task_exec → _task_exec_inproc，一条都不绕过，
# STOP / epoch / 归属 / 鉴权照旧。响应：{"ok":..,"ms":..,"rc":..,"result":{...}}
JSONLINE_PORT = int(os.environ.get("SPINE_JSONLINE_PORT", "8814"))
_JSONLINE_MAX = 8 * 1024 * 1024   # 单行上限 8MB（ops 大数组也够）


def _jl_send(conn, obj):
    conn.sendall((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))


def _jl_run(owner, verb, args, window=""):
    """把一条 8814 请求提交进现有任务队列，阻塞等它终态，返回 dict（与 HTTP 的 /task/<id> result 同源）。"""
    t0 = time.time()
    snap = _task_submit(owner, verb, args, window)
    tid = snap["task_id"]
    with _TASK_LOCK:
        rec = TASKS.get(tid)
        ev = rec.get("ev") if rec else None
    if ev:
        ev.wait(timeout=300)
    with _TASK_LOCK:
        rec = TASKS.get(tid)
    ms = int((time.time() - t0) * 1000)
    if not rec:
        return {"ok": False, "ms": ms, "rc": -1, "result": None, "why": "任务丢失"}
    d = {"ok": bool(rec.get("status") == "done"), "ms": rec.get("ms") or ms,
         "rc": rec.get("rc"), "result": rec.get("result")}
    if rec.get("epoch") is not None:
        d["epoch"] = rec.get("epoch")
    return d


def _jsonline_handle(conn, addr):
    """一条连接的读循环：逐行读 JSON、逐行回 JSON。任何一行坏了只断这条连接，不影响服务。"""
    conn.settimeout(600)   # 空闲 10 分钟自动断（客户端自己重连）
    try:
        f = conn.makefile("rb")
    except Exception:
        try:
            conn.close()
        except Exception:
            pass
        return
    try:
        for raw in f:
            line = raw.decode("utf-8", "replace").strip()
            if not line:
                continue
            try:
                req = json.loads(line)
            except Exception as e:
                _jl_send(conn, {"ok": False, "ms": 0, "rc": -2, "result": None,
                                "why": "请求不是合法 JSON：%s" % str(e)[:120]})
                continue
            if not isinstance(req, dict):
                _jl_send(conn, {"ok": False, "ms": 0, "rc": -2, "result": None,
                                "why": "请求必须是 JSON 对象"})
                continue
            if req.get("ping"):
                if not _token_ok_str(req.get("token")):
                    log("JSONLINE-AUTH-401(ping) 来自 %s" % str(addr))
                    _jl_send(conn, {"ok": False, "ms": 0, "rc": 401, "result": None,
                                    "why": "无 token 或 token 不对（token 在 " + TOKEN_FILE + "）"})
                    continue
                _jl_send(conn, {"ok": True, "ms": 0, "rc": 0, "result": None,
                                "pong": 1, "epoch": EPOCH["n"], "version": VERSION})
                continue
            if not _token_ok_str(req.get("token")):
                log("JSONLINE-AUTH-401 来自 %s" % str(addr))
                _jl_send(conn, {"ok": False, "ms": 0, "rc": 401, "result": None,
                                "why": "无 token 或 token 不对（token 在 " + TOKEN_FILE + "）"})
                continue
            owner = str(req.get("owner") or "").strip() or ("jsonline-%s" % str(addr[1]))
            window = str(req.get("window") or "")
            if req.get("ops") is not None:
                ops = req.get("ops")
                if not isinstance(ops, list) or not ops:
                    _jl_send(conn, {"ok": False, "ms": 0, "rc": 2, "result": None,
                                    "why": "ops 需要非空数组"})
                    continue
                _jl_send(conn, _jl_run(owner, "ops",
                                       {"ops": json.dumps(ops, ensure_ascii=False)}, window))
                continue
            verb = str(req.get("verb") or "").strip()
            if not verb:
                _jl_send(conn, {"ok": False, "ms": 0, "rc": 2, "result": None,
                                "why": "需要 verb 或 ops 或 ping"})
                continue
            args = req.get("args")
            if args is None:
                args = []
            elif not isinstance(args, (dict, str, list)):
                args = [str(args)]
            _jl_send(conn, _jl_run(owner, verb, args, window))
    except Exception as e:
        try:
            _jl_send(conn, {"ok": False, "ms": 0, "rc": -1, "result": None,
                            "why": "连接异常：%s" % str(e)[:120]})
        except Exception:
            pass
    finally:
        try:
            f.close()
        except Exception:
            pass
        try:
            conn.close()
        except Exception:
            pass


def _jsonline_serve():
    """8814 监听循环：accept 一个连接就开一个线程（每连接串行、多连接并行，和 ThreadingHTTPServer 一致）。"""
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        srv.bind(("127.0.0.1", JSONLINE_PORT))
    except OSError as e:
        log("8814 监听失败（端口被占？）：%s" % str(e))
        return
    srv.listen(64)
    log("8814 长连接已监听 127.0.0.1:%d（JSON-lines，复用同一队列）" % JSONLINE_PORT)
    while True:
        try:
            conn, addr = srv.accept()
        except Exception:
            continue
        threading.Thread(target=_jsonline_handle, args=(conn, addr),
                         name="spine-jl-" + str(addr[1]), daemon=True).start()


if __name__ == "__main__":
    TOKEN = _gen_token()
    threading.Thread(target=_worker_loop, name="spine-serial-worker", daemon=True).start()
    threading.Thread(target=warmup, daemon=True).start()
    _start_prewarm()
    threading.Thread(target=_jsonline_serve, name="spine-jsonline", daemon=True).start()
    log("反射服务启动 :%d version=%s epoch=%d auth=%s spine_dir=%s token=%s"
        % (PORT, VERSION, EPOCH["n"], AUTH_MODE, SPINE_DIR, TOKEN_FILE))
    ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
