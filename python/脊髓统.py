# 脊髓统.py —— 唯一的通用脊髓入口：大脑只调这几个动词，细节全在本地
# 动词: status | see | click | rclick | dbl | drag | hover | type | key | scroll | wait | observe | learn | icons | gate
# 动作模型（2026-11-23）：每个动词的 pre/motor/post/onFail/params 与弹窗策略 见 动作模型.json；
#   click/rclick/dbl/drag/scroll 共用 guard_common（前置：置前/让位闸/落点归属/弹窗覆盖/桌面），
#   四个新动词必须显式 --window（可写 @fg），全部支持 --dry（只回执、不动机器）。
# 用法举例:
#   python 脊髓统.py status
#   python 脊髓统.py see --kind input_box          # 认容器（检测器+几何）
#   python 脊髓统.py see --tpl X.png --click       # 认已知元素并点（过闸+验）
#   python 脊髓统.py click --x 100 --y 200
#   python 脊髓统.py type --text 你好 | key --keys ENTER | scroll --dir down --amount 3
#   python 脊髓统.py wait --stable | wait --seconds 2
#   python 脊髓统.py observe --seconds 5            # 变化 + 类型，不打扰
#   python 脊髓统.py learn --tag DSH --index 3 --name 名字  # 探针→挑→点→验→入库
#   python 脊髓统.py icons --want 20               # 只列可点图标
import os, sys, json, time, subprocess, re
import os as _os, sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
try:
    import 本地鉴权  # noqa: F401  （给访问 :8811 的请求自动加 token，服务开 SPINE_AUTH=on 时必需）
except Exception:
    pass
# 2026-11-19：子进程 stdout 默认 GBK，宿主编解码是 UTF-8 → 中文会乱码；强制 UTF-8
for _s in (sys.stdout, sys.stderr):
    try: _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception: pass
HERE = os.path.dirname(os.path.abspath(__file__))
BASE = r"D:\嘎嘎大鱼"
PY = r"C:\Users\28579\AppData\Local\Programs\Python\Python311\python.exe"
ENV = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
NO_WIN = 0x08000000

# ==== 脊髓控制台 v2（2026-11-22）：结构化轨迹 / 失败归类 / 模型开关 / 动作编排 ====
# 轨迹是**给界面看的**：每次动作落一条 JSONL，带每个阶段的耗时与结果；
# 动作进行中另写一份 trace-live.json，界面靠它实时点亮拓扑。失败时存一张全屏快照。
TRACE_DIR = os.path.join(BASE, "训练", "ui-detect")
TRACEF = os.path.join(TRACE_DIR, "trace.jsonl")
TRACELIVE = os.path.join(TRACE_DIR, "trace-live.json")
FAIL_DIR = os.path.join(TRACE_DIR, "fails")
PLAN_DIR = os.path.join(HERE, "计划")
MODELFLAGS = os.path.join(HERE, "模型开关.json")
MODELS = {"omni_icon": r"E:\models\OmniParser-v2\icon_detect\model.pt",
          "ui_detect": os.environ.get("SPINE_MODEL_UI") or os.path.join(BASE, "训练", "ui-detect", "det", "runs", "ui3", "weights", "best.pt")}
_T = None


def _trace_id():
    return "t" + time.strftime("%Y%m%d-%H%M%S") + "-" + str(int((time.time() % 1) * 1000)).zfill(3)


def model_flags():
    try:
        d = json.load(open(MODELFLAGS, encoding="utf-8"))
    except Exception:
        d = {}
    return {k: bool(d.get(k, True)) for k in MODELS}


def trace_begin(verb):
    global _T
    _T = {"id": _trace_id(), "ts": int(time.time() * 1000), "t0": time.time(),
          "verb": verb, "mode": MODE, "stages": [],
          "parent": arg("--trace-parent", None),
          "window": arg("--window", "") or ""}
    _live()


def _live():
    if _T is None:
        return
    try:
        os.makedirs(TRACE_DIR, exist_ok=True)
        d = dict(_T)
        d.pop("t0", None)
        d.pop("_last_t", None)
        d["done"] = False
        json.dump(d, open(TRACELIVE, "w", encoding="utf-8"), ensure_ascii=False)
    except Exception:
        pass


def mark(name, ok=True, **kw):
    """一个阶段的边界。界面拿 stages[].ms 画时间线，拿最后一段点亮拓扑节点。"""
    if _T is None:
        return
    now = time.time()
    st = {"name": name, "ok": bool(ok), "ms": int((now - _T.get("_last_t", _T["t0"])) * 1000)}
    _T["_last_t"] = now
    for k, v in kw.items():
        if v is not None:
            st[k] = v
    _T["stages"].append(st)
    _live()


def _parse_json_blob(blob):
    s = (blob or "").strip()
    i, j = s.find("{"), s.rfind("}")
    if 0 <= i < j:
        try:
            return json.loads(s[i:j + 1])
        except Exception:
            pass
    return _last_json(blob)


FAIL_RULES = [
    # 2026-11-24：参数用法拒绝不该算「动作失败」——它们占了历史失败的四成（scroll/rclick/dbl/drag 各 50 条上下），
    # 把真失败淹掉。单独成一类，统计失败率时排除。
    ("usage_refused", "用法：缺 --window 被拒", ("需要 --window", "已拒绝、未移动鼠标")),
    ("stopped", "急停", ("STOP 文件", "stopped")),
    ("gate_lock", "让位闸/锁被占", ("lock_blocked", "另一个进程正在驱动")),
    ("window_not_found", "窗口没找到", ("找不到窗口",)),
    ("not_found", "没定位到", ("没定位到", "没检测到", "OCR 没找到", "都没有命中", "没命中", "没匹配")),
    ("foreground", "前台不是目标窗口", ("前台不是目标窗口",)),
    ("focus_lost", "焦点没落到", ("焦点不在可输入控件", "焦点变了", "按键没到", "没落到目标")),
    ("no_change", "画面与控件都没变", ("画面没变", "控件也没变")),
    ("desktop", "落在桌面/任务栏", ("落在桌面",)),
    ("bad_coords", "坐标非法", ("坐标越界", "缺坐标", "坐标非法")),
    ("verify_failed", "回读判据没过", ("目标状态没等到",)),
    ("no_response", "区域没响应", ("区域变化",)),
    ("suppressed", "历史失败被降权", ("敏化拒绝",)),
    ("rule_blocked", "规则拦下", ("blocked", "规则")),
    ("timeout", "超时", ("timeout", "超时")),
]


def classify_fail(verb, data, blob):
    txt = (blob or "")[:3000] + " " + json.dumps(data if isinstance(data, dict) else {}, ensure_ascii=False)[:2000]
    for code, name, keys in FAIL_RULES:
        if any(k in txt for k in keys):
            return code, name
    return "other", "其它（看回执原文）"


_LESSON = {"data": None, "at": 0.0}
_SOFT = {"map": None, "at": 0.0}


def soft_window(title):
    """这个窗口的点击本来就没有视觉反馈吗（同花顺典型的「换选中行」）——返回历史次数，0 表示不是。
    数据来自 训练/ui-detect/教训.json 的 soft_windows，缓存 60 秒。"""
    try:
        if _SOFT["map"] is None or (time.time() - _SOFT["at"]) > 60:
            _p = os.path.join(TRACE_DIR, "教训.json")
            _m = {}
            if os.path.exists(_p):
                with open(_p, "r", encoding="utf-8") as _f:
                    _m = (json.load(_f) or {}).get("soft_windows") or {}
            _SOFT["map"] = _m
            _SOFT["at"] = time.time()
        t = title or ""
        best = 0
        for w, n in (_SOFT["map"] or {}).items():
            if w and (w in t or t in w):
                best = max(best, int(n))
        return best
    except Exception:
        return 0


def lesson_hint(verb, window=None):
    """2026-11-24：从 训练/ui-detect/教训.json 里给这次动作取一条「上次怎么失败的、下次怎么避免」。
    缓存 60 秒，读不到就静默返回 None——教训不该影响动作本身。"""
    try:
        if _LESSON["data"] is None or (time.time() - _LESSON["at"]) > 60:
            import importlib.util as _iu
            _p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "脊髓教训.py")
            if not os.path.exists(_p):
                return None
            _spec = _iu.spec_from_file_location("_spine_lesson", _p)
            _m = _iu.module_from_spec(_spec)
            _spec.loader.exec_module(_m)
            _LESSON["mod"] = _m
            _LESSON["data"] = True
            _LESSON["at"] = time.time()
        return _LESSON["mod"].hint_for(verb, window)
    except Exception:
        return None


def lessons_cmd():
    """2026-11-24：把 教训.json 重新聚合一次并汇报——她问「你学到什么了」时用这个。
    只读 trace.jsonl，不动键鼠。"""
    try:
        import importlib.util as _iu
        _p = os.path.join(HERE, "脊髓教训.py")
        _spec = _iu.spec_from_file_location("_spine_lessons_cmd", _p)
        _m = _iu.module_from_spec(_spec)
        _spec.loader.exec_module(_m)
        rows = _m.load()
        d = _m.build(rows)
        with open(_m.OUT_JSON, "w", encoding="utf-8") as _f:
            json.dump(d, _f, ensure_ascii=False, indent=1)
        with open(_m.OUT_MD, "w", encoding="utf-8") as _f:
            _f.write(_m.render_md(d) + "\n")
        out = {"ok": True, "total": d["total"], "real_fail": d["real_fail"],
               "real_fail_rate": d["real_fail_rate"], "usage_refused": d["usage_refused"],
               "written": [_m.OUT_MD, _m.OUT_JSON],
               "verbs": [{"verb": v, "n": e["n"], "fail": e["fail"], "p50_ms": e["p50_ms"],
                          "top": (e["top"][0]["category"] if e["top"] else None)}
                         for v, e in sorted(d["verbs"].items(), key=lambda kv: -kv[1]["fail"])[:8]],
               "hotspots": d["hotspots"][:8]}
        return 0, json.dumps(out, ensure_ascii=False)
    except Exception as e:
        return 1, json.dumps({"ok": False, "why": "教训聚合失败：%s" % str(e)[:120]}, ensure_ascii=False)


def fail_snap():
    if has("--no-snap") or _T is None:
        return None
    try:
        from PIL import ImageGrab
        os.makedirs(FAIL_DIR, exist_ok=True)
        p = os.path.join(FAIL_DIR, time.strftime("%Y%m%d-%H%M%S") + "-" + str(_T.get("verb") or "x") + ".png")
        ImageGrab.grab(all_screens=True).save(p)
        return os.path.relpath(p, BASE).replace("\\", "/")
    except Exception:
        return None


def _seg_of(data):
    """25.24：给每条 trace 打一个「界面节段」——按落点相对窗口的位置粗分
    top 顶部 / bottom 底部 / left 侧栏 / right 右侧 / content 主体 / none 无坐标。
    只用来按区域统计成功率（哪个区总点不中），不参与任何判定。"""
    try:
        at = data.get("at") or data.get("clicked") or data.get("center")
        if isinstance(at, dict):
            at = [at.get("x"), at.get("y")]
        if not (isinstance(at, (list, tuple)) and len(at) >= 2):
            return "none", "无坐标"
        x, y = int(at[0]), int(at[1])
        hwnd = 0
        try:
            hwnd = int(data.get("window_hwnd") or 0)
        except Exception:
            hwnd = 0
        if not hwnd and data.get("window"):
            try:
                hwnd = int(_hwnd_for_title(str(data.get("window"))) or 0)
            except Exception:
                hwnd = 0
        if not hwnd:
            try:
                hwnd = int(_fg_hwnd() or 0)
            except Exception:
                hwnd = 0
        if not hwnd:
            return "none", "无窗口"
        import ctypes
        from ctypes import wintypes
        u = ctypes.windll.user32
        r = wintypes.RECT()
        if not u.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(r)):
            return "none", "拿不到窗口矩形"
        w, h = r.right - r.left, r.bottom - r.top
        if w <= 0 or h <= 0:
            return "none", "窗口矩形无效"
        fx, fy = (x - r.left) / float(w), (y - r.top) / float(h)
        if fy < 0.12:
            return "top", "顶部"
        if fy > 0.86:
            return "bottom", "底部"
        if fx < 0.22:
            return "left", "侧栏"
        if fx > 0.90:
            return "right", "右侧"
        return "content", "主体"
    except Exception:
        return "none", "算不出"


# ===== 「成功了」必须拿得出什么 =====
# 2026-11-28：以前每个动词各管各的判据——key 的回执有 focus_editable、type 没有，
# 于是在菜单上打字报 ok:true / chars:6，字一个都没进去，没人发现得了。
# 这张表就是唯一的「什么叫成功」：说 ok 就必须拿得出这几样，缺了就记 missing_proof。
# 第一阶段只记录、不改 ok（怕误伤真实调用），攒一段时间再决定要不要收紧。
_SUCCESS_PROOF = {
    "status": ("spine_version",),
    "elements": ("n",),
    "find": ("center",),
    "see": ("candidates",),
    "click": ("focused_after", "point_in_focus"),
    "type": ("chars", "focus_kept"),
    "key": ("sent", "focus_editable"),
    "scroll": ("pixel_changed",),
    "popups": ("count",),
}


def _missing_proof(cmd, d):
    """这个动词说成功了，但缺哪几样「能证明它真做了」的字段。"""
    need = _SUCCESS_PROOF.get(str(cmd or "").strip().lower(), ())
    if not need or not isinstance(d, dict):
        return []
    return [k for k in need if k not in d][:8]


def trace_end(rc, blob):
    global _T
    if _T is None:
        return
    data = _parse_json_blob(blob)
    if not isinstance(data, dict):
        data = {"raw": str(blob or "")[:600]}
    if ("{" in (blob or "")) and ("ok" in data):
        ok = bool(data.get("ok"))
    else:
        ok = (rc == 0)
    why = str(data.get("why") or data.get("error") or "")[:300]
    src = ""
    try:
        cands = data.get("candidates") or []
        if cands and isinstance(cands[0], dict):
            src = str(cands[0].get("src") or "")
        if not src:
            src = ",".join(str(x) for x in (data.get("used") or []))[:80]
    except Exception:
        src = ""
    line = {"id": _T["id"], "ts": int(time.time() * 1000), "verb": _T.get("verb"),
            "mode": _T.get("mode"), "ok": ok, "rc": rc,
            "ms": int((time.time() - _T["t0"]) * 1000),
            "why": why, "src": src,
            "at": data.get("at") or data.get("clicked"),
            "window": (data.get("window") or _T.get("window") or "")[:80],
            "fg": fg_title()[:80],
            "stages": _T.get("stages") or [],
            "parent": _T.get("parent"),
            "category": None}
    line["seg"], line["seg_name"] = _seg_of(data)
    # 2026-11-28：把三态记进来。原先只存 ok 布尔，把「该拒绝」（点桌面、空参数、窗口最小化）
    # 也记成失败——1,655 条失败里 643 条其实是工具在正常挡路。训练「会不会真失败」时
    # 这两类该往反方向学，压成一个布尔就永远学不出来。
    try:
        line["state"] = _receipt_state(data, rc)
    except Exception:
        line["state"] = "ok" if ok else "no_effect"
    try:
        # dry 本来就不动手，缺「实际效果」的证据是正常的，不该按真调用要求它。
        _is_dry = bool(data.get("dry") or data.get("would_click"))
        _miss = _missing_proof(_T.get("verb"), data) if (ok and not _is_dry) else []
        if _miss:
            line["missing_proof"] = _miss
    except Exception:
        pass
    if not ok:
        code, name = classify_fail(_T.get("verb"), data, blob)
        if code == "no_change" and data.get("soft_pass"):
            line["soft"] = True
            name = name + "（应用无视觉反馈，不算失败）"
        line["category"] = code
        line["category_name"] = name
        line["snap"] = fail_snap()
    try:
        os.makedirs(TRACE_DIR, exist_ok=True)
        if os.path.exists(TRACEF) and os.path.getsize(TRACEF) > 8 * 1024 * 1024:
            os.replace(TRACEF, TRACEF.replace(".jsonl", ".1.jsonl"))
        with open(TRACEF, "a", encoding="utf-8") as f:
            f.write(json.dumps(line, ensure_ascii=False) + "\n")
    except Exception:
        pass
    try:
        live = dict(line)
        live["done"] = True
        json.dump(live, open(TRACELIVE, "w", encoding="utf-8"), ensure_ascii=False)
    except Exception:
        pass
    _T = None


def models_cmd():
    flags = model_flags()
    setarg = arg("--set", "")
    if setarg:
        for part in str(setarg).split(","):
            if "=" in part:
                k, v = part.split("=", 1)
                k = k.strip()
                if k in MODELS:
                    flags[k] = v.strip().lower() in ("1", "on", "true", "yes", "开")
        try:
            json.dump(flags, open(MODELFLAGS, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        except Exception as e:
            return 1, json.dumps({"ok": False, "why": "写模型开关失败：%s" % str(e)[:100]}, ensure_ascii=False)
        mark("模型开关", True, flags=flags)
    out = {"ok": True, "flags": flags, "models": {}}
    for k, p in MODELS.items():
        ex = os.path.exists(p)
        out["models"][k] = {"path": p, "exists": ex, "enabled": flags[k],
                            "size": os.path.getsize(p) if ex else 0,
                            "mtime": time.strftime("%Y-%m-%d %H:%M", time.localtime(os.path.getmtime(p))) if ex else None}
    return 0, json.dumps(out, ensure_ascii=False)


def _args_to_cli(args):
    out = []
    for k, v in (args or {}).items():
        k = str(k)
        if not k.startswith("--"):
            k = "--" + k
        if v is True:
            out.append(k)
        elif v is False or v is None:
            continue
        elif isinstance(v, (list, tuple)):
            for x in v:
                out += [k, str(x)]
        else:
            out += [k, str(v)]
    return out


def plan_cmd():
    sub = sys.argv[2] if len(sys.argv) > 2 else "list"
    os.makedirs(PLAN_DIR, exist_ok=True)
    if sub in ("list", "ls"):
        items = []
        for fn in sorted(os.listdir(PLAN_DIR)):
            if not fn.endswith(".json"):
                continue
            try:
                d = json.load(open(os.path.join(PLAN_DIR, fn), encoding="utf-8"))
            except Exception as e:
                items.append({"name": fn[:-5], "file": fn, "ok": False, "why": str(e)[:80]})
                continue
            items.append({"name": d.get("name") or fn[:-5], "file": fn,
                          "desc": d.get("desc") or "", "steps": len(d.get("steps") or []),
                          "saved": time.strftime("%Y-%m-%d %H:%M", time.localtime(os.path.getmtime(os.path.join(PLAN_DIR, fn))))})
        return 0, json.dumps({"ok": True, "count": len(items), "plans": items}, ensure_ascii=False)
    name = str(arg("--name", "") or "").strip()
    if not name and sub not in ("list", "ls"):
        return 2, json.dumps({"ok": False, "why": "plan 需要 --name"}, ensure_ascii=False)
    path = os.path.join(PLAN_DIR, name + ".json")
    if sub in ("show", "get"):
        try:
            d = json.load(open(path, encoding="utf-8"))
        except Exception as e:
            return 1, json.dumps({"ok": False, "why": "没有这个计划或读不出：%s" % str(e)[:80]}, ensure_ascii=False)
        return 0, json.dumps({"ok": True, "plan": d}, ensure_ascii=False)
    if sub in ("save", "put"):
        src = str(arg("--file", "") or "")
        try:
            d = json.load(open(src, encoding="utf-8"))
        except Exception as e:
            return 1, json.dumps({"ok": False, "why": "读不到来源 JSON：%s" % str(e)[:80]}, ensure_ascii=False)
        steps = d.get("steps")
        if not isinstance(steps, list) or not steps:
            return 2, json.dumps({"ok": False, "why": "计划必须有非空 steps 数组"}, ensure_ascii=False)
        for i, st in enumerate(steps):
            if not isinstance(st, dict) or not (st.get("verb") or st.get("do")):
                return 2, json.dumps({"ok": False, "why": "第 %d 步缺 verb" % (i + 1)}, ensure_ascii=False)
        d["name"] = d.get("name") or name
        try:
            json.dump(d, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        except Exception as e:
            return 1, json.dumps({"ok": False, "why": "写计划失败：%s" % str(e)[:100]}, ensure_ascii=False)
        return 0, json.dumps({"ok": True, "saved": path, "steps": len(steps)}, ensure_ascii=False)
    if sub in ("run", "step"):
        if os.path.exists(os.path.join(HERE, "STOP")):
            return 3, json.dumps({"ok": False, "stopped": True,
                                  "why": "STOP 文件存在：计划执行已停用（删掉 %s 恢复）" % os.path.join(HERE, "STOP")},
                                 ensure_ascii=False)
        try:
            d = json.load(open(path, encoding="utf-8"))
        except Exception as e:
            return 1, json.dumps({"ok": False, "why": "没有这个计划：%s" % str(e)[:80]}, ensure_ascii=False)
        steps = d.get("steps") or []
        only = str(arg("--step", "") or "").strip()
        dry = has("--dry")
        keep = has("--keep-going")
        parent = (_T or {}).get("id")
        idxs = [int(only) - 1] if only.isdigit() else list(range(len(steps)))
        results = []
        for i in idxs:
            if i < 0 or i >= len(steps):
                return 2, json.dumps({"ok": False, "why": "步号越界：%s（共 %d 步）" % (only, len(steps))}, ensure_ascii=False)
            st = steps[i]
            verb = str(st.get("verb") or st.get("do"))
            args = st.get("args") or {}
            cmd = [PY, os.path.join(HERE, "脊髓统.py"), verb] + _args_to_cli(args)
            if dry:
                cmd += ["--dry"]
            if parent:
                cmd += ["--trace-parent", parent]
            t0 = time.time()
            try:
                p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                   env=ENV, creationflags=NO_WIN, timeout=int(st.get("timeout") or 180))
                out = ((p.stdout or "") + (p.stderr or "")).strip()
                rc = p.returncode
            except Exception as e:
                out, rc = "子进程失败：%s" % str(e)[:200], 1
            data = _parse_json_blob(out)
            ok = bool(data.get("ok")) if isinstance(data, dict) and "ok" in data else (rc == 0)
            ms = int((time.time() - t0) * 1000)
            why = str((data or {}).get("why") or "")[:160] if isinstance(data, dict) else ""
            results.append({"step": i + 1, "verb": verb, "ok": ok, "ms": ms, "why": why,
                            "out": out[-800:]})
            mark("步骤%d·%s" % (i + 1, verb), ok, why=why or None)
            if not ok and not keep:
                break
        allok = all(r["ok"] for r in results)
        return (0 if allok else 1), json.dumps({"ok": allok, "name": name, "steps": len(steps),
                                               "ran": len(results), "dry": dry,
                                               "results": results}, ensure_ascii=False)
    return 2, json.dumps({"ok": False, "why": "未知 plan 子命令：%s（list/show/save/run/step）" % sub}, ensure_ascii=False)


def run_py(script, *args, timeout=300):
    r = subprocess.run([PY, os.path.join(HERE, script)] + list(args), capture_output=True, text=True,
                       encoding="utf-8", errors="replace", env=ENV, creationflags=NO_WIN, timeout=timeout)
    return r.returncode, ((r.stdout or "") + (r.stderr or "")).strip()

def run_ps(*args, timeout=120):
    r = subprocess.run(["pwsh", "-NoProfile", "-STA", "-File", os.path.join(HERE, "动作.ps1")] + list(args),
                       capture_output=True, text=True, encoding="utf-8", errors="replace",
                       env=ENV, creationflags=NO_WIN, timeout=timeout)
    return r.returncode, ((r.stdout or "") + (r.stderr or "")).strip()

# 2026-11-24：动作层本地化。动作.ps1 每次要起 pwsh(≈370ms) + Add-Type 编译 C#(≈700ms) + 两次 python(≈210ms)，
# 点一下 1.2 秒以上。动作_本地.py 用 ctypes 直接调 user32，同一套参数、同样一行 JSON；规则/让位闸仍在这里先过。
# 老路径保留：SPINE_MOTOR=ps 环境变量或 --ps-motor 参数。实测见 维护日志/2026-11-24-脊髓本地动作层.md。
_SPINE_MOTOR = None

# 2026-11-24 加固②：注入前最后一刻再查一次 STOP。
# main() 入口那次检查挡不住「查完之后、真正注入之前」这一瞬（例如 --careful 先跑 dry、或长序列中间踩刹车）。
# run_motor 是所有动作的唯一收口，所以在这里再查：命中就返回 3 + 结构化 stopped，一个 Win32 调用都不发。
STOPF = os.path.join(HERE, "STOP")
MOTOR_MOVING = ("click", "rclick", "dbl", "drag", "hover", "move", "scroll", "key", "type")


def stop_exists():
    return os.path.exists(STOPF)


def _motor_action(args):
    for i, a in enumerate(args):
        if a == "-Action" and i + 1 < len(args):
            return str(args[i + 1])
    return ""


# ==== t30：动作前查窗口归属（谁的窗口谁在用）====
# 归属表由 反射服务.py 的 /claim 维护；这里只读 + 给自己续期。
# 规矩：目标 hwnd 被「别的 owner」占着且没过期 -> rc=7，一个 Win32 调用都不发。
OWNERF = os.path.join(HERE, "脊髓归属.json")
OWNER_TTL = 120        # t30：默认 120s（她 2026-11-24 定）；每个动作自己续期
# t31（P4）：死条目阈值按条目自己的 ttl 算——max(ttl*2, 300)s；固定 3600s 太久，
# 文件里会留一堆早就不算数的条目，/tasks 的 total 与 live 就对不上了。
def _owner_dead_keep(e):
    try:
        return max(float((e or {}).get("ttl") or OWNER_TTL) * 2.0, 300.0)
    except Exception:
        return 300.0

OWNER_MOVING = ("click", "rclick", "dbl", "drag", "hover", "move", "scroll", "key", "type")
_DRY_OB = None   # t31（P1）：--dry 时探到的归属冲突，塞进回执让排练看得见锁


def _owner_name():
    """t30：调用方零负担——不传 owner 也能用。
    优先 env SPINE_OWNER，再 --owner，再「会话-<session id 后 6 位>」，最后「pid-<pid>」。"""
    # t31（P2）：顺序 env SPINE_OWNER → --owner → DSH_SESSION_ID（会话-后6位）→ SPINE_PARENT_ID → pid-<pid>。
    # DSH 里 DSH_SESSION_ID 常常是空的：跨会话协作必须显式 --owner，否则锁记不住人（文档第 10 节写死）。
    for v in ((os.environ.get("SPINE_OWNER") or "").strip(), str(arg("--owner", "") or "").strip()):
        if v:
            return v
    sid = (os.environ.get("DSH_SESSION_ID") or "").strip()
    if sid:
        return "会话-" + sid[-6:]
    par = (os.environ.get("SPINE_PARENT_ID") or "").strip()
    if par:
        return par
    return "pid-%d" % os.getpid()


def _owner_load():
    try:
        with open(OWNERF, encoding="utf-8") as f:
            d = json.load(f)
        w = d.get("windows") if isinstance(d, dict) else None
        if not isinstance(w, dict):
            return {}
        now = time.time()
        keep, dead = {}, 0
        for k, v in w.items():
            if not isinstance(v, dict):
                continue
            try:
                if now - float(v.get("at") or 0) > _owner_dead_keep(v):
                    dead += 1
                    continue
            except Exception:
                dead += 1
                continue
            keep[str(k)] = v
        if dead:
            _owner_save(keep)   # 顺手清死条目，别让文件越滚越大
        return keep
    except Exception:
        return {}


def _owner_save(w):
    try:
        tmp = OWNERF + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"windows": w}, f, ensure_ascii=False, indent=1)
        os.replace(tmp, OWNERF)
    except Exception:
        pass


def _owner_live(e, now=None):
    if not isinstance(e, dict) or not e.get("owner"):
        return False
    now = time.time() if now is None else now
    try:
        return (now - float(e.get("at") or 0)) <= float(e.get("ttl") or OWNER_TTL)
    except Exception:
        return False


def _owner_fg():
    try:
        import ctypes
        return int(ctypes.windll.user32.GetForegroundWindow() or 0)
    except Exception:
        return 0


def _owner_hwnd():
    """--window 片段（或 @fg/未给）-> hwnd；找不到返回 0（0 就不拦，交给后面的窗口守卫）"""
    w = str(arg("--window", "") or "").strip()
    if w and w.lower() != "@fg":
        try:
            lst = _win_list(w)
            if lst:
                for x in lst:
                    if x["title"].lower() == w.lower():
                        return int(x["hwnd"])
                return int(lst[0]["hwnd"])
        except Exception:
            return 0
        return 0
    return _owner_fg()


def _owner_guard(verb):
    """被别的存活 owner 占着 -> 返回拒绝 dict（rc=7）；否则 None（自己占则续期）"""
    hwnd = _owner_hwnd()
    if not hwnd:
        return None
    w = _owner_load()
    e = w.get(str(hwnd))
    if not _owner_live(e):
        return None
    owner = _owner_name()
    if owner and str(e.get("owner")) == owner:
        try:
            e["at"] = time.time()
            w[str(hwnd)] = e
            _owner_save(w)
        except Exception:
            pass
        return None
    now = time.time()
    remain = max(0, int(float(e.get("ttl") or OWNER_TTL) - (now - float(e.get("at") or 0))))
    why = "窗口被 %s 占用（剩 %ds）；要排队请用 POST /task" % (e.get("owner"), remain)
    try:
        with open(os.path.join(HERE, "反射日志.txt"), "a", encoding="utf-8") as _lf:
            _lf.write(time.strftime("%m-%d %H:%M:%S") + "  OWNER-BLOCK %s hwnd=%s owner=%s 剩%ds\n"
                      % (verb, hwnd, e.get("owner"), remain))
    except Exception:
        pass
    return {"ok": False, "code": "owner_busy", "owner": e.get("owner"), "hwnd": hwnd,
            "remaining_s": remain, "why": why, "moved": False,
            "hint": "叫它的会话 /release，或等 ttl 过期；归属表：" + OWNERF}


def _owner_peek(verb):
    """t31（P1）：排练（--dry）看得见锁——不 claim、不续期、不拦，只回报冲突。"""
    hwnd = _owner_hwnd()
    if not hwnd:
        return None
    w = _owner_load()
    e = w.get(str(hwnd))
    if not _owner_live(e):
        return None
    me = _owner_name()
    if me and str(e.get("owner")) == me:
        return None
    now = time.time()
    remain = max(0, int(float(e.get("ttl") or OWNER_TTL) - (now - float(e.get("at") or 0))))
    return {"owner": e.get("owner"), "remaining_s": remain, "hwnd": hwnd,
            "why": "窗口被 %s 占用（剩 %ds）；要排队请用 POST /task" % (e.get("owner"), remain)}


def run_motor(*args, timeout=120):
    _act = _motor_action(args)
    if _act in MOTOR_MOVING and stop_exists():
        _sb = json.dumps({"ok": False, "stopped": True, "action": _act, "motor": "stop-check",
                          "why": "STOP 文件存在（注入前最后一次检查，run_motor 拦下）",
                          "moved": False, "stop_file": STOPF}, ensure_ascii=False)
        try:
            with open(os.path.join(HERE, "反射日志.txt"), "a", encoding="utf-8") as _lf:
                _lf.write(time.strftime("%m-%d %H:%M:%S") + "  MOTOR-STOP " + _act + "（注入前检查）\n")
        except Exception:
            pass
        return 3, _sb
    if os.environ.get("SPINE_MOTOR") == "ps" or has("--ps-motor"):
        return run_ps(*args)
    global _SPINE_MOTOR
    if _SPINE_MOTOR is None:
        try:
            import importlib.util as _ilm
            _spm = _ilm.spec_from_file_location("spine_motor", os.path.join(HERE, "动作_本地.py"))
            _m = _ilm.module_from_spec(_spm)
            _spm.loader.exec_module(_m)
            _SPINE_MOTOR = _m
        except Exception as _e:
            _SPINE_MOTOR = False
            try:
                with open(os.path.join(HERE, "脊髓统-异常.log"), "a", encoding="utf-8") as _lf:
                    _lf.write("%s 本地动作层加载失败，退回 动作.ps1: %s\n"
                              % (time.strftime("%Y-%m-%d %H:%M:%S"), str(_e)[:200]))
            except Exception:
                pass
    if not _SPINE_MOTOR:
        return run_ps(*args)
    try:
        return _SPINE_MOTOR.run_cli(list(args))
    except Exception as _e:
        return 1, json.dumps({"ok": False, "why": "本地动作层异常：%s" % str(_e)[:200]}, ensure_ascii=False)

# 两种模式：fast=无脑快路（可逆、低风险）；careful=认真慢路（不可逆、对外）
# 规矩：对外发布/删东西/动账号/写文件 → 必须 careful；其余默认 fast
MODE = "careful" if "--careful" in sys.argv else ("fast" if "--fast" in sys.argv else "fast")

def arg(name, default=None):
    return sys.argv[sys.argv.index(name) + 1] if name in sys.argv else default

def has(flag): return flag in sys.argv

def status():
    import urllib.request
    out = {"ok": True, "gate": False, "service": False, "elements": 0, "models": {}}
    rc, blob = run_motor("-Action", "probe")
    out["gate"] = ("gate ok=True" in blob) or ('"gate": true' in blob) or ('"ok": true' in blob and '"gate"' in blob)
    try:
        st = json.loads(urllib.request.urlopen("http://127.0.0.1:8811/status", timeout=5).read().decode())
        out["service"] = bool(st.get("ok")); out["interfaces"] = list((st.get("interfaces") or {}).keys())
    except Exception as e:
        out["service_error"] = str(e)[:80]
    try:
        le = json.load(open(os.path.join(HERE, "学习到的元素.json"), encoding="utf-8"))
        items = le.get("items", [])
        out["elements"] = len(items)
        out["mode"] = MODE
        out["disabled"] = sum(1 for i in items if i.get("disabled"))
    except Exception: pass
    try:
        _vp = os.path.join(HERE, "VERSION")
        if os.path.exists(_vp):
            out["spine_version"] = open(_vp, encoding="utf-8").read().strip()
        # 2026-11-23.7：status 直接带「最近的变更」，只看版本号不知道改了什么（她 23:53 要的）
        # 规则复用 发布.py，避免两套解析；读不到就算了，不能因为状态行拖挂 status
        try:
            import importlib.util as _ilu
            _sp = _ilu.spec_from_file_location("spine_release", os.path.join(HERE, "发布.py"))
            _m = _ilu.module_from_spec(_sp)
            _sp.loader.exec_module(_m)
            _head, _date = _m.latest_entry()
            if _head:
                out["spine_latest"] = _head[:100]
                if _date:
                    out["spine_latest_date"] = _date
        except Exception as _e:
            out["spine_latest_error"] = str(_e)[:80]
    except Exception:
        pass
    for w, name in ((r"E:\models\OmniParser-v2\icon_detect\model.pt", "omni_icon"),
                    (os.path.join(BASE, "训练", "ui-detect", "det", "runs", "ui3", "weights", "best.pt"), "ui_detect")):
        out["models"][name] = os.path.exists(w)
    return 0, json.dumps(out, ensure_ascii=False)

def verify_target(box, seconds=0.4):
    """点击前确认：目标此刻还在（用 /perceive 的实时跟踪），不在就不点"""
    import urllib.request
    try:
        body = json.dumps({"seconds": seconds, "every": 0.2}).encode()
        req = urllib.request.Request("http://127.0.0.1:8811/perceive", data=body,
                                     headers={"Content-Type": "application/json"})
        d = json.loads(urllib.request.urlopen(req, timeout=60).read().decode())
    except Exception as e:
        return False, "perceive 不可用：" + str(e)[:60]
    x, y, w, h = box
    for tr in d.get("tracks", []):
        b = tr.get("last_box") or []
        if len(b) != 4: continue
        ix = max(0, min(x + w, b[0] + b[2]) - max(x, b[0]))
        iy = max(0, min(y + h, b[1] + b[3]) - max(y, b[1]))
        inter = ix * iy
        if inter > 0.4 * min(w * h, b[2] * b[3]):
            return True, "跟踪命中 %s(%s)" % (tr.get("id"), tr.get("kind"))
    return False, "跟踪里没有这个目标（可能被盖住/已消失）"

def fg_title():
    """前台窗口标题（用来只截那一块，8.7s → 1s 的关键）"""
    try:
        import ctypes
        from ctypes import wintypes
        u = ctypes.windll.user32
        h = u.GetForegroundWindow()
        n = u.GetWindowTextLengthW(h)
        if not n: return ""
        buf = ctypes.create_unicode_buffer(n + 1)
        u.GetWindowTextW(h, buf, n + 1)
        return buf.value.strip()
    except Exception:
        return ""


_FOCUS_EMPTY_OK = False   # 2026-11-29：这次置前是「前台为空、按落点命中确认」的，不是真的抢到前台


def _point_hits_window(hwnd, title):
    """前台为空时的替代判据：目标可见、没最小化、它的中心点落下去命中的就是它自己。
    不看 GetForegroundWindow（那时它恒为 0），只看「点得到吗」。UWP 会包一层
    ApplicationFrameHost，所以从命中窗口往上爬几层，比标题也比进程。"""
    try:
        import ctypes
        from ctypes import wintypes
        u = ctypes.windll.user32
        h = ctypes.c_void_p(int(hwnd))
        if not hwnd or not u.IsWindow(h):
            return False, "句柄无效"
        if not u.IsWindowVisible(h):
            return False, "窗口不可见"
        if u.IsIconic(h):
            return False, "窗口最小化"
        r = wintypes.RECT()
        if not u.GetWindowRect(h, ctypes.byref(r)):
            return False, "拿不到窗口矩形"
        px, py = (r.left + r.right) // 2, (r.top + r.bottom) // 2
        u.WindowFromPoint.argtypes = [wintypes.POINT]
        u.WindowFromPoint.restype = ctypes.c_void_p
        u.GetAncestor.argtypes = [ctypes.c_void_p, wintypes.UINT]
        u.GetAncestor.restype = ctypes.c_void_p
        hit = u.WindowFromPoint(wintypes.POINT(px, py))
        if not hit:
            return False, "落点没有窗口"

        def _wtitle(hh):
            n = u.GetWindowTextLengthW(ctypes.c_void_p(int(hh)))
            if not n:
                return ""
            b = ctypes.create_unicode_buffer(n + 1)
            u.GetWindowTextW(ctypes.c_void_p(int(hh)), b, n + 1)
            return b.value

        def _pid(hh):
            p = wintypes.DWORD()
            u.GetWindowThreadProcessId(ctypes.c_void_p(int(hh)), ctypes.byref(p))
            return int(p.value)

        cur, seen = hit, 0
        while cur and seen < 8:
            t = _wtitle(cur)
            if title.lower() in t.lower():
                return True, "中心点命中 %r" % t[:30]
            cur = u.GetAncestor(cur, 1)   # GA_PARENT
            seen += 1
        if _pid(hit) and _pid(hit) == _pid(hwnd):
            return True, "中心点命中同进程窗口"
        return False, "中心点落在 %r 上" % (_wtitle(hit)[:30] or "无标题窗口")
    except Exception as e:
        return False, "判定异常：%s" % str(e)[:60]


def hwnd_is_target(h, want):
    """这个句柄是不是 want 指的那扇窗口：比标题、比句柄、比窗口树（UWP 内外两层）。"""
    try:
        if not want or not h:
            return False
        import ctypes as _ch
        _u = _ch.windll.user32
        if int(h) == int(_u.GetForegroundWindow()) and str(want).lower() in (fg_title() or "").lower():
            return True
        _h = int(_hwnd_for_title(want) or 0)
        if not _h:
            try:
                _tw, _ = _target_mod().pick_window(want)
            except Exception:
                _tw = None
            _h = int((_tw or {}).get("hwnd") or 0)
        if not _h:
            return False
        return int(_h) == int(h) or int(_u.GetAncestor(_h, 2)) == int(_u.GetAncestor(h, 2))
    except Exception:
        return False


def fg_is_target(want):
    """前台是不是这扇窗口：先比标题片段，再比句柄（--window 给进程名/类名时标题对不上）。"""
    try:
        if not want:
            return True
        if str(want).lower() in (fg_title() or "").lower():
            return True
        import ctypes as _cf
        return hwnd_is_target(int(_cf.windll.user32.GetForegroundWindow()), want)
    except Exception:
        return False


def focus_window(title):
    """2026-11-19：SetForegroundWindow 常失败，用最小化→还原把窗口真拉到前台"""
    global _FOCUS_EMPTY_OK
    _FOCUS_EMPTY_OK = False
    try:
        import ctypes, time as _t
        from ctypes import wintypes
        u = ctypes.windll.user32
        u.SetProcessDPIAware()
        found = []
        EnumProc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        def cb(h, l):
            if u.IsWindowVisible(h):
                n = u.GetWindowTextLengthW(h)
                if n:
                    b = ctypes.create_unicode_buffer(n + 1)
                    u.GetWindowTextW(h, b, n + 1)
                    if title.lower() in b.value.lower():
                        found.append(h)
            return True
        u.EnumWindows(EnumProc(cb), 0)
        if not found:
            # 标题不中时再按进程名/窗口类名认一次：Win11 记事本标题是「无标题 - 记事本」，
            # 交接文档和验收里写的却是 --window Notepad（2026-11-30 实测：resolve 认得、focus 认不得）。
            try:
                _tw, _ = _target_mod().pick_window(title)
            except Exception:
                _tw = None
            if _tw and _tw.get("hwnd"):
                found.append(int(_tw["hwnd"]))
            else:
                return False, "找不到窗口"
        # 2026-11-29：同一标题常命中多个窗口——UWP「设置」是 ApplicationFrameWindow + CoreWindow 两层，
        # 两层都叫「设置」，先命中的若是 CoreWindow，单独还原它什么都不会发生（实测：还原后仍是 158×26 的最小化桩）。
        # 所以先排序（没最小化的优先、面积大的优先），再逐个试。
        def _area(hh):
            _r = wintypes.RECT()
            if u.GetWindowRect(hh, ctypes.byref(_r)):
                return max(0, _r.right - _r.left) * max(0, _r.bottom - _r.top)
            return 0
        order = sorted(found, key=lambda x: (bool(u.IsIconic(x)), -_area(x)))
        h = order[0]
        if u.IsIconic(h):
            # 最小化的窗口 SetForegroundWindow 只亮任务栏、窗口不动（rect 还是 -32000）：
            # 先 SW_RESTORE 还原，再往后走置前。
            u.ShowWindow(h, 9)
            _t.sleep(0.15)
            if u.IsIconic(h) and len(order) > 1:
                for _h in order[1:]:
                    if not u.IsIconic(_h):
                        h = _h
                        break
        if u.GetForegroundWindow() == h:
            return True, "已在前台"
        # 2026-11-29 流畅优先（她要求「操作不卡壳不变形」）：先试两条不闪的路——
        # 直接 SetForegroundWindow、ALT 轻敲 + 挂前台线程。原来一上来就「最小化 DSH + 最小化还原目标」，
        # 每点一下屏幕就抽两下，看着像卡壳/变形。这两条不成再走最小化。
        def _fg_is(_hh, _limit=0.18):
            _end2 = _t.time() + _limit
            while _t.time() < _end2:
                if u.GetForegroundWindow() == _hh:
                    return True
                _t.sleep(0.02)
            return u.GetForegroundWindow() == _hh
        u.SetForegroundWindow(h)
        if _fg_is(h):
            return True, "SetForegroundWindow 置前成功（无闪）"
        for _try in range(2):
            u.keybd_event(0x12, 0, 0, 0)
            u.keybd_event(0x12, 0, 2, 0)
            _t.sleep(0.04)
            _fg2 = u.GetForegroundWindow()
            _tid_cur = ctypes.windll.kernel32.GetCurrentThreadId()
            _tid_fg = u.GetWindowThreadProcessId(_fg2, None) if _fg2 else 0
            if _tid_fg:
                u.AttachThreadInput(_tid_cur, _tid_fg, True)
            u.BringWindowToTop(h)
            if _tid_fg:
                u.AttachThreadInput(_tid_cur, _tid_fg, False)
            u.SetForegroundWindow(h)
            if _fg_is(h, 0.15):
                return True, "ALT 挂线程置前成功（无闪）"
        # 2026-11-20 剪辑师实测：DSH 自己会抢前台，把脊髓的点击全截走（focus_after 一直是 DSH）。
        # 对策：目标不是前台时，若前台是 DSH，先把它最小化让开，再激活目标。
        _fg = u.GetForegroundWindow()
        if _fg and _fg != h:
            _n = u.GetWindowTextLengthW(_fg)
            _b = ctypes.create_unicode_buffer(_n + 1)
            u.GetWindowTextW(_fg, _b, _n + 1)
            if "deepseek harness" in _b.value.lower():
                u.ShowWindow(_fg, 6)   # SW_MINIMIZE：让开，别让它截点击
                _t.sleep(0.12)
        # 2026-11-24 提速：原来是四段固定 sleep（约 1.75 秒）不管成没成。
        # 改成「做完就轮询 GetForegroundWindow（20ms 一步、上限 400ms）」，成功即返回。
        def _wait_fg(limit_ms, hh=None):
            _target = hh if hh is not None else h
            _end = _t.time() + limit_ms / 1000.0
            while _t.time() < _end:
                if u.GetForegroundWindow() == _target:
                    return True
                _t.sleep(0.02)
            return u.GetForegroundWindow() == _target
        u.ShowWindow(h, 6)
        _t.sleep(0.06)
        u.ShowWindow(h, 9)
        if _wait_fg(250):
            return True, "最小化→还原置前成功"
        u.SetForegroundWindow(h)
        if _wait_fg(400):
            return True, "SetForegroundWindow 置前成功"
        # 2026-11-28.50：Qt（钉钉）这类窗口在「前台锁」下 SetForegroundWindow 会被系统忽略。
        # 三步兜底：ALT 轻敲解锁 → 挂前台线程 → 置顶抖动，再等一次。
        for _try in range(2):
            u.keybd_event(0x12, 0, 0, 0)   # ALT down
            u.keybd_event(0x12, 0, 2, 0)   # ALT up
            _t.sleep(0.05)
            _fg2 = u.GetForegroundWindow()
            _tid_cur = ctypes.windll.kernel32.GetCurrentThreadId()
            _tid_fg = u.GetWindowThreadProcessId(_fg2, None) if _fg2 else 0
            if _tid_fg:
                u.AttachThreadInput(_tid_cur, _tid_fg, True)
            u.BringWindowToTop(h)
            u.SetWindowPos(h, -1, 0, 0, 0, 0, 0x0003)  # HWND_TOPMOST, no move
            u.SetWindowPos(h, -2, 0, 0, 0, 0, 0x0003)  # HWND_NOTOPMOST
            u.SetForegroundWindow(h)
            if _tid_fg:
                u.AttachThreadInput(_tid_cur, _tid_fg, False)
            if _wait_fg(500):
                return True, "兜底置前成功（ALT+AttachThreadInput）"
        # 2026-11-29：同标题的其它窗口再试一轮（UWP 的 frame 与 CoreWindow 只认其中一个）
        for _h2 in order:
            if int(_h2) == int(h):
                continue
            try:
                if u.IsIconic(_h2):
                    u.ShowWindow(_h2, 9)
                    _t.sleep(0.25)
                u.SetForegroundWindow(_h2)
            except Exception:
                pass
            if _wait_fg(400, _h2):
                return True, "换同标题窗口置前成功（%s）" % hex(int(_h2))
        _fgh = u.GetForegroundWindow()
        if not _fgh:
            # 2026-11-29：前台为空（桌面没有活动窗口）时，「hwnd == 前台」永远不成立，
            # 可目标明明已经可见、能点——这时候按落点命中判定，别死等一个不存在的前台。
            _okp, _whyp = _point_hits_window(h, title)
            if _okp:
                _FOCUS_EMPTY_OK = True
                return True, "前台为空（没有活动窗口），但目标在顶层且%s" % _whyp
        return False, "置前失败（GetForegroundWindow 仍不是目标；可能被前台锁挡住；前台=%s）" % (hex(int(_fgh)) if _fgh else "0/空")
    except Exception as e:
        return False, "置前异常：%s" % str(e)[:60]


# ==== 键盘路径（2026-11-20 修：资源管理器里 Ctrl+L 不生效）====
# 诊断：key → 动作.ps1 -Action key → 输入序列.ps1 Human-Key → SendKeys.SendWait。
# SendKeys **没有窗口参数**，它把键打进「当前前台窗口的焦点控件」——谁在前台、谁有焦点，它一概不管，
# 而 Human-Key 只写一行 "KEY ^L" 就算完，于是日志能证明「我发了 ^L」，证明不了「它到了地址栏」。
# 这次实测两件事：
#   1) 本文件 126-137 行的注释已经写明 DSH 会抢前台 —— 抢走之后 SendKeys 打的是 DSH，不是资源管理器；
#   2) 就算打中了资源管理器，焦点还在列表（ListItemControl）上，^L 是框架级加速键，
#      没落在编辑框上时经常被子控件吞掉；同一轮里可靠拿到 EditControl:地址栏 的办法是鼠标点地址栏。
# 所以可靠做法不是「再发一遍 ^L」，而是：先把焦点落到地址栏编辑框（UIA SetFocus，不行就点它），
# 回读焦点确认是 Edit 再发键；全程把焦点前后写进返回，不报假成功。
def _dpi():
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            import ctypes
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def _uia():
    import uiautomation as _ua
    _ua.SetGlobalSearchTimeout(0.8)
    return _ua


def focused_rect():
    """当前焦点控件的矩形与描述，形如 ((l,t,r,b), 'EditControl:发消息或创建任务')。
    2026-11-22（#48d0ac 四）：Chromium/Electron 的网页画布在 UIA 里是 GroupControl，
    真正的输入框是焦点控件 EditControl——所以「点没点中输入框」要靠落点是否在焦点控件矩形里，
    不能只看 control_at 的类型。"""
    try:
        c = _uia().GetFocusedControl()
        if not c:
            return None, None
        info = ((c.ControlTypeName or "") + ":" + (c.Name or ""))[:60]
        try:
            r = c.BoundingRectangle
            rect = (int(r.left), int(r.top), int(r.right), int(r.bottom))
        except Exception:
            rect = None
        return rect, info
    except Exception:
        return None, None


def point_in_rect(rect, x, y, pad=2):
    if not rect:
        return False
    l, t, r, b = rect
    return (l - pad) <= x <= (r + pad) and (t - pad) <= y <= (b + pad)


def focused_info():
    """当前焦点控件，形如 'EditControl:地址栏'。用它证明「键发给了谁」。"""
    try:
        c = _uia().GetFocusedControl()
        if not c:
            return None
        return ((c.ControlTypeName or "") + ":" + (c.Name or ""))[:60]
    except Exception:
        return None


def _read_ui_text(maxlen=4000):
    """读当前焦点控件里的文字。返回 (text, engine, info)；读不到时 text=None、engine 是原因。
    2026-11-28（A2）：type 只能证明发出去了，读回才能证明落进去了。
    顺序：TextPattern（Document/编辑区全文）→ ValuePattern（Edit/input 的 Value）；
    不读剪贴板——^a^c 会动键盘、污染她的剪贴板，留给调用方决定。
    """
    info = None
    try:
        c = _uia().GetFocusedControl()
        if not c:
            return None, "no_focus", None
        info = ((c.ControlTypeName or "") + ":" + (c.Name or ""))[:60]
        for _ in range(6):
            if not c:
                break
            try:
                tp = c.GetTextPattern()
                if tp:
                    t = tp.DocumentRange.GetText(maxlen)
                    if t is not None:
                        return t, "textpattern", info
            except Exception:
                pass
            try:
                vp = c.GetValuePattern()
                if vp:
                    v = vp.Value
                    if v is not None:
                        return v, "valuepattern", info
            except Exception:
                pass
            try:
                c = c.GetParentControl()
            except Exception:
                break
    except Exception as e:
        return None, "uia_error:%s" % str(e)[:80], info
    return None, "no_text_pattern", info


def _de_gap(s):
    return "".join(ch for ch in (s or "") if not ch.isspace())


def _match_text(text, want, exact):
    """先按原样比；不中再去空白比一次——Windows OCR 对中文按字加空格（「脊 髓」）。"""
    a, b = text or "", want or ""
    if exact:
        if a.strip() == b.strip() or _de_gap(a) == _de_gap(b):
            return True, 0
        return False, -1
    w = a.find(b)
    if w >= 0:
        return True, w
    fb = _de_gap(b)
    if fb and fb in _de_gap(a):
        head = b[:1]
        return True, (a.find(head) if head and head in a else 0)
    return False, -1


def _scan_window_text(window_title="", want="", limit=14):
    """找不到就扫一眼：把窗口里 OCR 认得出的字摊开，别让调用方对着「没有同名元素」盲猜。
    2026-11-29 她原话「找不到可以先看或者扫描，还有试错」。
    跟 _ocr_resolve 的区别：这个是列出全部候选（不判定命中），给人和模型挑。"""
    try:
        import 识屏 as _OCR
        import 目标 as _T
    except Exception as e:
        return None, {"err": "OCR 模块不可用：%s" % e}
    w, why = _T.pick_window(window_title or "")
    if not w:
        return None, {"err": "找不到窗口：%s" % why}
    items, meta = _OCR.ocr_box(w["rect"], hwnd=w.get("hwnd"))
    if items is None:
        return None, {"err": "OCR 识别失败：%s" % meta}
    if want:
        # 有共同字的排前面：她找「文件」时，先把含「文/件」的行递到眼前
        _ws = set(str(want))
        items = sorted(items, key=lambda x: (-len(set(x["text"]) & _ws), x["box"][1], x["box"][0]))
    return items[:limit], meta


def _ocr_resolve(want, window_title="", exact=False):
    """最后一路：对窗口区域做本地 OCR，按「看得见的字」找落点（自绘区/canvas/图片字）。
    只读，不点不写。返回 (回执 dict 或 None, 失败原因)。
    2026-11-28 加：同花顺 K 线/盘口这类自绘区，UIA 和 CDP 都拿不到字，只能看屏幕。"""
    try:
        import 识屏 as _OCR
        import 目标 as _T
    except Exception as e:
        return None, "OCR 模块不可用：%s" % e
    w, why = _T.pick_window(window_title or "")
    if not w:
        return None, "找不到窗口：%s" % why
    # 2026-11-28.13 轨迹缓存：认过的字先验指纹，验过了直接给坐标（OCR 一次 2-4 秒，能省就省）
    try:
        import 轨迹 as _trace
        _hit = _trace.recall(w, want)
        if _hit:
            return {"contract": "spine-receipt/1", "window": w.get("title"), "want": want,
                    "layer": "trace", "source": "trace", "state": "ok",
                    "ok": True, "at": _hit["at"], "box": _hit["box"],
                    "hits": _hit["hits"], "anchor": _hit["anchor"], "ms": 0,
                    "note": "坐标来自轨迹缓存（窗口画面指纹验证过），不是这次重新识别的"}, None
    except Exception:
        pass
    hits, meta = _OCR.find_text(w["rect"], want, exact=exact, hwnd=w.get("hwnd"))
    if hits is None:
        return None, "OCR 识别失败：%s" % meta
    base = {"contract": "spine-receipt/1", "window": w.get("title"), "want": want,
            "ocr": meta, "layer": "ocr", "source": "ocr", "state": "ok"}
    if not hits:
        return None, "OCR 在这块区域没找到「%s」（识别到 %d 行）" % (want, (meta or {}).get("n", 0))
    h = hits[0]
    try:
        import 轨迹 as _trace2
        _trace2.remember(w, want, h["center"], h["box"], source="ocr")
    except Exception:
        pass
    base.update({"ok": True, "at": h["center"], "box": h["box"], "text": h["text"],
                 "score": h["score"], "n_hits": len(hits),
                 "note": "坐标来自屏幕 OCR，不是控件身份；不确定就先 --dry 看一眼"})
    if len(hits) > 1:
        base["candidates"] = [{"text": x["text"], "at": x["center"], "score": x["score"]}
                              for x in hits[:8]]
    return base, None


def verify_cmd():
    """verify --text <期望串> [--window <标题>] [--exact] [--by auto|uia|web]：回读文字，证明字真进去了。
    2026-11-28（A2 补）：以前只读「焦点控件」——网页（Edge/Electron）控件上常没有 TextPattern，
    一律 text_unreadable，等于对网页完全不可验。现在 auto：UIA 焦点 → CDP 正文（网页）。
    """
    _want = str(arg("--text", "") or "")
    if not _want:
        return 2, json.dumps({"ok": False, "reason": "empty_text",
                              "why": "verify 没有要核对的字（--text 为空）",
                              "hint": "写法：verify --window 标题 --text 期望出现的字"}, ensure_ascii=False)
    _win = str(arg("--window", "") or "")
    _by = str(arg("--by", "auto") or "auto").lower()
    _exact = has("--exact")
    t0 = time.time()
    engines = []
    text = None; engine = None; info = None
    fg = fg_title() or ""
    if _by in ("auto", "uia"):
        if _win and not fg_is_target(_win):
            engines.append({"engine": "uia", "skip": "foreground_not_target", "foreground": fg})
        else:
            text, engine, info = _read_ui_text()
            engines.append({"engine": engine, "focus": info})
    found, where = (False, -1)
    if text is not None:
        found, where = _match_text(text, _want, _exact)
    if not found and _by in ("auto", "web"):
        try:
            import 目标 as _T
            w, wwhy = _T.pick_window(_win) if _win else (None, "没给 --window")
            if not w:
                engines.append({"engine": "cdp-dom", "why": "按 --window「%s」找不到窗口：%s" % (_win, wwhy)})
            else:
                wt, wi = _T.web_text(w)
                if wt is None:
                    engines.append({"engine": "cdp-dom", "why": str(wi)[:160]})
                else:
                    text, engine, info = wt, "cdp-dom", wi
                    found, where = _match_text(text, _want, _exact)
                    engines.append({"engine": engine, "page": wi})
        except Exception as e:
            engines.append({"engine": "cdp-dom", "why": "%s:%s" % (e.__class__.__name__, str(e)[:100])})
    if not found and _by in ("auto", "ocr"):
        # 自绘区/图片字：UIA 和 CDP 都没有字，只能看屏幕（本地 OCR，不联网）
        try:
            import 识屏 as _OCR
            import 目标 as _T
            w, wwhy = _T.pick_window(_win) if _win else (None, "没给 --window")
            if not w:
                engines.append({"engine": "ocr", "why": "按 --window「%s」找不到窗口：%s" % (_win, wwhy)})
            else:
                items, ometa = _OCR.ocr_box(w["rect"], hwnd=w.get("hwnd"))
                if items is None:
                    engines.append({"engine": "ocr", "why": str(ometa)[:160]})
                else:
                    text = "\n".join(x["text"] for x in items)
                    engine, info = "ocr", {"ms": (ometa or {}).get("ms"), "lines": len(items)}
                    found, where = _match_text(text, _want, _exact)
                    engines.append({"engine": engine, "ocr": info})
                    if not found:
                        # Windows OCR 认不出计算器那种大字号数字（只读到 5 行），再用 RapidOCR 兜一次
                        items2, ometa2 = _OCR.ocr_box(w["rect"], hwnd=w.get("hwnd"), engine="rapid")
                        if items2:
                            t2 = "\n".join(x["text"] for x in items2)
                            f2, w2 = _match_text(t2, _want, _exact)
                            engines.append({"engine": "ocr-rapid",
                                            "ocr": {"ms": (ometa2 or {}).get("ms"), "lines": len(items2),
                                                    "found": bool(f2)}})
                            if f2:
                                text, engine, info, found, where = t2, "ocr-rapid", {"lines": len(items2)}, True, w2
        except Exception as e:
            engines.append({"engine": "ocr", "why": "%s:%s" % (e.__class__.__name__, str(e)[:100])})
    ms = int((time.time() - t0) * 1000)
    if text is None:
        return 1, json.dumps({"ok": False, "reason": "text_unreadable", "engine": engine,
                              "engines": engines, "ms": ms,
                              "why": "拿不到能核对的文字（试过 %d 条路）——不能证明也没法否认" % len(engines),
                              "hint": "网页用 --by web（要浏览器带 --remote-debugging-port）；原生窗口先 click 到真正的输入框"},
                             ensure_ascii=False)
    out = {"ok": bool(found), "found": bool(found), "expect": _want,
           "where": where, "len": len(text), "engine": engine, "focus": info,
           "engines": engines, "ms": ms, "preview": text[:120]}
    if not found:
        if _exact:
            out["reason"] = "text_mismatch"
            out["why"] = "全文不等于期望串（读到 %d 字，前 120 字：%r）" % (len(text), text[:120])
        else:
            out["reason"] = "text_not_found"
            out["why"] = "回读到的文字里没有期望串（读到 %d 字，前 120 字：%r）" % (len(text), text[:120])
        return 9, json.dumps(out, ensure_ascii=False)
    return 0, json.dumps(out, ensure_ascii=False)


DESKTOP_CLASSES = ("Progman", "WorkerW", "SHELLDLL_DefView", "SysListView32", "Shell_TrayWnd")


def window_at(x, y):
    """坐标落在哪个顶层窗口上。返回 (hwnd, class, title)。
    2026-11-21：队友实测「几何件在壁纸上给假候选，线上 9/10 落在记事本窗口外，
    不加断言点击会送到桌面」——点击前必须知道目标是不是一个真实窗口，而不是桌面。"""
    import ctypes
    from ctypes import wintypes

    class PT(ctypes.Structure):
        _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

    u = ctypes.windll.user32
    h = u.WindowFromPoint(PT(int(x), int(y)))
    if not h:
        return 0, "", ""
    root = u.GetAncestor(h, 2) or h  # GA_ROOT = 2
    cls = ctypes.create_unicode_buffer(256)
    u.GetClassNameW(root, cls, 256)
    n = u.GetWindowTextLengthW(root)
    buf = ctypes.create_unicode_buffer(n + 1)
    u.GetWindowTextW(root, buf, n + 1)
    return root, cls.value, buf.value


def is_desktop(win_class):
    c = win_class or ""
    return any(d in c for d in DESKTOP_CLASSES)


# 2026-11-22（吸收 Kimi 建议里真正有用的那半句）：候选中心点的控件类型校验。
# 我们原来只做 WindowFromPoint（查「是不是窗口」），没查「中心点上是什么控件」。
# 集合刻意宽松：真实界面上大量可点区域不是标准控件，硬拒会误伤正常点击。
# 2026-11-22（独立验收 #50477c 的批评，它说得对）：
# 上一版为了消除 P4 的「不一致」，把容器类（Pane/Window/Group/List/Image）也塞进了可点集合，
# 结果 type_clickable 恒为 true、--strict-type 在空白 Pane 上照样放行 → 这个闸等于没开。
# 现在改成**闭合的叶子集合**：只有「本体可点」的控件类型才算 true；
# 容器类一律 false。想点容器（网页空白、窗格）就别加 --strict-type。
CLICKABLE_TYPES = {
    "ButtonControl", "MenuItemControl", "ListItemControl", "TreeItemControl",
    "TabItemControl", "CheckBoxControl", "RadioButtonControl", "HyperlinkControl",
    "ComboBoxControl", "EditControl", "DocumentControl",
    "SplitButtonControl", "MenuItemBase", "ListItemBase",
}

# 2026-11-22（独立验收会话指出 type_clickable 区分度太低）：
# 容器类（Group/Pane/Window）被判 type_clickable=true 是合理的——点它内部也算点它，
# 但这也意味着「几乎任何位置都 true」，于是它**只能当粗筛，不能当安全判据**。
# 所以再给一个更有区分度的字段：is_leaf —— 这个坐标上是不是**叶子控件**（按钮/菜单项这类本体）。
LEAF_TYPES = {
    "ButtonControl", "MenuItemControl", "ListItemControl", "TreeItemControl",
    "TabItemControl", "CheckBoxControl", "RadioButtonControl", "HyperlinkControl",
    "ComboBoxControl", "EditControl", "TextControl", "ImageControl",
    "SplitButtonControl", "ListItemBase",
}


def _ctrl_rect(c):
    try:
        r = c.BoundingRectangle
        return (int(r.left), int(r.top), int(r.right), int(r.bottom))
    except Exception:
        return None


def _class_at_point(x, y):
    """2026-11-29：落点窗口的类名（走 window_at，避开 WindowFromPoint 的 DPI/结构体坑）。"""
    try:
        _w = window_at(int(x), int(y))
        return (_w[1] or "") if _w else ""
    except Exception:
        return ""


_UIA_SKIP_CLASSES = ("Engine", "UnityWndClass")   # Unity 游戏没有 UIA 树，钻它一次要 0.5~1.5s
_CUR_WIN_CLASS = ""   # guard_common 每次都写：这次操作落在什么类的窗口上


def _ctrl_at_deepest(x, y, depth=6):
    """从 ControlFromPoint 的控件往下钻到「包含该点、面积最小」的那一层。
    2026-11-22（#cddedc 剪辑线实测）：ControlFromPoint 在资源管理器详细列表里返回的是
    列表容器/首项，不是 (x,y) 真正压着的那一项——导致 control_before == control_after 的假失败。
    2026-11-29：Unity 窗口（类名 Engine）没有 UIA 树，GetChildren/GetNextSibling 每次 0.2~0.5s，
    一次 drag 四趟白等 2.3s——先按类名短路，直接返回 None（判定本来也只会得到 WindowControl）。"""
    if _CUR_WIN_CLASS in _UIA_SKIP_CLASSES or _class_at_point(x, y) in _UIA_SKIP_CLASSES:
        return None
    u = _uia()
    c = u.ControlFromPoint(int(x), int(y))
    if not c:
        return None
    best = c
    for _ in range(depth):
        try:
            kids = best.GetChildren() or []
        except Exception:
            break
        pick = None
        pick_area = None
        for k in kids:
            r = _ctrl_rect(k)
            if not r:
                continue
            l, t, rr, b = r
            if not (l <= x <= rr and t <= y <= b):
                continue
            area = max(1, (rr - l) * (b - t))
            if pick_area is None or area < pick_area:
                pick, pick_area = k, area
        if pick is None:
            break
        best = pick
    return best


def control_chain_at(x, y, depth=6):
    """从「落点上的控件」一路往下到最深的子控件，返回 ["类型:名字", ...]。
    2026-11-22（#cddedc）：单看最深一层会被按钮里的 Text 标签骗（点按钮最深是 TextControl:7，
    而焦点落在 ButtonControl:七）；单看最浅一层会把容器里换项当成「没变」。
    判定要用整条链——焦点只要落在这条链上就算点中，链变了就算身份变了。"""
    if _CUR_WIN_CLASS in _UIA_SKIP_CLASSES or _class_at_point(x, y) in _UIA_SKIP_CLASSES:
        return []
    try:
        u = _uia()
        c = u.ControlFromPoint(int(x), int(y))
        if not c:
            return []
        chain = []
        best = c
        for _ in range(depth):
            chain.append("%s:%s" % (best.ControlTypeName, (best.Name or "")[:24]))
            try:
                kids = best.GetChildren() or []
            except Exception:
                break
            pick = None
            pick_area = None
            for k in kids:
                r = _ctrl_rect(k)
                if not r:
                    continue
                l, t, rr, b = r
                if not (l <= x <= rr and t <= y <= b):
                    continue
                area = max(1, (rr - l) * (b - t))
                if pick_area is None or area < pick_area:
                    pick, pick_area = k, area
            if pick is None:
                break
            best = pick
        return chain
    except Exception:
        return []


def control_at(x, y):
    """这个坐标上现在是哪个控件（"类型:名字"）。点完用它判断「点到的东西变了没有」。
    2026-11-22：改为钻到最深一层（容器 → 具体项/按钮），否则同一容器里换项会被当成「没变」。"""
    try:
        c = _ctrl_at_deepest(int(x), int(y))
        if not c:
            return None
        return "%s:%s" % (c.ControlTypeName, (c.Name or "")[:24])
    except Exception:
        return None


def _last_json(blob):
    """从 ps1 的一堆输出里挑最后一行 JSON。"""
    for line in reversed((blob or "").splitlines()):
        s = line.strip()
        if s.startswith("{") and s.endswith("}"):
            try:
                return json.loads(s)
            except Exception:
                continue
    return {"ok": False, "raw": (blob or "")[-160:]}


def is_edit(info):
    return bool(info) and ("Edit" in info or "Document" in info)


def find_address_bar(win_title):
    """在窗口里找地址栏编辑框（Win11 资源管理器：EditControl, Name='地址栏', AutomationId='1001'）。"""
    if not win_title:
        return None
    try:
        ua = _uia()
        win = ua.WindowControl(searchDepth=1, SubName=win_title)
        if not win.Exists(1, 1):
            return None
        for kw in ({"Name": "地址栏"}, {"AutomationId": "1001"}):
            try:
                c = win.EditControl(**kw)
                if c.Exists(1, 1):
                    return c
            except Exception:
                pass
        try:
            c = win.EditControl(searchDepth=12, RegexName=r"地址|Address")
            if c.Exists(1, 1):
                return c
        except Exception:
            pass
        return None
    except Exception:
        return None


def focus_control(ctl):
    """UIA SetFocus，并回读焦点确认真落上了。"""
    try:
        ctl.SetFocus()
        time.sleep(0.25)
        return is_edit(focused_info())
    except Exception:
        return False


def click_in_control(ctl, fx=0.55, fy=0.5):
    """点控件内部某相对位置。地址栏点靠右一点（0.55），避开左边图标和已选中的文字 ——
    实测这条路径能稳定拿到 EditControl:地址栏。"""
    try:
        r = ctl.BoundingRectangle
        if not r:
            return False, 0, 0
        w, h = r.right - r.left, r.bottom - r.top
        if w < 4 or h < 4:
            return False, 0, 0
        x, y = int(r.left + w * fx), int(r.top + h * fy)
        rc, _blob = run_motor("-Action", "click", "-X", str(x), "-Y", str(y))
        return rc == 0, x, y
    except Exception:
        return False, 0, 0


def key_cmd():
    """key 动词：保证「谁在前台、谁有焦点」，再发键；地址栏类目标不靠 ^L 加速键。"""
    keys = arg("--keys", "")
    # 2026-11-26（剪辑师实测 BUG 2）：不给 --keys 时 sent 为空却 ok:true —— 同「空动作报成功」。
    if not str(keys or "").strip():
        return 2, json.dumps({"ok": False, "reason": "empty_keys", "sent": "",
                              "why": "key 没有要发的键（--keys 为空）：一个键都没发，不算成功",
                              "hint": "写法：key --window <标题> --keys ENTER / ^s / ctrl+shift+s"}, ensure_ascii=False)
    want_window = arg("--window", "")
    _dpi()
    win = want_window or fg_title()
    _dry0 = has("--dry")
    _would_focus = None
    # 0) 2026-11-28.45：key 必须知道发给谁。
    # 以前不带 --window 就打给「当时的前台」——实测 alt+n 落进 DSH 输入框（干净会话踩的）。
    _kw = arg("--window", "") or arg("--name", "")
    if not _kw and not has("--fg"):
        return 2, json.dumps({
            "ok": False, "reason": "missing_window",
            "why": "key 必须给 --window（键会发给前台，前台可能不是你想的那个窗口）",
            "next": "带上目标窗口标题；确实要发给当前前台就显式加 --fg",
            "next_cmd": "python 脊髓统.py key --window <标题片段> --keys %r" % (arg("--keys", "") or "ENTER"),
        }, ensure_ascii=False)
    # 1) 前台守卫：SendKeys 只打前台。前台不是目标窗口就拒绝 —— 键打进别人窗口比按错更糟。
    #    2026-11-23（t5 F7）：--dry 不置前，只回报 would_focus（干跑连她的前台都不能动）。
    if want_window:
        fg = fg_title() or ""
        if want_window.lower() not in fg.lower():
            if _dry0:
                _would_focus = want_window
            else:
                focus_window(want_window)
                time.sleep(0.2)
                fg = fg_title() or ""
        if (not _dry0) and want_window.lower() not in fg.lower():
            return 1, json.dumps({"ok": False, "why": "前台不是目标窗口，拒绝发键（键会打进别人窗口）",
                                  "want": want_window, "foreground": fg,
                                  "hint": "先 spine focus --window，或核对窗口标题"}, ensure_ascii=False)
    f0 = focused_info()
    mark("前台闸", True, window=win)
    # 2026-11-23（动作模型落地）：key 原来没有 --dry，plan run --dry 一步步传下 --dry 时
    # 键照样真发（实测干跑把 F3 打进了她的行情窗口）。--dry 必须一个键都不发，
    # 连 addressbar 的鼠标点击也不能做。
    if _dry0:
        _drd = {"ok": True, "dry": True, "keys": keys, "window": win,
                "focus": f0, "would_send": keys,
                "why": "--dry：只判前台与焦点，没有发键"}
        if _would_focus:
            _drd["would_focus"] = _would_focus
        _drd = _stamp_handle(_drd)
        return 0, json.dumps(_drd, ensure_ascii=False)
    norm = (keys or "").strip().lower().replace(" ", "")
    # 2026-11-28.44：SendKeys 的修饰前缀（!Alt ^Ctrl +Shift）原来被当普通字符打进正文
    # （实测 !{F4} 把「!」打进记事本）。这里统一翻成 ctrl+/alt+/shift+ 写法。
    _sm = re.match(r"^([!^+]{1,3})(\{?[\w]+\}?)$", (keys or "").strip())
    if _sm:
        _mods = {"!": "alt+", "^": "ctrl+", "+": "shift+"}
        _base = _sm.group(2).strip("{}")
        _pre = "".join(_mods.get(ch, "") for ch in _sm.group(1))
        keys = _pre + _base
        norm = keys.strip().lower().replace(" ", "")
    want_addr = norm in ("^l", "ctrl+l", "l+ctrl", "{ctrl}l")
    want_edit = want_addr or has("--ensure-edit")
    method, addr = "sendkeys", None
    if want_edit:
        addr = find_address_bar(win)
        if addr is not None:
            if focus_control(addr):
                method = "uia-setfocus"
            else:
                _ok, _x, _y = click_in_control(addr, 0.55, 0.5)
                if _ok:
                    method = "click-addressbar"
            time.sleep(0.2)
    f1 = focused_info()
    mark("焦点", is_edit(f1), focus=f1)
    # 2) 只有「^L 且焦点已经被我们落到地址栏」才算完成：目标状态（地址栏进入输入态）已经达成，
    #    再发一遍 ^L 反而会把它切回去（Win11 的 ^L 是切换语义）。
    #    注意不覆盖 --ensure-edit 的普通按键：那种情况只是要求「发键前先有个编辑框有焦点」，键还是要发。
    if want_addr and is_edit(f1) and method != "sendkeys":
        _edit_ready = True
        try:
            _edit_ready = bool(addr is not None and addr.GetValuePattern() is not None)
        except Exception:
            _edit_ready = True
        mark("回读焦点", True, method=method)
        return 0, json.dumps({"ok": True, "sent": "", "method": method, "edit_ready": _edit_ready,
                              "focus_before": f0, "focus_after": f1, "window": win,
                              "why": "焦点已在地址栏编辑框，不再发 ^L（避免把地址栏切回非编辑态）；要输入请接着 spine type"},
                             ensure_ascii=False)
    # 3) 其余键照发，但要报「发给了谁」
    rc2, b2 = run_motor("-Action", "key", "-Keys", keys)
    mark("发键", rc2 == 0, keys=keys)
    if rc2 == 6:
        return 6, json.dumps({"ok": False, "why": "lock_blocked：另一个进程正在驱动（脊髓锁 15s）"}, ensure_ascii=False)
    time.sleep(0.25)
    f2 = focused_info()
    # 2026-11-21 修（D4）：键发出去 != 键落到了。被全局热键截走时焦点会跳到别的窗口/控件，
    # 那时原来也报 ok:true（实测 Ctrl+A 被钉钉截图热键截走、输入框一个字没删）。
    # 判据：发键前后焦点控件类型必须一致；换了类型就判「没落到」，并把前后焦点写进回执。
    def _ctype(s):
        return (s or "").split(":", 1)[0].strip()
    focus_kept = (not f0) or (_ctype(f0) == _ctype(f2))
    # 2026-11-21 修（D4 残留，我手测发现）：焦点在同一类控件上时，键"发出去了"仍被报 ok:true。
    #  实测：焦点在工具栏 ButtonControl:列表 上按 {END}，回执 ok:true/focus_kept:true，
    #  但一个字都没落进文本。焦点前后同类型 => 原来的判据看不到"键根本没进编辑区"。
    #  新判据：文本编辑类键（单字符 / ^a^c^v^x^z / 方向 / Home/End / Backspace/Delete）
    #  要求发键前焦点就在可输入控件里；不在就判没落到，并报当前焦点。
    #  不含 ENTER/TAB/ESC/F1-12/Space：那些本来就该打在按钮和菜单上。
    _edit_key = bool(re.fullmatch(r"(\^[acvxz]|[a-z0-9]|\{(home|end|left|right|up|down|backspace|delete)\})", norm))
    _focus_editable = is_edit(f0) if f0 else None
    out = {"ok": rc2 == 0 and focus_kept, "sent": keys, "method": method,
           "focus_before": f0, "focus_after": f2, "focus_kept": focus_kept,
           "focus_editable": _focus_editable, "text_key": _edit_key,
           "window": win, "note": b2[-120:]}
    if _edit_key and _focus_editable is False:
        out["ok"] = False
        out["why"] = "焦点不在可输入控件（当前 " + str(f0) + "）：这是文本编辑类键，打不进任何输入框，不算落到目标上"
    if rc2 == 0 and not focus_kept:
        out["why"] = "键发出去了但焦点变了（" + _ctype(f0) + " → " + _ctype(f2) + "）：可能被全局热键截走或目标窗口失焦，不算落到目标上"
    if want_addr:
        out["ok"] = (rc2 == 0) and is_edit(f2)
        if not out["ok"]:
            out["why"] = "发了 ^L 但焦点没进编辑框（键没到地址栏）：先 spine click 地址栏再 key，或直接 spine type"
    mark("回读焦点", bool(out.get("ok")), focus_after=f2)
    out = _stamp_handle(out)
    return rc2, json.dumps(out, ensure_ascii=False)


def snap_input_box(blob, kind):
    """2026-11-22（#48d0ac 四）：检测器给的 input_box 框可能整片偏下（实测 DSH 偏 58px，
    框中心落在输入框下方 → 点不进去）。当窗口里有可输入的焦点控件、且与候选框水平高度重叠时，
    用焦点控件矩形作为权威框插到第一位（src=focus_rect, score=1.0）。
    只在 kind 为空或 input_box 时做；焦点不在可输入控件上就原样返回。"""
    if kind and kind != "input_box":
        return blob
    try:
        d = json.loads(blob)
    except Exception:
        return blob
    if not isinstance(d, dict):
        return blob
    cands = d.get("candidates") or []
    rect, fi = focused_rect()
    if not rect or not is_edit(fi):
        return blob
    wl, wt, wr, wb = rect
    wwin = str(d.get("window") or "").replace("(printwindow)", "").strip()
    if wwin:
        cur = fg_title() or ""
        if wwin not in cur and cur not in wwin:
            return blob
    top = (cands[0].get("box") if cands else None) or [wl, wt, wr - wl, wb - wt]
    tl, tt, tw, th = top
    ov = max(0, min(wl + (wr - wl), tl + tw) - max(wl, tl))
    if tw <= 0 or ov / float(tw) < 0.6:
        return blob
    snapped = {"box": [wl, wt, wr - wl, wb - wt], "score": 1.0, "src": "focus_rect",
               "role": (fi or "").split(":", 1)[0], "text": (fi or "").split(":", 1)[1] if ":" in (fi or "") else ""}
    d["candidates"] = [snapped] + [c for c in cands if c.get("box") != snapped["box"]]
    d["snapped"] = {"why": ("焦点输入控件即输入区（没有其它候选，直接采用它）" if not cands
                             else "检测框与焦点输入控件水平重叠 %.0f%%，用焦点矩形校正" % (100.0 * ov / tw)),
                    "from": top, "to": snapped["box"]}
    # 2026-11-27（剪辑师实测：candidates 里有 DocumentControl score 1.0，回执却 ok:false +
    # 「没检测到符合输入框尺寸的控件」——「看见了却说没看见」，调用方只能绕回 elements）。
    # 这里补的是同一个输入控件：既然把它作为权威框插到第一位，ok/why 必须跟着改，否则前后自相矛盾。
    if not d.get("ok") or d.get("why"):
        _oldwhy = d.get("why")
        d["ok"] = True
        d.pop("why", None)
        d["why_fixed"] = ("原来报「%s」，但焦点输入控件就是输入区（%s），已按它返回 ok:true"
                          % (_oldwhy, (fi or "").split(":", 1)[0]) if _oldwhy else
                          "焦点输入控件就是输入区（%s），已按它返回 ok:true" % ((fi or "").split(":", 1)[0]))
    return json.dumps(d, ensure_ascii=False)


def see():
    kind = arg("--kind"); tpl = arg("--tpl")
    if tpl:
        rc, blob = run_py("手眼.py", "see", tpl)
    else:
        # 2026-11-19：默认只截前台窗口（整屏 12.5s → 窗口内 1.1s）
        win = arg("--window", "")
        if not win and not has("--full"):
            win = fg_title() or "@fg"
        # 2026-11-26（剪辑师实测报的）：窗口最小化时 printwindow 会截出一张 237x39 的废图
        # （offset [-32000,-32000]），然后 why 说「窗口里没检测到输入框」——把排查带向控件识别坏了的方向。
        # 最小化窗口根本没有可看的画面，直接拒，别截图。
        if win:
            try:
                _hsee = _hwnd_for_title(win.replace("(printwindow)", "").strip())
                if _hsee:
                    import ctypes as _ctsee
                    if _ctsee.windll.user32.IsIconic(int(_hsee)):
                        try:
                            import ctypes as _ctt
                            _bt = _ctt.create_unicode_buffer(256)
                            _ctt.windll.user32.GetWindowTextW(int(_hsee), _bt, 256)
                            _tsee = _bt.value or win
                        except Exception:
                            _tsee = win
                        return 2, json.dumps({
                            "ok": False, "reason": "window_minimized",
                            "window": win, "hwnd": int(_hsee),
                            "why": "窗口「%s」最小化中（IsIconic=true，offset [-32000,-32000]），没有可看的画面——"
                                   "要看得先还原（ShowWindow(hwnd,9) 或点任务栏），已拒绝、未截图、未移动鼠标" % _tsee,
                        }, ensure_ascii=False)
            except Exception as _esee:
                try:
                    with open(os.path.join(HERE, "脊髓统-异常.log"), "a", encoding="utf-8") as _lf:
                        _lf.write("%s SEE-MIN-CHECK-ERR %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), _esee))
                except Exception:
                    pass

        # 2026-11-27（剪辑师实测报的）：Chromium/Electron 窗口 printwindow 只能截到空白，
        # 回执又只说「建议改用 CDP」不给端口——读的人容易当成「脊髓做不了网页」，于是绕开脊髓写脚本。
        # 这里先问一次 CDP：有 page 就不截图，直接给端口 + 下一条命令。
        if win:
            _cdp, _cdpwhy = _cdp_for_window(win.replace("(printwindow)", "").strip())
            if _cdp:
                _pcmd = 'python 脊髓.py --info --window "%s"' % win
                return 2, json.dumps({
                    "ok": False, "reason": "use_cdp", "channel": "cdp",
                    "window": win, "cdp": _cdp,
                    "why": "窗口「%s」是 Chromium/Electron（页面「%s」在 CDP 端口 %d）——截图看不出网页结构，"
                           "这次没截图也没动鼠标。它只有走 CDP 才准：%s；点元素用 "
                           "脊髓统.py click --name \"<元素名>\" --window \"%s\"（同一条 CDP 路）"
                           % (win, _cdp.get("page") or "?", _cdp.get("port") or 0, _pcmd, win),
                    "next": [_pcmd,
                             'python 脊髓统.py find --name "<元素名>" --window "%s" --by web' % win,
                             'python 脊髓统.py click --name "<元素名>" --window "%s" --by web --dry' % win],
                    "note": "脊髓.py 是控制台，只有 --info/--window/--go/--pick/--port/--force，没有 --find；"
                            "按名字找/点走 脊髓统.py，且要显式 --by web（auto 不选网页层）。"
                            "前提：窗口已还原（最小化时 CDP 绑不上）；元素不在可视区时会先 scrollIntoView 再量。",
                }, ensure_ascii=False)

        _args = ["--kind", kind or "input_box"]
        if win:
            _args += ["--window", win]
        # 2026-11-19：优先打常驻服务（模型已预热，~220ms）；每次新起 Python 光加载权重就 2-3 秒
        rc, blob = 1, ""
        _rq = {"kind": kind or "input_box", "window": win,
               "models": ({"ui_detect": False, "omni_icon": False} if has("--no-model") else model_flags())}
        try:
            # 2026-11-26（死锁）：/locate2 走的是服务里同一个「单 worker 队列」——如果本函数本身就在
            # 那个 worker 里跑（SPINE_OWNER 有值 + __main__ 是 反射服务），发 HTTP 等于自己等自己，
            # 任务永远停在 queued。这种情形直接在当前线程调 job 函数，不走 HTTP。
            _am = sys.modules.get("__main__")
            _djob = getattr(_am, "_locate2_job", None)
            if _djob is not None and os.environ.get("SPINE_OWNER"):
                rc, blob = 0, json.dumps(_djob(_rq), ensure_ascii=False)
            else:
                import urllib.request as _ur
                _req = _ur.Request("http://127.0.0.1:8811/locate2", data=json.dumps(_rq).encode(),
                                   headers={"Content-Type": "application/json"})
                _resp = _ur.urlopen(_req, timeout=30).read().decode("utf-8", "replace")
                rc, blob = 0, _resp
        except Exception:
            rc, blob = run_py("脊髓2.py", "locate", *_args)
    if not tpl:
        # 2026-11-22（重启后自测发现）：指定窗口没找到时，snap 仍把「当前焦点输入框」（DSH 自己的）
        # 当成候选塞了进来——等于用别的窗口的控件冒充目标窗口。窗口没找到就不要再补。
        try:
            _probe = json.loads(blob)
        except Exception:
            _probe = None
        _no_win = isinstance(_probe, dict) and str(_probe.get("why", "")).startswith("找不到窗口")
        if not _no_win:
            blob = snap_input_box(blob, kind)
    _parsed = _parse_json_blob(blob) if isinstance(blob, str) else {}
    _psrc = ""
    try:
        _pc = (_parsed or {}).get("candidates") or []
        if _pc and isinstance(_pc[0], dict):
            _psrc = str(_pc[0].get("src") or "")
        if not _psrc:
            _psrc = ",".join(str(x) for x in ((_parsed or {}).get("used") or []))
    except Exception:
        pass
    mark("定位", ok=(bool((_parsed or {}).get("ok")) if isinstance(_parsed, dict) and "ok" in (_parsed or {}) else rc == 0),
         src=_psrc or None, n=len((_parsed or {}).get("candidates") or []) if isinstance(_parsed, dict) else None)
    # 2026-11-27：回执带一行 channel，一眼看出这窗走的是 CDP 还是 Win32 截图（剪辑师要求）
    try:
        _dch = json.loads(blob) if isinstance(blob, str) else None
        if isinstance(_dch, dict):
            _dch.setdefault("channel", "win32-printwindow")
            if _cdpwhy:
                _dch.setdefault("cdp_note", "没走 CDP：%s" % str(_cdpwhy)[:200])
            blob = json.dumps(_dch, ensure_ascii=False)
        else:
            _cdp_ok = None
    except Exception:
        pass
    if has("--click"):
        if MODE == "careful":
            # 慢路：先存底图，点完再验一次变化
            run_py("手眼.py", "stable", timeout=120)
        box = None
        # 2026-11-19 修：服务用 indent=2 输出，多行 JSON——先整体解析，失败再按行
        _whole = None
        try:
            _whole = json.loads(blob)
        except Exception:
            _whole = None
        if isinstance(_whole, dict):
            box = _whole.get("box") or ((_whole.get("candidates") or [{}])[0].get("box"))
        if not box:
            for line in blob.splitlines():
                s = line.strip()
                if not s.startswith("{"):
                    continue
                try:
                    d = json.loads(s)
                except Exception:
                    continue
                box = d.get("box") or ((d.get("candidates") or [{}])[0].get("box")) or box
        _unverified = ""
        if has("--dry"):
            mark("点前校验", bool(box), dry=True)
            _tw = {"ok": bool(box), "dry": True, "box": box, "would_click": bool(box)}
            if _DRY_OB: _tw["owner_busy"] = _DRY_OB
            return 0, json.dumps(_tw, ensure_ascii=False)
        # 2026-11-20 敏化（这条才是真路径）：模板命中后、点击前，用该模板的历史成功率降权
        if box and tpl:
            try:
                import importlib.util as _il5
                _sp5 = _il5.spec_from_file_location("elem_fb4", os.path.join(HERE, "元素反馈.py"))
                _fb5 = _il5.module_from_spec(_sp5); _sp5.loader.exec_module(_fb5)
                _score5 = 0.0
                if isinstance(_whole, dict):
                    _score5 = float(_whole.get("score") or 0)
                _pen5 = _fb5.penalty(tpl)
                # 2026-11-20 独立会话：1.0×0.5 正好 =0.5，用 < 会把「精确命中但历史全败」放过去 → 改 <=
                if _pen5 < 1.0 and _score5 > 0 and _score5 * _pen5 <= 0.5:
                    mark("敏化", False, why="历史失败降权")
                    return 1, json.dumps({"ok": False,
                                          "why": "敏化拒绝：这条模板历史失败多（权重 %.2f，加权分 %.2f ≤ 0.5）" % (_pen5, _score5 * _pen5),
                                          "penalty": round(_pen5, 3), "raw_score": _score5, "tpl": tpl},
                                         ensure_ascii=False)
            except Exception as _e5:
                try:
                    with open(os.path.join(HERE, "脊髓统-异常.log"), "a", encoding="utf-8") as _lf5:
                        _lf5.write("%s 敏化(see路径) 失败: %s\n" % (time.strftime("%H:%M:%S"), str(_e5)[:120]))
                except Exception:
                    pass
        if box:
            okv, whyv = verify_target(box)
            if not okv:
                # 2026-11-19：几何路径的单帧框常常不在跟踪里，但不是错框。
                # 判据改成「叶子尺寸 + 落在前台窗口内」就放行，但把未验事实写进结果，不假装验过。
                import ctypes
                from ctypes import wintypes
                u = ctypes.windll.user32
                # 2026-11-19：按「目标窗口」的矩形判断，不按当前前台（前台可能是别的窗口）
                _win = win or fg_title()
                rc0 = wintypes.RECT()
                _got = False
                if _win:
                    try:
                        _p = run_py("探针.py", "--help")  # 仅确保脚本在
                    except Exception:
                        pass
                    try:
                        import importlib.util as _il
                        _spec = _il.spec_from_file_location("probe_m", os.path.join(HERE, "探针.py"))
                        _pm = _il.module_from_spec(_spec); _spec.loader.exec_module(_pm)
                        _wr = _pm.win_rect(_win)
                        if _wr:
                            rc0.left, rc0.top, rc0.right, rc0.bottom = _wr[0], _wr[1], _wr[0] + _wr[2], _wr[1] + _wr[3]
                            _got = True
                    except Exception:
                        _got = False
                if not _got:
                    h = u.GetForegroundWindow()
                    u.GetWindowRect(h, ctypes.byref(rc0))
                inside = (box[0] >= rc0.left - 4 and box[1] >= rc0.top - 4 and
                          box[0] + box[2] <= rc0.right + 4 and box[1] + box[3] <= rc0.bottom + 4)
                _winw = rc0.right - rc0.left
                leaf = box[2] <= _winw * 0.85 if (rc0 and _winw > 100) else box[2] <= 900
                if not (inside and leaf):
                    mark("点前校验", False, why=whyv)
                    return 1, json.dumps({"ok": False, "why": "点前校验不过：" + whyv,
                                          "inside_fg": inside, "leaf": leaf}, ensure_ascii=False)
                _unverified = "跟踪校验未过（%s），按叶子尺寸+前台窗口内放行，效果需另行确认" % whyv
            x, y, w, h = box
            mark("点前校验", True, box=box)
            # 2026-11-19（测试员乙）：锁被占用（动作.ps1 rc=6）时不能报 clicked
            rc2, b2 = run_motor("-Action", "click", "-X", str(x + w // 2), "-Y", str(y + h // 2))
            if rc2 == 6:
                mark("点击", False, why="lock_blocked")
                return 6, json.dumps({"ok": False, "why": "lock_blocked：另一个进程正在驱动（脊髓锁 15s）",
                                      "blocked_at": [x + w // 2, y + h // 2]}, ensure_ascii=False)
            mark("点击", rc2 == 0, at=[x + w // 2, y + h // 2])
            note = b2[-100:]
            if rc2 == 0 and "未验" in _unverified:
                note = note + " | " + _unverified[:60]
            # 2026-11-20：把「用上了没有」回写进元素库 —— 没有这条，遗忘和敏化都没有数据
            try:
                import importlib.util as _il2
                _sp2 = _il2.spec_from_file_location("elem_fb", os.path.join(HERE, "元素反馈.py"))
                _fb = _il2.module_from_spec(_sp2); _sp2.loader.exec_module(_fb)
                _key = tpl or kind or ""
                _ok = (rc2 == 0) and ("未验" not in _unverified)
                _r = _fb.record(_key, _ok, "see+click" + ("" if _ok else "(unverified)"))
                note = note + " | 回写:%s" % (_r.get("hit") if isinstance(_r, dict) else "?")
                mark("归档", True, element=_key[:40])
            except Exception:
                pass
            mark("回读判据", rc2 == 0, note=(note or "")[:80])
            return rc2, json.dumps({"ok": rc2 == 0, "clicked": [x + w // 2, y + h // 2], "note": note}, ensure_ascii=False)
        mark("点前校验", False, why="没定位到")
        return 1, json.dumps({"ok": False, "why": "没定位到"}, ensure_ascii=False)
    return rc, blob

def check_rules(action, interface=""):
    """动手前先查「条件反射规则」——教训不再靠我想起来"""
    args = [PY, os.path.join(HERE, "查规则.py"), "--action", action]
    if interface: args += ["--interface", interface]
    if action == "click" and not (has("--tpl") or has("--kind")): args.append("--no-target")
    r = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       env=ENV, creationflags=NO_WIN, timeout=60)
    try: return json.loads((r.stdout or "").strip().splitlines()[-1])
    except Exception: return {"count": 0, "rules": [], "blocked": False}

# ── 2026-11-23：统一前置护栏 + 弹窗覆盖（动作模型见 动作模型.json）────────────────
# 设计：click / rclick / dbl / drag / scroll 共用同一个 guard_common。判决顺序对 click
# 完全保持旧样（置前 → 让位闸 → --rel → 弹窗覆盖 → 落点归属 → 控件类型 → 桌面 → dry），
# 新增的只有「弹窗覆盖」这一条（可 --allow-covering 放行）。
POPUP_CLASS = "#32770"
POPUP_MIN = 120   # 小于 120x120 的 #32770 多半是进度条/提示条，不当挡路


def _popup_allow_list():
    try:
        wl = os.path.join(HERE, "弹窗白名单.json")
        if os.path.exists(wl):
            return [str(x) for x in (json.load(open(wl, encoding="utf-8")) or {}).get("allow", [])]
    except Exception:
        pass
    return []


# 2026-11-23（t9 R3-F1，用户授权队长收尾）：白名单只认「完整标题（大小写不敏感）」与「re: 正则」。
# 历史教训：先是「子串包含」→「打开失败」放行；改成「前缀 + 词边界」后，中文条目又变成
# 「含中文即空格放行」→ 「打开 - 失败」「另存为 失败」这类报错框照样被判白名单，护栏 fail-open。
# 结论：任何模糊规则都会被报错框钻空子。要前缀就显式写 re:^另存为，自己负责确认不会误放行；
# 宁可误拒（她手动加一条精确标题 / 加 --dismiss），也不误放行。
def _wl_match(title, entry):
    """白名单条目 entry 是否覆盖标题 title：完整标题（大小写不敏感）或 re: 正则（fullmatch）。"""
    t = (title or "").strip()
    e = (entry or "").strip()
    if not t or not e:
        return False
    if e.startswith("re:"):
        import re
        try:
            return bool(re.fullmatch(e[3:], t))
        except Exception:
            return False
    return t.casefold() == e.casefold()


def _popup_allowed(title, allow=None):
    allow = _popup_allow_list() if allow is None else allow
    return any(_wl_match(title, s) for s in allow)


def _screen_rect():
    """虚拟屏（多显示器合起来）的物理像素矩形 [l,t,r,b]；取不到返回 None。"""
    try:
        import ctypes
        u = ctypes.windll.user32
        x, y = u.GetSystemMetrics(76), u.GetSystemMetrics(77)
        w, h = u.GetSystemMetrics(78), u.GetSystemMetrics(79)
        if w <= 0 or h <= 0:
            return None
        return [x, y, x + w, y + h]
    except Exception:
        return None


def _dialogs_visible():
    """当前可见的 #32770 对话框（popups 动词与弹窗覆盖判定共用这一份枚举）。"""
    import ctypes
    from ctypes import wintypes
    u = ctypes.windll.user32
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try: u.SetProcessDPIAware()
        except Exception: pass
    fg = u.GetForegroundWindow()
    allow = _popup_allow_list()
    _sr = _screen_rect()   # 2026-11-24：屏幕外的隐藏 #32770（同花顺 hexin_UserEnum，rect 三百万量级）不该混进「挡路」名单
    out = []
    EnumProc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def cb(h, l):
        try:
            if not u.IsWindowVisible(h):
                return True
            cls = ctypes.create_unicode_buffer(128)
            u.GetClassNameW(h, cls, 128)
            if cls.value != POPUP_CLASS:
                return True
            n = u.GetWindowTextLengthW(h)
            b = ctypes.create_unicode_buffer(n + 1)
            u.GetWindowTextW(h, b, n + 1)
            r = wintypes.RECT(); u.GetWindowRect(h, ctypes.byref(r))
            pid = wintypes.DWORD(); u.GetWindowThreadProcessId(h, ctypes.byref(pid))
            title = b.value
            # 2026-11-23（t7 F2）：白名单判定异常必须 fail-closed——照旧枚举这条弹窗、allowed=False
            # （宁可挡路也不让弹窗「消失」），并且留一条 mark 便于回看，不再静默吞掉。
            try:
                _allowed = any(_wl_match(title, s) for s in allow)
            except Exception as _we:
                _allowed = False
                try:
                    mark("弹窗白名单判定异常", False, title=(title or "")[:40], err=str(_we)[:80])
                except Exception:
                    pass
            _on = True
            if _sr:
                _iw = min(r.right, _sr[2]) - max(r.left, _sr[0])
                _ih = min(r.bottom, _sr[3]) - max(r.top, _sr[1])
                _on = (_iw >= 16 and _ih >= 16)   # 与屏幕相交不足 16px 视同不在屏上
            out.append({"title": title, "cls": cls.value, "hwnd": int(h), "pid": pid.value,
                        "rect": [r.left, r.top, r.right, r.bottom], "foreground": int(h) == int(fg or 0),
                        "allowed": _allowed, "on_screen": _on})
        except Exception:
            pass
        return True
    u.EnumWindows(EnumProc(cb), 0)
    return out


def _popup_alive(hwnd):
    try:
        import ctypes
        u = ctypes.windll.user32
        h = ctypes.c_void_p(int(hwnd))
        return bool(u.IsWindow(h)) and bool(u.IsWindowVisible(h))
    except Exception:
        return False


def _popup_desc(d):
    """弹窗的「标题 + 类/进程/尺寸」两段——文案固定成「被 X 挡住（细节）」，方便调用方按标题认。"""
    l, t, r, b = d.get("rect") or [0, 0, 0, 0]
    return (d.get("title") or "")[:40], "#32770 pid=%s %dx%d" % (d.get("pid"), r - l, b - t)


def _root_window_at(x, y):
    """落点最上层的顶层窗口（WindowFromPoint → GetAncestor(GA_ROOT=2)）。
    2026-11-23（t5 F4）：多个弹窗重叠时按 z-order 判「谁真的挡在这儿」，不再按枚举顺序瞎猜。
    取不到（老系统 / 注入环境）返回 None，调用方退回旧口径（凡矩形含点就算挡路，宁可拒不可点错）。"""
    try:
        import ctypes
        from ctypes import wintypes
        u = ctypes.windll.user32
        try:
            # 只设 restype（别设 argtypes：WindowFromPoint 的 argtypes 是进程级全局设置，
            # 设成 wintypes.POINT 会让 window_at 里自己那个 PT 结构体当场 TypeError）
            u.WindowFromPoint.restype = wintypes.HWND
            u.GetAncestor.restype = wintypes.HWND
        except Exception:
            pass
        h = u.WindowFromPoint(wintypes.POINT(int(x), int(y)))
        if not h:
            return None
        return int(u.GetAncestor(h, 2) or h)
    except Exception:
        return None


def _ancestors(hwnd, max_depth=8):
    """自身 + 父/属主链（2026-11-28.44）：点对话框里的按钮时，挡路判定要把「装着它的对话框」一起豁免，
    否则守卫会把目标自己的对话框当成挡路弹窗（实测点「不保存」被 no_covering_popup 拒）。"""
    out = set()
    try:
        import ctypes
        u = ctypes.windll.user32
        h = int(hwnd or 0)
        for _ in range(max_depth):
            if not h:
                break
            out.add(int(h))
            nxt = int(u.GetParent(h) or 0) or int(u.GetWindow(h, 4) or 0)  # GW_OWNER=4
            if nxt == h:
                break
            h = nxt
    except Exception:
        pass
    return out


def _hwnd_pid(hwnd):
    """窗口所属进程 pid（0 表示查不到）。"""
    try:
        import ctypes as _ct
        from ctypes import wintypes as _wt
        _pid = _wt.DWORD(0)
        _ct.windll.user32.GetWindowThreadProcessId(_ct.c_void_p(int(hwnd)), _ct.byref(_pid))
        return int(_pid.value)
    except Exception:
        return 0


def _covering_popup(x, y, skip_hwnd=None, skip_set=None, same_pid=None):
    """落点是否被「可见 / 非白名单 / 标题非空 / 宽高都 >=120 的 #32770」盖住。
    返回该弹窗 dict 或 None（口径与 动作模型.json 的 popup_policy 一致）。
    2026-11-23（t5 F4）：还要求它确实是落点处最上层的窗口——被别的东西压着的后台弹窗不算挡路。"""
    root = _root_window_at(x, y)
    for d in _dialogs_visible():
        if not (d.get("title") or "").strip():
            continue
        if d.get("allowed"):
            continue
        if skip_hwnd and int(d.get("hwnd") or 0) == int(skip_hwnd):
            continue  # 2026-11-28.35：目标窗口自己就是个 #32770 对话框时，别把它当「挡住落点的弹窗」
        if skip_set and int(d.get("hwnd") or 0) in skip_set:
            continue  # 2026-11-28.44：目标控件的父/属主链（装着它的对话框）也豁免
        if same_pid and _hwnd_pid(d.get("hwnd") or 0) == int(same_pid):
            continue  # 2026-11-28.46：同一个进程自己的模态框（记事本的关闭询问框）不是「别人挡路」
        l, t, r, b = d["rect"]
        if (r - l) < POPUP_MIN or (b - t) < POPUP_MIN:
            continue
        if l <= x <= r and t <= y <= b:
            if root is not None and int(d.get("hwnd") or 0) != root:
                continue
            return d
    return None


def _dismiss_popup(d, dry=False):
    """--dismiss 的顺序：ESC → WM_CLOSE → 交回调用方拒绝（动作模型 popup_policy.dismiss_order）。
    dry 时一个键都不发、不 PostMessage，只回报「本会怎么做」。"""
    order = ["esc", "wm_close"]
    if dry:
        return False, [{"step": s, "skipped": "dry"} for s in order]
    steps = []
    hwnd = int(d.get("hwnd") or 0)
    for step in order:
        if step == "esc":
            rc_k, _b = run_motor("-Action", "key", "-Keys", "{ESC}")
            steps.append({"step": "esc", "rc": rc_k})
            time.sleep(0.35)
        else:
            posted = False
            try:
                import ctypes
                posted = bool(ctypes.windll.user32.PostMessageW(ctypes.c_void_p(hwnd), 0x0010, 0, 0))
            except Exception:
                posted = False
            steps.append({"step": "wm_close", "posted": posted})
            time.sleep(0.45)
        if hwnd and not _popup_alive(hwnd):
            return True, steps
    return (bool(hwnd) and not _popup_alive(hwnd)), steps


def _require_window(verb):
    """2026-11-23：rclick/dbl/drag/scroll 必须显式给 --window（可写 @fg = 当前前台）。
    没有目标窗口，「落点属于谁 / 有没有被弹窗挡住」都无从判断，所以直接拒绝、不动机器。"""
    w = str(arg("--window", "") or "").strip()
    if w:
        return w, None
    _h = lesson_hint(verb, "(未指定窗口)")
    _why = ("%s 需要 --window <标题片段>（当前前台可写 @fg）：没有目标窗口就无法判落点归属与弹窗覆盖，已拒绝、未移动鼠标" % verb)
    if _h:
        _why += "｜教训：这类拒绝已经发生过 %d 次——%s" % (int(_h.get("fails") or 0), _h.get("advice") or "")
    return None, {"ok": False,
                  "why": _why,
                  "hint": "spine %s --window @fg --x .. --y .." % verb}


def _point_box(cx, cy):
    return (max(0, cx - 80), max(0, cy - 60), cx + 80, cy + 60)


def _same_ctrl(a, b):
    """两个 UIA 控件串是否同类型同名（名字互为前缀）——drag/dbl 的焦点判据用。"""
    if not a or not b:
        return False
    ta, na = (a.split(":", 1) + [""])[:2]
    tb, nb = (b.split(":", 1) + [""])[:2]
    if ta != tb:
        return False
    na, nb = (na or "").strip(), (nb or "").strip()
    if not na or not nb:
        return False
    return na.startswith(nb) or nb.startswith(na)


GUARD_ORDER = [
    "window_foreground",   # --window 不在前台：先让位闸（她在动键鼠就不抢），再置前
    "idle_ge_4s",
    "rel_to_window",       # --rel：客户区坐标 → 屏幕坐标（必须知道目标窗口的真实句柄）
    "no_covering_popup",   # 落点被非白名单弹窗挡住 → 先拒绝（比「不在窗口上」更接近真相）
    "point_on_window",     # 落点归属：坐标必须在 --window 上
    "control_type",        # 可选严格模式：控件类型在可点集合里
    "not_desktop",         # 桌面/任务栏不是应用窗口
]


def _hwnd_for_title(want):
    """按标题片段找到目标窗口的真实句柄（精确标题优先，其次前缀，最后任意包含；同等时优先前台）。
    2026-11-23（t5 F5）：--rel 必须相对「目标窗口」的客户区换算，不能用 GetForegroundWindow——
    窗口没置前或被别的窗口抢了前台时，后者会换错坐标系。"""
    want = (want or "").strip().lower()
    if not want:
        return 0
    fg = (fg_title() or "").lower()
    cands = [c for c in _win_list(want) if int(c.get("hwnd") or 0)]
    if not cands:
        return 0

    def _rank(c):
        t = (c.get("title") or "").lower()
        return (0 if t == want else (1 if t.startswith(want) else 2), 0 if t == fg else 1)

    cands.sort(key=_rank)
    return int(cands[0].get("hwnd") or 0)


def _win32_tree(win):
    """elements 的兜底：UIA 枚举卡住/超时时，用 Win32 子窗口列表顶上。
    只给类名/标题/矩形（没有控件语义），但毫秒级、永不卡住；回执带 degraded/ui 说明它是兜底。"""
    import ctypes as _ctw
    from ctypes import wintypes as _ww
    _u = _ctw.windll.user32
    _EN = _ctw.WINFUNCTYPE(_ww.BOOL, _ww.HWND, _ww.LPARAM)
    _u.EnumChildWindows.argtypes = [_ww.HWND, _EN, _ww.LPARAM]
    _u.EnumChildWindows.restype = _ww.BOOL
    h = _hwnd_for_title((win or "").replace("(printwindow)", "").strip())
    if not h:
        return {"ok": False, "reason": "window_not_found", "window": win,
                "why": "找不到窗口「%s」：Win32 兜底也没得枚举" % win}
    rows = []

    def _cb(ch, l):
        try:
            n = _u.GetWindowTextLengthW(ch)
            b = _ctw.create_unicode_buffer(n + 1)
            _u.GetWindowTextW(ch, b, n + 1)
            c = _ctw.create_unicode_buffer(256)
            _u.GetClassNameW(ch, c, 256)
            r = _ww.RECT()
            _u.GetWindowRect(ch, _ctw.byref(r))
            rows.append({"type": c.value, "name": (b.value or "")[:40],
                         "visible": bool(_u.IsWindowVisible(ch)),
                         "rect": [r.left, r.top, r.right - r.left, r.bottom - r.top]})
        except Exception:
            pass
        return True

    t0 = time.time()
    _u.EnumChildWindows(h, _EN(_cb), 0)
    return {"ok": True, "window": win, "cls": "", "nodes": len(rows),
            "named": len([r for r in rows if r["name"]]),
            "nodes_all": rows,
            "ms": int((time.time() - t0) * 1000),
            "fallback": "win32-child-windows",
            "degraded": "uia_fallback",
            "degraded_note": "UIA 枚举超时/失败，这些是 Win32 子窗口（类名/标题/矩形，无控件语义）"}


# 2026-11-27（她：「强行无意识、非语言的直接控制，没有可以绕的理由」）：
# 句柄（handle）＝ 把「一次看的结果」封成一个可直接执行的动作票据。
# 目的是让下游不必再说出元素名字、也不必再解析一次：拿到 handle 就能点。
# 格式：H1.<base64url(zlib(json))>，内容 hwnd/rect/name/win/ts；默认 600 秒过期。
# 没有服务端存储（关掉进程也不丢），但仍要过窗口存活、矩形在窗内、TTL 三道校验。
HANDLE_TTL = 600


def _h_make(rec):
    try:
        import base64 as _b64, zlib as _zl
        body = dict(rec)
        body["ts"] = int(time.time())
        raw = json.dumps(body, ensure_ascii=False, sort_keys=True).encode("utf-8")
        return "H1." + _b64.urlsafe_b64encode(_zl.compress(raw)).decode("ascii").rstrip("=")
    except Exception:
        return ""


def _h_decode(tok):
    """纯解码句柄（不做任何校验）。返回 dict 或 None。"""
    tok = str(tok or "").strip()
    if not tok.startswith("H1."):
        return None
    try:
        import base64 as _b64, zlib as _zl
        pad = "=" * (-len(tok[3:]) % 4)
        return json.loads(_zl.decompress(_b64.urlsafe_b64decode(tok[3:] + pad)).decode("utf-8"))
    except Exception:
        return None


def _h_read(tok):
    """解句柄并校验（TTL + 窗口是否还在）。返回 (rec, err_dict)。err 非空表示不能用。"""
    tok = str(tok or "").strip()
    if not tok.startswith("H1."):
        return None, {"ok": False, "reason": "handle_bad", "why": "句柄格式不对（应以 H1. 开头）：%r" % tok[:24]}
    rec = _h_decode(tok)
    if rec is None:
        return None, {"ok": False, "reason": "handle_bad", "why": "句柄解不开（不是有效的 H1 编码）"}
    age = int(time.time()) - int(rec.get("ts") or 0)
    if age > HANDLE_TTL:
        return None, {"ok": False, "reason": "handle_expired", "age_s": age, "ttl": HANDLE_TTL,
                      "why": "这个句柄已经 %ds 了（上限 %ds）——界面可能已经变了，重新 find/see 一次换新句柄"
                             % (age, HANDLE_TTL)}
    hwnd = int(rec.get("hwnd") or 0)
    if not hwnd:
        return rec, None
    try:
        import ctypes as _cth
        if not _cth.windll.user32.IsWindow(hwnd):
            return None, {"ok": False, "reason": "handle_window_gone", "hwnd": hwnd,
                          "why": "句柄记的窗口 hwnd=%d 已经不在了——重新找一次" % hwnd}
    except Exception:
        pass
    return rec, None


def _attach_handle(d):
    """回执里附一个可直接执行的句柄（下游拿着它点，不必再报元素名字）。"""
    d = _stamp_handle(d)
    try:
        r = globals().get("_RES_CLICK") or {}
        rect = r.get("rect")
        ctr = r.get("center") or []
        if not rect or len(ctr) < 2:
            return d
        # 网页层（CDP）不用句柄：它点在页面坐标里，句柄只能带屏幕坐标，换算回去容易差。
        # 网页元素直接用 --by web --name（实测 165ms，本来就快）。
        if (r.get("by") or "") == "web":
            d["handle_note"] = "这条是网页层（CDP）命中：直接 click --by web --name 即可，不必换句柄"
            return d
        w = str(arg("--window", "") or "").replace("(printwindow)", "").strip()
        _ctl = ""
        try:
            _ctl = control_at(int(ctr[0]), int(ctr[1])) or ""
        except Exception:
            _ctl = ""
        h = _h_make({"hwnd": int(_hwnd_for_title(w) or 0), "win": w, "name": r.get("name"),
                     "rect": rect, "center": [int(ctr[0]), int(ctr[1])],
                     "by": r.get("by"), "tier": r.get("tier"), "ctl": _ctl or None})
        if h:
            d["handle"] = h
            d["handle_note"] = "拿着它执行：click --handle <handle>（默认 %ds 内有效）" % HANDLE_TTL
    except Exception:
        pass
    return d


# ==== 2026-11-27（keeper）：句柄扩展到全部动词 + 失效重定位（--refind） ====
def _near_names(want, k=5):
    """2026-11-29（她问「能不能简便一些」）：名字没找到时给几个相近的名字。
    只读元素库，不猜坐标；名字带 '?' 的占位条目跳过。"""
    import difflib as _df
    _p = os.environ.get("SPINE_LIB") or os.path.join(HERE, "学习到的元素.json")
    try:
        _items = json.load(open(_p, encoding="utf-8")).get("items", [])
    except Exception:
        return []
    _names = sorted({str(_i.get("name")) for _i in _items
                     if _i.get("name") and str(_i.get("name")) != "?"})
    _sub = [_n for _n in _names if want and (want in _n or _n in want)]
    _rest = _df.get_close_matches(str(want or ""), _names, n=k, cutoff=0.2)
    out = []
    for _n in _sub + _rest:
        if _n not in out:
            out.append(_n)
    if not out:
        # 2026-11-29：一个都算不出来时，给库里最近的几条名字当线索，别让调用方对着空表猜。
        for _n in reversed(_names[-20:]):
            if _n not in out:
                out.append(_n)
            if len(out) >= k:
                break
    return out[:k]


# 每个动词句柄能补什么：window=补 --window；point=补 --x/--y；hwnd=补 --hwnd。
_HANDLE_VERBS = {
    "hover":  {"window": 1, "point": 1, "hwnd": 0},
    "rclick": {"window": 1, "point": 1, "hwnd": 0},
    "dbl":    {"window": 1, "point": 1, "hwnd": 0},
    "click":  {"window": 1, "point": 1, "hwnd": 0},
    "scroll": {"window": 1, "point": 1, "hwnd": 0},
    "type":   {"window": 1, "point": 1, "hwnd": 0},
    "key":    {"window": 1, "point": 0, "hwnd": 0},
    "msg":    {"window": 0, "point": 0, "hwnd": 1},
    "see":    {"window": 1, "point": 0, "hwnd": 0},
}


def _resolve_by_name(name, win, by="auto"):
    """按名字重新解析一次目标（--refind 用）。返回 (ok, dict, raw_output)。"""
    import io as _io, contextlib as _cl
    _rargs = ["resolve", "--window", str(win or ""), "--name", str(name or ""), "--by", str(by or "auto")]
    try:
        _tm = _target_mod()
        _buf, _ebuf = _io.StringIO(), _io.StringIO()
        with _cl.redirect_stdout(_buf), _cl.redirect_stderr(_ebuf):
            _tm.main(["目标.py"] + _rargs)
        _b = (_buf.getvalue() + _ebuf.getvalue()).strip()
    except Exception:
        _, _b = run_py("目标.py", *_rargs)
    _d = _last_json(_b) or {}
    return bool(_d.get("ok")), _d, _b


def _h_stale_check(rec):
    """句柄里的 center 是否还在记的窗口矩形里。不在 → handle_stale。"""
    _hwnd = int(rec.get("hwnd") or 0)
    _hc = rec.get("center") or []
    if not _hwnd or len(_hc) < 2:
        return None
    try:
        import ctypes as _cthh
        from ctypes import wintypes as _wth
        _hwr = _wth.RECT()
        _cthh.windll.user32.GetWindowRect(_hwnd, _cthh.byref(_hwr))
    except Exception:
        return None
    _inside = (_hwr.left <= int(_hc[0]) <= _hwr.right and _hwr.top <= int(_hc[1]) <= _hwr.bottom)
    if _inside:
        return None
    return {"ok": False, "reason": "handle_stale",
            "why": "句柄记的中心 (%d,%d) 已经不在窗口 hwnd=%d 的矩形 [%d,%d,%d,%d] 里——窗口挪了/缩了"
                   % (int(_hc[0]), int(_hc[1]), _hwnd, _hwr.left, _hwr.top, _hwr.right, _hwr.bottom)}


def _control_changed(rec):
    """句柄里的 name 和当前该坐标下的控件名不一致 → handle_control_changed（控件换了）。"""
    _name = str(rec.get("name") or "").strip()
    _hc = rec.get("center") or []
    if not _name or len(_hc) < 2:
        return None
    try:
        _cur = control_at(int(_hc[0]), int(_hc[1]))
    except Exception:
        return None
    if not _cur:
        return None
    _cname = str(_cur).split(":", 1)[-1].strip()
    if not _cname:
        return None
    _a, _b = _name.lower(), _cname.lower()
    if _a in _b or _b in _a:
        return None
    return {"ok": False, "reason": "handle_control_changed",
            "why": "句柄记的控件名「%s」和当前该坐标下的控件「%s」不一致——控件换了" % (_name, _cname)}


def _try_refind(rec):
    """按句柄里的 name+window 重新解析一次。返回 (newrec, why)。"""
    _name = str(rec.get("name") or "").strip()
    _win = str(rec.get("win") or "").replace("(printwindow)", "").strip()
    if not _name:
        return None, "句柄里没有 name，无法按名字重新定位（只能重新 find/see 一次）"
    _by = rec.get("by") or "auto"
    if _by == "handle":
        _by = "auto"
    _ok, _d, _b = _resolve_by_name(_name, _win, _by)
    if not _ok:
        return None, "按名字重新定位失败：" + str(_d.get("why") or _b or "未知")[:120]
    if str(_d.get("source") or "") == "web":
        return None, "重新定位到了网页层（CDP）——句柄只带屏幕坐标，网页层直接 click --by web --name"
    _ctr = _d.get("center") or []
    if len(_ctr) < 2:
        return None, "重新定位命中但没有 center，无法继续"
    _new = dict(rec)
    _new["center"] = [int(_ctr[0]), int(_ctr[1])]
    _new["rect"] = _d.get("rect") or rec.get("rect")
    _new["by"] = _d.get("by") or _by
    _new["tier"] = _d.get("tier") or rec.get("tier")
    try:
        _new["ctl"] = control_at(int(_ctr[0]), int(_ctr[1])) or rec.get("ctl")
    except Exception:
        pass
    if _win:
        _h2 = _hwnd_for_title(_win)
        if _h2:
            _new["hwnd"] = int(_h2)
    _new["_refound"] = True
    return _new, ""


def _stamp_handle(d):
    """回执里补句柄使用信息（handle_used / handle_win / handle_age_s / handle_ms / fast_ctl / rehandle）。"""
    try:
        _hr = globals().get("_HANDLE")
        if _hr:
            d.setdefault("handle_used", True)
            d.setdefault("handle_win", _hr.get("win"))
            d.setdefault("handle_age_s", int(time.time()) - int(_hr.get("ts") or 0))
            if _hr.get("ctl"):
                d.setdefault("ctl", _hr.get("ctl"))
                d.setdefault("fast_ctl", True)
            _t0 = globals().get("_HANDLE_T0")
            if _t0:
                d.setdefault("handle_ms", int((time.time() - _t0) * 1000))
        _r = globals().get("_RES_CLICK") or {}
        if _r.get("rehandle"):
            d["rehandle"] = _r["rehandle"]
        if _r.get("rehandle_from"):
            d["rehandle_from"] = _r["rehandle_from"]
    except Exception:
        pass
    return d


def _handle_apply(cmd):
    """句柄统一入口：读句柄 + 校验（stale/control 变）+ --refind 重定位，再把坐标/窗口/hwnd 补回 argv。
    返回 None = 继续正常流程；返回 (rc, blob) = 就地拒绝/短路。"""
    if "--handle" not in sys.argv or cmd not in _HANDLE_VERBS:
        return None
    _cfg = _HANDLE_VERBS[cmd]
    _tok = str(arg("--handle", "") or "").strip()
    _refind = str(arg("--refind", "") or "").strip() in ("1", "true", "yes", "on")
    globals()["_HANDLE"] = None
    globals()["_HANDLE_REFIND"] = False
    globals()["_HANDLE_REFIND_FROM"] = None
    globals()["_HANDLE_T0"] = time.time()
    rec, err = _h_read(_tok)
    if err is None and _cfg.get("point"):
        err = _h_stale_check(rec)
    if err is None and _cfg.get("point") and _refind:
        err = _control_changed(rec)
    if err is not None:
        _orig = err.get("reason")
        if _refind and _orig in ("handle_stale", "handle_window_gone", "handle_control_changed"):
            _raw = _h_decode(_tok) or rec or {}
            _new, _why = _try_refind(_raw)
            if _new:
                rec, err = _new, None
                globals()["_HANDLE_REFIND"] = True
                globals()["_HANDLE_REFIND_FROM"] = _orig
            else:
                err["refind"] = "failed"
                err["refind_why"] = _why
        if err is not None:
            if _refind and "refind" not in err:
                err["refind"] = "not_applicable"
            return 2, json.dumps(err, ensure_ascii=False)
    # 通过校验：把 argv 里的 --handle/--refind 删掉，再按需补 --window/--hwnd/--x/--y
    _args, _skip = [], False
    for _t in sys.argv:
        if _skip:
            _skip = False
            continue
        if _t in ("--handle", "--refind"):
            _skip = True
            continue
        _args.append(_t)
    sys.argv = _args
    if _cfg.get("window") and not str(arg("--window", "")).strip() and rec.get("win"):
        sys.argv += ["--window", str(rec.get("win")).replace("(printwindow)", "").strip()]
    if _cfg.get("hwnd"):
        _hwnd = int(rec.get("hwnd") or 0)
        if not _hwnd:
            return 2, json.dumps({"ok": False, "reason": "handle_no_hwnd",
                                  "why": "句柄里没有 hwnd，无法执行 msg（msg 需要窗口句柄）"}, ensure_ascii=False)
        sys.argv += ["--hwnd", str(_hwnd)]
    if _cfg.get("point"):
        _hc = rec.get("center") or []
        if len(_hc) < 2:
            return 2, json.dumps({"ok": False, "reason": "handle_no_center",
                                  "why": "句柄里没有 center，无法执行 %s（需要落点坐标）" % cmd}, ensure_ascii=False)
        sys.argv += ["--x", str(int(_hc[0])), "--y", str(int(_hc[1]))]
    globals()["_HANDLE"] = rec
    _res = {"name": rec.get("name"), "by": rec.get("by") or "handle",
            "source": rec.get("by") or "handle", "tier": rec.get("tier") or "H1",
            "rect": rec.get("rect"), "center": rec.get("center"),
            "handle": True, "age_s": int(time.time()) - int(rec.get("ts") or 0)}
    if globals().get("_HANDLE_REFIND"):
        _res["rehandle"] = "refind"
        _res["rehandle_from"] = globals().get("_HANDLE_REFIND_FROM")
    globals()["_RES_CLICK"] = _res
    return None


def guard_common(cx, cy, want_win, rel=False, allow_covering=False, verb="click", phase="start"):
    """公共前置（2026-11-23）：置前/让位闸 → --rel 换算 → 弹窗覆盖 → 落点归属 → 控件类型 → 桌面。
    返回 (rc, dict)：rc != 0 时 dict 就是要原样吐给调用方的拒绝回执；
    通过时 rc == 0，dict 是落点信息（cx/cy 已经是换算后的屏幕坐标）。
    click 的拒绝文案与顺序逐字保持旧样；phase="end" 只给 drag 终点用（回执里多一个 phase 键）。

    t5（同日）三处修正，判决集合不变：
      · 回执多 guard_step（哪一步拒的）/ ctx 多 guard_order（= GUARD_ORDER，验收拿它对模型 pre 顺序）；
      · --rel 用目标窗口句柄换算（_hwnd_for_title），解析不出句柄就拒绝；
      · --dry 不置前（只回报 would_focus），--dry --dismiss 不再当拒绝，回报 would_dismiss 让调用方干跑。
    """
    _g_t0 = time.time()  # 2026-11-27（lead）：guard 总耗时，回执照 guard_ms
    want_win = str(want_win or "").strip()
    if want_win == "@fg":
        want_win = fg_title() or ""
    _dry = has("--dry")

    def _ret(code, d, step=None):
        if step:
            d.setdefault("guard_step", step)
        if phase != "start":
            d["phase"] = phase
        return code, d

    would_focus = None
    _fg_empty_ok = False   # 2026-11-29：前台为空、但落点命中目标 → 按「点得到」放行（不是真抢到前台）
    if want_win and not (verb == "drag" and phase == "end"):
        _fg0 = fg_title() or ""
        if want_win.lower() not in _fg0.lower():
            if _dry:
                # 2026-11-23（t5 F7）：干跑不置前——dry 只回答「会怎么做」，不许抢她的前台。
                would_focus = want_win
            else:
                _idle0 = _idle_sec()
                # 2026-11-30：无线鼠标/触控板会持续发微小移动，空闲时间永远到不了 4 秒——
                # 这不是「她在用」，却会让所有带 --window 的动作全被拒。给两个出口：
                # env SPINE_IDLE_MIN 调阈值；--allow-now 本次放行（回执里记 gate_override）。
                _idle_need = 4.0
                try:
                    _idle_need = float(os.environ.get("SPINE_IDLE_MIN", "4") or 4)
                except Exception:
                    pass
                if has("--allow-now"):
                    _idle_need = 0.0
                    globals()["_GATE_OVERRIDE"] = "allow-now"
                if _idle0 is not None and _idle0 < _idle_need:
                    # 2026-11-26：先分辨这次「输入」是不是我自己注入的（否则连点第二下会被自己拦住）
                    if not _idle_is_mine(_idle0):
                        return _ret(2, {"ok": False, "why": "她正在用键鼠（空闲 %.1fs），不抢前台：去掉 --window 或稍后再点" % _idle0,
                                        "next": "等 5 秒再跑同一条；或去掉 --window（点当前前台）",
                                        "next_cmd": "python 脊髓统.py focus --window %r" % want_win}, "idle_ge_4s")
                _okf, _msgf = focus_window(want_win)
                time.sleep(0.12)
                _fg0 = fg_title() or ""
                # 2026-11-29：focus 走「前台为空」分支时，_FOCUS_EMPTY_OK 为真——
                # 此时 fg 标题恒为空，等它出现永远等不到。放行，但落点是不是真在目标窗口上，
                # 下面 window_at(cx,cy) 还会再判一次（那才是真正的把关）。
                _fg_empty_ok = bool(_okf and globals().get("_FOCUS_EMPTY_OK") and not _fg0.strip())
                if ((not _okf) or (not fg_is_target(want_win))) and not _fg_empty_ok:
                    return _ret(2, {"ok": False, "why": "目标窗口没置前：want=%r fg=%r focus=%s" % (want_win, _fg0, _msgf),
                                    "next": "先把窗口置前再动：跑 focus 动词（会过让位闸），或手动点一下它",
                                    "next_cmd": "python 脊髓统.py focus --window %r" % want_win}, "window_foreground")
    if rel:
        if not want_win:
            return _ret(2, {"ok": False, "why": "--rel 需要同时给 --window（相对该窗口客户区）"}, "rel_to_window")
        _hrel = _hwnd_for_title(want_win)
        if not _hrel:
            return _ret(2, {"ok": False, "why": "--rel 无法解析目标窗口句柄（want=%r）：没法把客户区坐标换算成屏幕坐标，已拒绝、未移动鼠标" % want_win}, "rel_to_window")
        import ctypes as _ct2
        from ctypes import wintypes as _wt2
        _u2 = _ct2.windll.user32
        try:
            _u2.ClientToScreen.argtypes = [_wt2.HWND, _ct2.POINTER(_wt2.POINT)]
            _u2.ClientToScreen.restype = _wt2.BOOL
        except Exception:
            pass
        _pt = _wt2.POINT(int(cx), int(cy))
        if not _u2.ClientToScreen(_hrel, _ct2.byref(_pt)):
            return _ret(2, {"ok": False, "why": "--rel 换算失败（目标窗口 hwnd=%s 可能已销毁），已拒绝、未移动鼠标" % _hrel}, "rel_to_window")
        cx, cy = _pt.x, _pt.y
    cx, cy = int(cx), int(cy)
    # 弹窗优先级进前置：落点被挡住就先说挡住（比「坐标不在窗口上」更接近真相）
    dismissed = None
    _hw_t = _hwnd_for_title(want_win) if want_win else 0
    _skip_set = _ancestors(_hw_t) if _hw_t else None
    cover = None if allow_covering else _covering_popup(cx, cy, skip_hwnd=_hw_t, skip_set=_skip_set, same_pid=_hwnd_pid(_hw_t) if _hw_t else None)
    if cover:
        if has("--dismiss"):
            if _dry:
                # 2026-11-23（t5 F7）：干跑不按 ESC、不 PostMessage，也不能因为「还盖着」判失败——
                # 回报 would_dismiss，让调用方知道去掉 --dry 会怎么处理（plan run --dry 才能继续）。
                return _ret(0, {"cx": cx, "cy": cy, "at": [cx, cy], "dry": True,
                                "window_hwnd": int(cover.get("hwnd") or 0),
                                "window_class": cover.get("cls"), "window_title": cover.get("title") or "",
                                "control_before": None, "control_type": "", "type_clickable": False, "is_leaf": False,
                                "covering": None, "popup_dismissed": None,
                                "covered_by": cover.get("title"), "would_dismiss": ["esc", "wm_close"],
                                "guard_order": list(GUARD_ORDER),
                                "would_focus": would_focus,
                                "why": "被 %s 挡住（%s）；--dry 不发键也不 PostMessage：本来会 ESC→WM_CLOSE 再动" % _popup_desc(cover)},
                            "no_covering_popup")
            ok_dis, steps = _dismiss_popup(cover)
            dismissed = {"title": cover.get("title"), "hwnd": hex(int(cover.get("hwnd") or 0)),
                         "steps": steps, "closed": ok_dis}
            mark("弹窗", ok_dis, title=(cover.get("title") or "")[:40], steps=steps)
            cover = None if allow_covering else _covering_popup(cx, cy, skip_hwnd=_hw_t, skip_set=_skip_set, same_pid=_hwnd_pid(_hw_t) if _hw_t else None)
            if cover:
                return _ret(2, {"ok": False, "at": [cx, cy], "covered_by": cover.get("title"),
                                "popup_dismissed": dismissed,
                                "why": "被 %s 挡住（%s；--dismiss 已按 ESC→WM_CLOSE 试过，弹窗还在），已拒绝、未移动鼠标" % _popup_desc(cover)}, "no_covering_popup")
        else:
            return _ret(2, {"ok": False, "at": [cx, cy], "covered_by": cover.get("title"),
                            "window_class": cover.get("cls"), "popup_pid": cover.get("pid"),
                            "popup_rect": cover.get("rect"),
                            "why": "被 %s 挡住（%s）：落点被弹窗盖住，已拒绝、未移动鼠标（确认能关就加 --dismiss，或把它加进 弹窗白名单.json）" % _popup_desc(cover)}, "no_covering_popup")
    _hwnd, _wcls, _wtitle = window_at(cx, cy)
    # 25.26：「桌面」是别名，桌面图标的宿主窗口叫 Program Manager（同 目标.py 的 _ALIAS）
    _WALIAS = {"桌面": "program manager", "desktop": "program manager", "程序管理器": "program manager"}
    if want_win and (want_win.lower() in _WALIAS):
        want_win = "Program Manager"
    if want_win and (want_win.lower() not in (_wtitle or "").lower()) and not hwnd_is_target(_hwnd, want_win):
        return _ret(2, {"ok": False, "why": "坐标不在窗口 %r 上（落点窗口=%r），已拒绝、未移动鼠标" % (want_win, _wtitle)}, "point_on_window")
    # 中心点是什么控件（Kimi 建议的硬门槛）。默认只记录不拒绝——要严格模式加 --strict-type。
    # 2026-11-27（t4 快路）：走 --handle 时用句柄里存的 ctl，不再重打 UIA 控件查询（control_at）。
    # 2026-11-27（lead）：加 SPINE_HANDLE_FAST=0 总开关与 control_ms/control_from 回执——快路是可关的优化，
    # 关掉后退回每次 UIA 复查（判定集合逐字不变，只多变慢）。
    _hnd = globals().get("_HANDLE") or {}
    _hfast = bool(_hnd.get("ctl")) and (os.environ.get("SPINE_HANDLE_FAST", "1") != "0")
    globals()["_CUR_WIN_CLASS"] = _wcls
    _ct0 = time.time()
    if _hfast:
        _before0 = _hnd.get("ctl")
    else:
        _before0 = control_at(cx, cy)
    _ct_ms = int((time.time() - _ct0) * 1000)
    _ctype0 = (_before0 or "").split(":", 1)[0] if _before0 else ""
    _type_ok = _ctype0 in CLICKABLE_TYPES
    _is_leaf = _ctype0 in LEAF_TYPES
    mark("落点校验", True, ctrl=_before0, window=(_wtitle or "")[:40] or None)
    if has("--strict-type") and not _type_ok:
        mark("落点校验", False, why="strict-type")
        return _ret(2, {"ok": False, "at": [cx, cy], "window_class": _wcls,
                        "control_type": _ctype0, "type_clickable": False,
                        "why": "strict-type：该坐标上的控件类型 %r 不在可点集合里，已拒绝、未移动鼠标" % (_ctype0 or "(无控件)"),
                        "dry": has("--dry")}, "control_type")
    if is_desktop(_wcls):
        # 25.26：以前一律拒——桌面上的图标因此永远点不到。现在只放行「显式点名桌面」这一种：
        # --window 桌面 / "Program Manager" / desktop / 程序管理器。没点名就当候选错位，照旧拒。
        _ask_win = (_WALIAS.get((arg("--window") or "").strip().lower())
                    or (arg("--window") or "").strip().lower())
        if _ask_win != "program manager":
            mark("落点校验", False, why="落在桌面")
            return _ret(2, {"ok": False, "at": [cx, cy], "window_class": _wcls, "window_title": (_wtitle or "")[:40],
                            "why": "该坐标落在桌面/任务栏上（不是任何应用窗口），已拒绝、未移动鼠标：大概率是候选错位（真要操作桌面图标就写 --window 桌面）",
                            "dry": has("--dry")}, "not_desktop")
        mark("落点校验", True, desk=True)
    _ctx = {"cx": cx, "cy": cy, "at": [cx, cy], "window_hwnd": int(_hwnd or 0),
            "window_class": _wcls, "window_title": _wtitle or "",
            "control_before": _before0, "control_type": _ctype0,
            "type_clickable": _type_ok, "is_leaf": _is_leaf,
            "covering": None, "popup_dismissed": dismissed,
            "guard_order": list(GUARD_ORDER),
            "control_from": "handle" if _hfast else "uia",
            "control_ms": _ct_ms,
            "guard_ms": int((time.time() - _g_t0) * 1000)}
    if would_focus:
        _ctx["would_focus"] = would_focus
    if _fg_empty_ok:
        _ctx["fg_empty"] = True
        _ctx["why_fg"] = _msgf
    return 0, _ctx


def popups_cmd():
    """2026-11-23：列出当前可见 #32770 对话框（标题/类/句柄/矩形/进程/是否前台/是否白名单）。
    用途：动手前先看有没有弹窗挡路；点完发现新窗口时，优先处理它。
    枚举与 guard_common 的弹窗覆盖判定共用 _dialogs_visible（同一份口径）。
    """
    out, off = [], []
    for d in _dialogs_visible():
        e = dict(d)
        e["hwnd"] = hex(int(d.get("hwnd") or 0))
        (out if e.get("on_screen", True) else off).append(e)
    # 2026-11-24（剪辑师实测）：屏幕外的隐藏窗以前混在 dialogs 里，看着像弹窗、其实不在屏上。
    # 现在 dialogs 只放「在屏上」的，屏幕外的单独放 offscreen（仍然列出来，只是不冒充挡路）。
    return 0, json.dumps({"ok": True, "count": len(out), "dialogs": out,
                          "offscreen_count": len(off), "offscreen": off}, ensure_ascii=False)


def region_cmd():
    """纯图形区的像素判据（2026-11-22）：先 --save 存基线，之后 --diff 基线 比变化比例。
    截图是屏幕物理像素，坐标和 click 同一套。只比画面，不改任何东西。"""
    try:
        x, y, w, h = int(arg("--x")), int(arg("--y")), int(arg("--w")), int(arg("--h"))
    except Exception:
        return 2, json.dumps({"ok": False, "why": "region 需要 --x --y --w --h（屏幕物理像素）"}, ensure_ascii=False)
    if w < 2 or h < 2:
        return 2, json.dumps({"ok": False, "why": "区域太小：%dx%d" % (w, h)}, ensure_ascii=False)
    import numpy as np
    from PIL import Image, ImageGrab
    try:
        im = ImageGrab.grab(bbox=(x, y, x + w, y + h), all_screens=True).convert("RGB")
    except Exception as e:
        return 1, json.dumps({"ok": False, "why": "截区域失败：%s" % str(e)[:100]}, ensure_ascii=False)
    arr = np.asarray(im, dtype=np.int16)
    save = str(arg("--save", "") or "")
    diff = str(arg("--diff", "") or "")
    if save:
        try:
            os.makedirs(os.path.dirname(os.path.abspath(save)), exist_ok=True)
            im.save(save)
        except Exception as e:
            return 1, json.dumps({"ok": False, "why": "存基线失败：%s" % str(e)[:100]}, ensure_ascii=False)
        mark("像素区", True, save=save, box=[x, y, w, h])
        return 0, json.dumps({"ok": True, "saved": save, "box": [x, y, w, h],
                              "mean": [round(float(arr[:, :, i].mean()), 1) for i in range(3)]}, ensure_ascii=False)
    if diff:
        try:
            base = Image.open(diff).convert("RGB").resize((w, h))
        except Exception as e:
            return 2, json.dumps({"ok": False, "why": "读不到基线图：%s" % str(e)[:100]}, ensure_ascii=False)
        tol = int(arg("--tol", "12") or 12)
        minr = float(arg("--min", "0.02") or 0.02)
        b = np.asarray(base, dtype=np.int16)
        d = np.abs(arr - b).max(axis=2)
        ratio = float((d > tol).mean())
        ok = ratio >= minr
        mark("像素区", ok, ratio=round(ratio, 4), tol=tol, diff=True)
        return (0 if ok else 1), json.dumps({"ok": ok, "ratio": round(ratio, 4), "mean": round(float(d.mean()), 2),
                                            "tol": tol, "min": minr, "box": [x, y, w, h],
                                            "why": "" if ok else "区域变化 %.2f%% < 阈值 %.2f%%（画面可能没响应）" % (ratio * 100, minr * 100)},
                                           ensure_ascii=False)
    return 0, json.dumps({"ok": True, "box": [x, y, w, h],
                          "mean": [round(float(arr[:, :, i].mean()), 1) for i in range(3)],
                          "hint": "只采样。--save 存基线；--diff 基线 比变化"}, ensure_ascii=False)


def _win_list(title):
    import ctypes
    from ctypes import wintypes
    u = ctypes.windll.user32
    out = []
    EP = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def cb(h, l):
        try:
            if u.IsWindowVisible(h):
                n = u.GetWindowTextLengthW(h)
                if n:
                    b = ctypes.create_unicode_buffer(n + 1)
                    u.GetWindowTextW(h, b, n + 1)
                    if title.lower() in b.value.lower():
                        r = wintypes.RECT()
                        u.GetWindowRect(h, ctypes.byref(r))
                        out.append({"hwnd": int(h), "title": b.value,
                                    "rect": [int(r.left), int(r.top), int(r.right - r.left), int(r.bottom - r.top)]})
        except Exception:
            pass
        return True
    u.EnumWindows(EP(cb), 0)
    return out


def _idle_sec():
    try:
        import ctypes
        from ctypes import wintypes
        class LII(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]
        li = LII(); li.cbSize = ctypes.sizeof(LII)
        u = ctypes.windll.user32
        if not u.GetLastInputInfo(ctypes.byref(li)):
            return None
        return max(0.0, (ctypes.windll.kernel32.GetTickCount() - li.dwTime) / 1000.0)
    except Exception:
        return None

def _top_hwnds():
    """当前所有顶层可见窗口句柄集合（点前快照，用于区分「原本就在的窗口」和「刚弹出的新窗口」）。"""
    out = set()
    try:
        import ctypes
        from ctypes import wintypes
        u = ctypes.windll.user32
        EP = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
        def cb(hwnd, lparam):
            try:
                if u.IsWindowVisible(hwnd):
                    out.add(int(hwnd))
            except Exception:
                pass
            return True
        u.EnumWindows(EP(cb), 0)
    except Exception:
        pass
    return out


def _fg_hwnd():
    try:
        import ctypes
        return int(ctypes.windll.user32.GetForegroundWindow() or 0)
    except Exception:
        return 0


def _own_last_at():
    """本地动作层记的「我刚动过」时间戳（我上次动作.json 的 at，epoch 秒）。读不到返回 0。"""
    try:
        d = json.load(open(os.path.join(HERE, "我上次动作.json"), encoding="utf-8"))
        v = float(d.get("at") or 0)
        return v if v > 1e9 else 0.0
    except Exception:
        return 0.0


def _idle_is_mine(idle):
    """空闲 x 秒，但 x 秒前那次输入其实是脊髓自己注入的 → 不算「她正在用键鼠」。

    2026-11-26（剪辑师实测）：点完 2.4 秒再点，被 idle_ge_4s 拒——她根本没碰鼠标，
    是脊髓上一次注入的输入把 GetLastInputInfo 刷新了。判据：最后输入时刻与我自己记的
    动作时刻相差 ≤1.5s、且那次动作在 8 秒内，就当成自己的。
    """
    if idle is None:
        return False
    at = _own_last_at()
    if not at:
        return False
    now = time.time()
    if (now - at) > 8:
        return False
    # 容差与 闸门.py 的 MINE_TOLERANCE(0.3) 对齐：at 是动作**结束**时写的，最后输入时刻比它早
    # 约 0.15s（move+down+up），所以给到 0.4。原来写 1.5 太松 —— 她在我点完 1 秒内接手鼠标，
    # 也会被当成「我自己的输入」放过去（2026-11-26 实测：注入外部鼠标 0.5s 后仍被放行）。
    return abs((now - float(idle)) - at) <= 0.4


def _trace_tail(n=300):
    out = []
    try:
        with open(TRACEF, encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
    except Exception:
        return out
    for line in lines[-n:]:
        try:
            out.append(json.loads(line))
        except Exception:
            pass
    return out


POS_DIR = os.path.join(TRACE_DIR, "正样本")


def _hash_region(box):
    """截一小块并算 md5。动作.ps1 不回 changed，点击的像素变化只能自己量。"""
    try:
        import hashlib
        from PIL import ImageGrab
        im = ImageGrab.grab(bbox=box, all_screens=True)
        return hashlib.md5(im.tobytes()).hexdigest()[:12], im
    except Exception:
        return None, None


def _win_rect(hwnd):
    """窗口整幅矩形（物理像素）；拿不到返回 None。"""
    try:
        import ctypes
        from ctypes import wintypes
        r = wintypes.RECT()
        if not hwnd or not ctypes.windll.user32.GetWindowRect(int(hwnd), ctypes.byref(r)):
            return None
        box = (max(0, int(r.left)), max(0, int(r.top)), int(r.right), int(r.bottom))
        if box[2] - box[0] < 40 or box[3] - box[1] < 30:
            return None
        return box
    except Exception:
        return None


def _wtitle(hwnd):
    try:
        import ctypes
        n = ctypes.windll.user32.GetWindowTextLengthW(int(hwnd))
        buf = ctypes.create_unicode_buffer(n + 2)
        ctypes.windll.user32.GetWindowTextW(int(hwnd), buf, n + 2)
        return buf.value
    except Exception:
        return ""


def _thumb(box, width=480, hwnd=None):
    """窗口整幅缩到 480 宽的缩略图（2026-11-28）：只留结构变化，抗光标/动画的零星像素。
    给了 hwnd 就用 PrintWindow 拿窗口自己的画面——屏幕截图拿的是「盖在上面的窗口」，
    被遮挡时它会读到别人的像素，于是明明变了也判 no_effect（2026-11-28 实测踩到）。"""
    im = None
    if hwnd:
        try:
            import 识屏 as _OCRm
            im, _meta = _OCRm.capture_window(int(hwnd))
        except Exception:
            im = None
    try:
        if im is None:
            from PIL import ImageGrab
            im = ImageGrab.grab(bbox=box, all_screens=True).convert("RGB")
        if im.width > width:
            im = im.resize((width, max(1, int(im.height * width / im.width))))
        return im
    except Exception:
        return None


def _img_diff(im0, im1, min_ratio=0.0015, min_block=12):
    """两张缩略图的差异是否「够大」：{significant, ratio, changed_px, bbox}。

    判据两条取或：变化像素占比 ≥0.15%；或变化区域 ≥12×12 且像素数 ≥40。
    为什么要两条：只按比例，长列表里一行字的变化会被稀释；只按包围盒，闪烁光标会被放大成「变了」。
    2026-11-28 调：min_block 28→12，因为「远处变化 #0→#1」只改了一个数字（14×21，177px），
    28×28 的框会把这种真变化判成没变；窗口自身画面（PrintWindow）不拍光标，所以放宽后不会把光标算进来。
    """
    out = {"significant": False, "ratio": 0.0, "changed_px": 0, "bbox": [0, 0], "size": [0, 0]}
    if im0 is None or im1 is None:
        return out
    if im0.size != im1.size:
        out.update({"significant": True, "ratio": 1.0, "reason": "size",
                    "bbox": [0, 0, im1.size[0], im1.size[1]], "size": [im1.size[0], im1.size[1]]})
        return out
    try:
        from PIL import ImageChops
        g = ImageChops.difference(im0, im1).convert("L").point(lambda v: 255 if v > 18 else 0)
        bb = g.getbbox()
        cnt = int(g.histogram()[255])
        ratio = cnt / float(max(1, g.size[0] * g.size[1]))
        bw = (bb[2] - bb[0]) if bb else 0
        bh = (bb[3] - bb[1]) if bb else 0
        # 2026-11-28：bbox 给绝对位置 [l,t,w,h]（缩略图坐标系），不是宽高——
        # 之前只给宽高，调用方没法算「变化在哪」，_diff_center_screen 靠它翻译成屏幕坐标。
        out.update({"ratio": round(ratio, 5), "changed_px": cnt,
                    "bbox": ([bb[0], bb[1], bw, bh] if bb else [0, 0, 0, 0]),
                    "size": [g.size[0], g.size[1]],
                    "significant": bool(ratio >= min_ratio or
                                        (bw >= min_block and bh >= min_block and cnt >= 40))})
    except Exception as e:
        out["error"] = str(e)[:80]
    return out


def _diff_center_screen(wd, hwnd):
    """把 _img_diff 的缩略图包围盒翻回屏幕坐标中心；拿不到就 None。
    用途：回执说「变了，但变的地方离落点很远」——必须给出屏幕坐标，调用方才有的用。"""
    try:
        bb = (wd or {}).get("bbox") or []
        sz = (wd or {}).get("size") or []
        if len(bb) != 4 or len(sz) != 2 or not sz[0] or not sz[1] or not hwnd:
            return None
        box = _win_rect(hwnd)
        if not box:
            return None
        # box 是 (l, t, right, bottom)，不是 (l, t, w, h)——2026-11-28 在这里错过一次
        w = float(box[2] - box[0])
        h = float(box[3] - box[1])
        sx = w / float(sz[0])
        sy = h / float(sz[1])
        return [int(box[0] + (bb[0] + bb[2] / 2.0) * sx),
                int(box[1] + (bb[1] + bb[3] / 2.0) * sy)]
    except Exception:
        return None


def _snap_state(hwnd=None):
    """动作前后的状态快照（2026-11-28）：前台句柄/顶层窗口数/目标标题/窗口整幅缩略。

    这是「状态差当证据」的取数端。落点像素只测 160×120，静区动作在远处生效时它看不见；
    状态差补的是「界面结构有没有变」，比像素更难被动画骗。
    """
    st = {"fg": _fg_hwnd(), "wins": len(_top_hwnds()), "title": ""}
    if hwnd:
        st["title"] = _wtitle(hwnd)[:80]
        box = _win_rect(hwnd)
        st["win_px"] = _thumb(box, hwnd=hwnd) if box else None
    return st


def _state_diff(st0, st1):
    """两帧快照的差异字段（不含像素，win_px 单独用 _img_diff 判）。"""
    ch = []
    for k in ("fg", "wins", "title"):
        if (st0 or {}).get(k) != (st1 or {}).get(k):
            ch.append(k)
    return ch


def _click_samples(cx, cy, d6, img, box):
    """点完留样本 + 回写突触库（2026-11-23）。
    为什么要：原来只有失败截全屏，成功的点击一张图都不留——检测器没有正样本；
    而且坐标点击从不回写，突触库 attempts 一直是 4。
    """
    out = {"saved": None, "near": 0}
    try:
        import importlib.util as _il
        _sp = _il.spec_from_file_location("elem_fb_click", os.path.join(HERE, "元素反馈.py"))
        _fb = _il.module_from_spec(_sp)
        _sp.loader.exec_module(_fb)
        try:
            lib = json.load(open(os.path.join(HERE, "学习到的元素.json"), encoding="utf-8"))
            near = []
            for it in lib.get("items", []):
                c = it.get("center") or []
                if len(c) == 2 and (c[0] - cx) ** 2 + (c[1] - cy) ** 2 <= 144:
                    near.append(it)
            # 2026-11-25（t29-1）：主路回写扩到两条匹配——① 落点 12px 内的元素；
            # ② 落点上 UIA 报出来的控件身份（坐标点击没有模板名，过去这类点击从来不回写，
            #    库里 attempts 一直涨不上去，遗忘/敏化也就没有数据）。
            _why = (d6.get("why") or "")[:40]
            _keys = [it.get("template") or it.get("name") for it in near[:2]]
            if _keys:
                out["match_by"] = "near"
            else:
                _keys = _fb.keys_for(d6.get("control_before") or "", d6.get("window_title") or "")
                out["match_by"] = "control" if _keys else "none"
            _recs = []
            for _k in _keys:
                if _k:
                    _recs.append(_fb.record(_k, bool(d6.get("ok")),
                                            "click(%d,%d)%s" % (cx, cy, ("|" + _why) if _why else "")))
            out["recorded"] = _recs
            out["near"] = len(near)
        except Exception as e:
            out["near_err"] = str(e)[:60]
        if os.environ.get("SPINE_NO_SAMPLE") == "1" or has("--no-snap") or img is None:
            return out
        os.makedirs(POS_DIR, exist_ok=True)
        name = time.strftime("%Y%m%d-%H%M%S") + ("-ok" if d6.get("ok") else "-miss") + "-%d-%d.png" % (cx, cy)
        p = os.path.join(POS_DIR, name)
        img.save(p)
        rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S+08:00"), "file": name,
               "at": [cx, cy], "box": list(box), "ok": bool(d6.get("ok")),
               "why": (d6.get("why") or "")[:160], "window": (d6.get("window_title") or "")[:80],
               "ctrl": d6.get("control_before"), "ctrl_after": d6.get("control_after"),
               "pixel": d6.get("pixel_changed"), "ident": d6.get("ident_changed"),
               "slow": d6.get("slow_change"), "no_change_kind": d6.get("no_change_kind")}
        with open(os.path.join(POS_DIR, "meta.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        out["saved"] = os.path.relpath(p, BASE).replace("\\", "/")
    except Exception as e:
        out["err"] = str(e)[:80]
    return out


def preflight_cmd():
    """术前核对：只读。任何 critical 未过 → rc=1，界面据此禁用「开始手术」。"""
    checks = []
    def add(cid, name, ok, why="", critical=False, detail=None):
        c = {"id": cid, "name": name, "ok": bool(ok), "why": why or ("通过" if ok else "未通过"), "critical": bool(critical)}
        if detail:
            c["detail"] = detail
        checks.append(c)

    stop = os.path.exists(os.path.join(HERE, "STOP"))
    add("stop", "中止开关", not stop, "STOP 文件存在：动手动词全被拒" if stop else "未中止", True)

    ok8811, lat, err = False, None, ""
    t0 = time.time()
    try:
        import urllib.request
        json.loads(urllib.request.urlopen("http://127.0.0.1:8811/status", timeout=2).read().decode())
        ok8811 = True; lat = int((time.time() - t0) * 1000)
    except Exception as e:
        err = str(e)[:80]
    add("service", "反射服务 8811", ok8811, ("在线 %dms" % lat) if ok8811 else "不可用：" + err, True, {"latency_ms": lat})

    flags = model_flags()
    missing = [k for k, p in MODELS.items() if not os.path.exists(p)]
    add("models", "受体权重", not missing, ("缺：" + ",".join(missing)) if missing else "omni_icon / ui_detect 就绪", False, {"flags": flags})

    try:
        items = json.load(open(os.path.join(HERE, "学习到的元素.json"), encoding="utf-8")).get("items", [])
        act = sum(1 for i in items if not i.get("disabled"))
        add("elements", "突触库", len(items) > 0, "共 %d 条，可用 %d" % (len(items), act), False)
    except Exception as e:
        add("elements", "突触库", False, "读不到：" + str(e)[:60], False)

    win = str(arg("--window", "") or "")
    if win and win != "@fg":
        hits = _win_list(win.replace("(printwindow)", ""))
        ok = len(hits) == 1
        why = "找不到窗口" if not hits else ("命中 %d 个，需更精确" % len(hits) if len(hits) > 1 else "已定位")
        add("target", "手术靶窗", ok, why, True,
            {"matches": [{"title": h["title"], "rect": h["rect"]} for h in hits[:4]]})
    else:
        fg = fg_title()
        add("target", "手术靶窗", bool(fg), fg or "没有前台窗口", True)

    idle = _idle_sec()
    gate = idle is not None and idle >= 4.0
    add("gate", "让位闸", gate, ("空闲 %.1fs" % idle) if idle is not None else "读不到空闲时间", False)

    try:
        import ctypes
        u = ctypes.windll.user32
        sw, sh = u.GetSystemMetrics(0), u.GetSystemMetrics(1)
        add("screen", "屏幕坐标", sw >= 800 and sh >= 600, "%dx%d" % (sw, sh), False)
    except Exception:
        add("screen", "屏幕坐标", False, "读不到屏幕尺寸", False)

    lock = os.path.join(HERE, "脊髓锁.json")
    if os.path.exists(lock):
        age = 0; pid = "?"
        try:
            d = json.load(open(lock, encoding="utf-8"))
            pid = d.get("pid"); age = max(0, int(time.time() - int(d.get("at") or 0)))
        except Exception:
            pass
        add("lock", "动作锁", age > 15, "锁被占用 %ds（pid=%s）" % (age, pid), False)
    else:
        add("lock", "动作锁", True, "空闲")

    blocking = [c["id"] for c in checks if c["critical"] and not c["ok"]]
    warnings = [c["id"] for c in checks if not c["critical"] and not c["ok"]]
    return 0, json.dumps({
        "ok": True, "ready": not blocking, "blocking": blocking, "warnings": warnings, "checks": checks,
        "target": win or "@fg", "at": time.strftime("%Y-%m-%dT%H:%M:%S+08:00"),
    }, ensure_ascii=False)


def vitals_cmd():
    """生命体征：只读。给手术监护页用，全部是真的本机状态。"""
    import urllib.request
    t0 = time.time(); svc = False
    try:
        json.loads(urllib.request.urlopen("http://127.0.0.1:8811/status", timeout=1.5).read().decode())
        svc = True
    except Exception:
        pass
    lat = int((time.time() - t0) * 1000)
    idle = _idle_sec()
    tr = _trace_tail(300)
    okc = sum(1 for t in tr if t.get("ok"))
    total = len(tr)
    now = int(time.time() * 1000)
    recent = [t for t in tr if now - int(t.get("ts") or 0) <= 5 * 60 * 1000]
    last = tr[-1] if tr else None
    fails_dir = os.path.join(BASE, "训练", "ui-detect", "fails")
    try:
        nfails = len([x for x in os.listdir(fails_dir) if x.endswith(".png")])
    except Exception:
        nfails = 0
    try:
        plans = len([x for x in os.listdir(PLAN_DIR) if x.endswith(".json")])
    except Exception:
        plans = 0
    try:
        arcs = len(json.load(open(os.path.join(HERE, "弧.json"), encoding="utf-8")).get("arcs") or [])
    except Exception:
        arcs = 0
    try:
        elements = len(json.load(open(os.path.join(HERE, "学习到的元素.json"), encoding="utf-8")).get("items", []))
    except Exception:
        elements = 0
    panel = False
    try:
        json.loads(urllib.request.urlopen("http://127.0.0.1:8813/api/health", timeout=1).read().decode())
        panel = True
    except Exception:
        panel = False
    stop = os.path.exists(os.path.join(HERE, "STOP"))
    lock_age = None
    lk = os.path.join(HERE, "脊髓锁.json")
    if os.path.exists(lk):
        try:
            lock_age = max(0, int(time.time() - int(json.load(open(lk, encoding="utf-8")).get("at") or 0)))
        except Exception:
            lock_age = 0
    models = {}
    for k, p in MODELS.items():
        ex = os.path.exists(p)
        models[k] = {"exists": ex, "enabled": model_flags().get(k, True),
                     "mtime": time.strftime("%m-%d %H:%M", time.localtime(os.path.getmtime(p))) if ex else None}
    return 0, json.dumps({
        "ok": True, "service8811": svc, "latency8811_ms": lat, "panel8813": panel,
        "idle_s": round(idle, 1) if idle is not None else None,
        "gate": bool(idle is not None and idle >= 4.0), "stop": stop,
        "lock_age_s": lock_age, "models": models, "elements": elements,
        "plans": plans, "arcs": arcs, "fails_png": nfails,
        "trace": {"total": total, "ok": okc, "rate": round(okc / total, 3) if total else 0,
                  "fails": total - okc, "per_min": round(len(recent) / 5.0, 1),
                  "recent5m": len(recent), "last": last},
        "at": time.strftime("%Y-%m-%dT%H:%M:%S+08:00"),
    }, ensure_ascii=False)



def _cursor_pos():
    """当前光标屏幕坐标（失败返回 None）。验收可注入假 windll。"""
    try:
        import ctypes
        from ctypes import wintypes
        _pt = wintypes.POINT()
        if not ctypes.windll.user32.GetCursorPos(ctypes.byref(_pt)):
            return None
        return int(_pt.x), int(_pt.y)
    except Exception:
        return None


def _park_cursor(x, y, tol=1):
    """把光标真实（动画）移到 (x, y) 并回读确认。

    2026-11-23（t5 F1 / t3 审查阻断项）：输入序列.ps1 的 Human-Scroll 只发 mouse_event、
    不 SetCursorPos，所以「护栏判定的点」和「滚轮真正落下的点」会不是一个地方。
    这里在滚之前先用 Human-Move（run_ps move → 动作.ps1 的 Human-Move $X $Y 200）把光标
    移过去，再 GetCursorPos 回读核对；对不上就拒绝，一格都不滚。
    返回 (ok, dict)：target / cursor_before / cursor_after。
    """
    tgt = [int(x), int(y)]
    before = _cursor_pos()
    rc_m, _b = run_motor("-Action", "move", "-X", str(tgt[0]), "-Y", str(tgt[1]))
    if rc_m != 0:
        return False, {"why": "光标移动失败（rc=%s），一格都没滚" % rc_m, "target": tgt,
                       "cursor_before": list(before) if before else None}
    time.sleep(0.15)
    after = _cursor_pos()
    if (not after) or abs(after[0] - tgt[0]) > tol or abs(after[1] - tgt[1]) > tol:
        return False, {"why": "光标没到校验点（target=%s cursor=%s），已拒绝、未滚轮"
                                % (tgt, list(after) if after else None),
                       "target": tgt, "cursor_before": list(before) if before else None,
                       "cursor_after": list(after) if after else None}
    return True, {"target": tgt, "cursor_before": list(before) if before else None,
                  "cursor_after": list(after)}


def click_verdict(pixel_changed, ident_changed, focus_only, into_typed, focus_is_at_point, rc_ok=True):
    """click 的通过条件（2026-11-23 抽成纯函数，判据集合与顺序逐字保持旧样，验收可脱离真机断言）：
    点中的是可输入控件（into_typed）/ 焦点落在落点控件链上（focus_is_at_point）/
    （像素变 或 控件身份变）且不是「只有焦点变」。rc 不为 0 一律不算通过。"""
    if not rc_ok:
        return False
    return bool(into_typed or focus_is_at_point or ((pixel_changed or ident_changed) and not focus_only))


# 2026-11-28.16：OCR 认字的把握线。低于它就不点（不会的不硬闯）；纯函数便于脱离真机断言。
_LOW_CONF_SCORE = 0.90


def _type_state_verdict(d, tb, ta):
    """状态优先：打字前后都读得到控件文字，就拿来判落地；读不到（None）不下结论。
    tb/ta 是打字前后的文本（可读控件）。返回修改后的 d。"""
    if tb is None or ta is None:
        return d
    d["text_before_len"] = len(tb)
    d["text_after_len"] = len(ta)
    d["text_changed"] = (ta != tb)
    d["state_fields"] = ["text"] if d["text_changed"] else []
    if d.get("ok") and not d["text_changed"]:
        d["ok"] = False
        d["reason"] = "text_unchanged"
        d["why"] = "打完前后控件文字一样（%d 字 → %d 字）：字没落进这个控件" % (len(tb), len(ta))
        d["hint"] = "先 click 到输入框（或 --handle 指到输入框）再 type；只读控件打不进字"
    return d


def _low_conf(d, min_score=None):
    """只有「OCR 层认出来的」才谈把握；名字层/模板层/网页 DOM 命中不看 score。
    两个条件任一成立就算没把握：① 认字分数低于线；② 同一串字认到不止一处（不知道点哪个）。"""
    if not isinstance(d, dict) or str(d.get("source") or "") != "ocr":
        return False
    try:
        if int(d.get("n_hits") or 0) > 1:
            return True
    except Exception:
        pass
    try:
        sc = float(d.get("score") or 0)
    except Exception:
        sc = 0.0
    return sc < (_LOW_CONF_SCORE if min_score is None else float(min_score))


def cmd_rclick(cx, cy, want_win, rel=False, allow_covering=False, dry=False):
    """右击：guard_common 前置（归属/弹窗/桌面）→ 像素/控件身份/右键菜单判据。
    2026-11-23：从 main 抽成函数，只为让验收能注入假 run_ps / 假 run_ps 回读，判决与文案逐字不变。"""
    _rc_g, _g = guard_common(cx, cy, want_win, rel, allow_covering=allow_covering, verb="rclick")
    if _rc_g:
        return _rc_g, _g
    cx, cy = _g["cx"], _g["cy"]
    mark("前置", True, verb="rclick", window=(_g["window_title"] or "")[:40])
    _rout = {"verb": "rclick", "button": "right", "count": 1, "at": [cx, cy],
             "window_class": _g["window_class"], "window_title": (_g["window_title"] or "")[:40],
             "control_type": _g["control_type"], "type_clickable": _g["type_clickable"],
             "is_leaf": _g["is_leaf"]}
    for _k in ("popup_dismissed", "would_dismiss", "would_focus"):
        if _g.get(_k):
            _rout[_k] = _g[_k]
    if dry:
        _rout.update({"ok": True, "dry": True, "would_click": "right"})
        if _DRY_OB: _rout["owner_busy"] = _DRY_OB
        mark("点击", True, dry=True)
        return 0, _rout
    _rbox = _point_box(cx, cy)
    _rph0, _rimg0 = _hash_region(_rbox)
    _rcb = control_chain_at(cx, cy)
    _rb0 = _rcb[-1] if _rcb else _g["control_before"]
    rc_r, b_r = run_motor("-Action", "click", "-X", str(cx), "-Y", str(cy), "-Button", "right")
    mark("点击", rc_r == 0, at=[cx, cy])
    if rc_r == 6:
        return 6, {"ok": False, "why": "lock_blocked：另一个进程正在驱动（脊髓锁 15s）", "at": [cx, cy]}
    time.sleep(0.25)
    _rca = control_chain_at(cx, cy)
    _ra1 = _rca[-1] if _rca else control_at(cx, cy)
    _rph1, _rimg1 = _hash_region(_rbox)
    _rpx = bool(_rph0 and _rph1 and _rph0 != _rph1)
    _rident = (bool(_rb0) and bool(_ra1) and (_rb0 != _ra1)) or (bool(_rcb) and bool(_rca) and _rcb != _rca)
    _nh, _ncls, _ntitle = window_at(cx, cy)
    _rmenu = bool(_ncls and str(_ncls).startswith("#32768"))
    _rout.update({
        "ok": bool(rc_r == 0 and (_rpx or _rident or _rmenu)),
        "pixel_changed": _rpx, "hash_before": _rph0, "hash_after": _rph1,
        "ident_changed": bool(_rident),
        "control_before": _rb0, "control_after": _ra1,
        "control_chain_before": _rcb, "control_chain_after": _rca,
        "context_menu": ({"window_class": _ncls, "window_title": (_ntitle or "")[:60]} if _rmenu else None),
    })
    if rc_r == 0 and not _rout["ok"]:
        _rout["why"] = "点后 0.25s 画面没变、控件身份没变、落点上也没冒出右键菜单（#32768）：可能点在空白处，或目标没响应"
    mark("回读判据", _rout["ok"], why=(_rout.get("why") or "")[:80])
    return rc_r, _rout


def cmd_dbl(cx, cy, want_win, rel=False, allow_covering=False, dry=False):
    """双击：同一套前置 + 像素/控件身份/焦点判据（2026-11-23 抽成函数，判决与文案逐字不变）。"""
    _rc_g, _g = guard_common(cx, cy, want_win, rel, allow_covering=allow_covering, verb="dbl")
    if _rc_g:
        return _rc_g, _g
    cx, cy = _g["cx"], _g["cy"]
    mark("前置", True, verb="dbl", window=(_g["window_title"] or "")[:40])
    _dout = {"verb": "dbl", "button": "left", "count": 2, "at": [cx, cy],
             "window_class": _g["window_class"], "window_title": (_g["window_title"] or "")[:40],
             "control_type": _g["control_type"], "type_clickable": _g["type_clickable"],
             "is_leaf": _g["is_leaf"]}
    for _k in ("popup_dismissed", "would_dismiss", "would_focus"):
        if _g.get(_k):
            _dout[_k] = _g[_k]
    if dry:
        _dout.update({"ok": True, "dry": True, "would_click": 2})
        if _DRY_OB: _dout["owner_busy"] = _DRY_OB
        mark("点击", True, dry=True)
        return 0, _dout
    _dbox = _point_box(cx, cy)
    _dph0, _dimg0 = _hash_region(_dbox)
    _dcb = control_chain_at(cx, cy)
    _db0 = _dcb[-1] if _dcb else _g["control_before"]
    rc_d2, b_d2 = run_motor("-Action", "click", "-X", str(cx), "-Y", str(cy), "-Count", "2")
    mark("点击", rc_d2 == 0, at=[cx, cy], count=2)
    if rc_d2 == 6:
        return 6, {"ok": False, "why": "lock_blocked：另一个进程正在驱动（脊髓锁 15s）", "at": [cx, cy]}
    time.sleep(0.25)
    _dca = control_chain_at(cx, cy)
    _da1 = _dca[-1] if _dca else control_at(cx, cy)
    _dph1, _dimg1 = _hash_region(_dbox)
    _dpx = bool(_dph0 and _dph1 and _dph0 != _dph1)
    _dident = (bool(_db0) and bool(_da1) and (_db0 != _da1)) or (bool(_dcb) and bool(_dca) and _dcb != _dca)
    _dfi = focused_info() or ""
    _dfocus_at = bool(rc_d2 == 0 and _dfi and any(_same_ctrl(_dfi, c) for c in _dca))
    _dout.update({
        "ok": bool(rc_d2 == 0 and (_dpx or _dident or _dfocus_at)),
        "pixel_changed": _dpx, "hash_before": _dph0, "hash_after": _dph1,
        "ident_changed": bool(_dident), "focus_after": _dfi, "focus_is_at_point": _dfocus_at,
        "control_before": _db0, "control_after": _da1,
        "control_chain_before": _dcb, "control_chain_after": _dca,
    })
    if rc_d2 == 0 and not _dout["ok"]:
        _dout["why"] = "双击后 0.25s 画面没变、控件身份没变、焦点也没落到落点控件上：可能点空或目标没响应"
    mark("回读判据", _dout["ok"], why=(_dout.get("why") or "")[:80])
    return rc_d2, _dout


def cmd_drag(x1, y1, x2, y2, want_win, rel=False, allow_covering=False, dry=False):
    """拖拽：起点与终点各过一次前置（终点沿用起点换算的偏移），任一端不合格就不按下鼠标。
    2026-11-23 抽成函数，判决与文案逐字不变。"""
    _rc_g, _g = guard_common(x1, y1, want_win, rel, allow_covering=allow_covering, verb="drag", phase="start")
    if _rc_g:
        return _rc_g, _g
    sx, sy = _g["cx"], _g["cy"]
    _dox, _doy = sx - int(x1), sy - int(y1)
    ex, ey = int(x2) + _dox, int(y2) + _doy
    _rc_g2, _g2 = guard_common(ex, ey, want_win, False, allow_covering=allow_covering, verb="drag", phase="end")
    if _rc_g2:
        return _rc_g2, _g2
    ex, ey = _g2["cx"], _g2["cy"]
    mark("前置", True, verb="drag", start=[sx, sy], end=[ex, ey])
    _gout = {"verb": "drag", "at": [sx, sy], "to": [ex, ey],
             "window_class": _g["window_class"], "window_title": (_g["window_title"] or "")[:40],
             "start_control_type": _g["control_type"], "end_control_type": _g2["control_type"]}
    _pd = _g.get("popup_dismissed") or _g2.get("popup_dismissed")
    if _pd:
        _gout["popup_dismissed"] = _pd
    _wd = _g.get("would_dismiss") or _g2.get("would_dismiss")
    if _wd:
        _gout["would_dismiss"] = _wd
    _wf = _g.get("would_focus") or _g2.get("would_focus")
    if _wf:
        _gout["would_focus"] = _wf
    if dry:
        _gout.update({"ok": True, "dry": True, "would_drag": {"from": [sx, sy], "to": [ex, ey]}})
        if _DRY_OB: _gout["owner_busy"] = _DRY_OB
        mark("拖拽", True, dry=True)
        return 0, _gout
    _gbox1, _gbox2 = _point_box(sx, sy), _point_box(ex, ey)
    _gh1a, _ = _hash_region(_gbox1)
    _gh2a, _ = _hash_region(_gbox2)
    _gc1b = control_chain_at(sx, sy)
    _gc2b = control_chain_at(ex, ey)

    def _drag_once(_ms):
        _rc, _b = run_motor("-Action", "drag", "-X", str(sx), "-Y", str(sy),
                            "-X2", str(ex), "-Y2", str(ey), "-Ms", str(_ms))
        time.sleep(0.25)
        _c1a = control_chain_at(sx, sy)
        _c2a = control_chain_at(ex, ey)
        _h1b, _ = _hash_region(_gbox1)
        _h2b, _ = _hash_region(_gbox2)
        _px1 = bool(_gh1a and _h1b and _gh1a != _h1b)
        _px2 = bool(_gh2a and _h2b and _gh2a != _h2b)
        _id1 = bool(_gc1b) and bool(_c1a) and _gc1b != _c1a
        _id2 = bool(_gc2b) and bool(_c2a) and _gc2b != _c2a
        return _rc, {
            "ok": bool(_rc == 0 and (_px1 or _px2 or _id1 or _id2)),
            "pixel_changed_start": _px1, "pixel_changed_end": _px2,
            "ident_changed_start": _id1, "ident_changed_end": _id2,
            "control_start_before": (_gc1b[-1] if _gc1b else None),
            "control_start_after": (_c1a[-1] if _c1a else None),
            "control_end_before": (_gc2b[-1] if _gc2b else None),
            "control_end_after": (_c2a[-1] if _c2a else None),
            "hash_start_before": _gh1a, "hash_start_after": _h1b,
            "hash_end_before": _gh2a, "hash_end_after": _h2b,
        }

    rc_g3, _gout_m = _drag_once(450)
    _gout.update(_gout_m)
    mark("拖拽", rc_g3 == 0, start=[sx, sy], end=[ex, ey])
    if rc_g3 == 6:
        return 6, {"ok": False, "why": "lock_blocked：另一个进程正在驱动（脊髓锁 15s）", "at": [sx, sy]}
    if rc_g3 == 0 and not _gout["ok"]:
        # 2026-11-30：拖不动多半是目标没收到完整 drag 序列（Unity/自绘窗口）。换慢档再来一次，
        # 一次就成功的窗口不会走这里，耗时不受影响。
        mark("拖拽重试", True, why="慢档 900ms", start=[sx, sy], end=[ex, ey])
        _rc2, _gout_m2 = _drag_once(900)
        _gout["drag_retry"] = {"attempt": 2, "ms": 900, "rc": _rc2, "ok": _gout_m2["ok"]}
        if _gout_m2["ok"]:
            _gout.update(_gout_m2)
            _gout["why"] = "第一次拖完两端都没变，慢档 900ms 重试成功"
            rc_g3 = 0
        else:
            _gout.update(_gout_m2)
            _gout["why"] = "拖了两次（450ms / 900ms）两端画面和控件身份都没变：目标可能不接受合成拖放"
    if rc_g3 == 0 and not _gout["ok"]:
        _gout.setdefault("why", "拖完 0.25s 两端画面都没变、控件身份也没变：可能没真正拖起来，或目标不接受这次拖放")
    mark("回读判据", _gout["ok"], why=(_gout.get("why") or "")[:80])
    return rc_g3, _gout


def _client_center(want_win):
    """目标窗口客户区中心（客户区天然不含标题栏/边框）；want_win 空 = 当前前台。取不到返回 None。
    2026-11-24（剪辑师实测）：scroll 不给 --x/--y 时旧口径滚在「当前光标」，光标常停在标题栏，
    于是「滚了但什么都没动」。现在默认滚目标窗口客户区中心，并把来源写进回执 point_from。"""
    try:
        import ctypes
        from ctypes import wintypes
        u = ctypes.windll.user32
        w = (want_win or "").strip()
        if w.lower() in ("@fg", "fg"):   # 和 guard_common 的约定一致：@fg = 当前前台
            w = ""
        h = int(_hwnd_for_title(w) or 0) if w else int(u.GetForegroundWindow() or 0)
        if not h:
            return None
        r = wintypes.RECT()
        if not u.GetClientRect(h, ctypes.byref(r)):
            return None
        cw, ch = int(r.right - r.left), int(r.bottom - r.top)
        if cw < 120 or ch < 120:
            return None
        pt = wintypes.POINT(cw // 2, ch // 2)
        if not u.ClientToScreen(h, ctypes.byref(pt)):
            return None
        return [int(pt.x), int(pt.y)]
    except Exception:
        return None


def cmd_scroll(dir_, amount, x, y, want_win, rel=False, allow_covering=False, dry=False):
    """滚动：前置（归属/弹窗/桌面）→ 真把光标移到护栏判定的那一点 → 再发滚轮。
    2026-11-23（t5 F1）：护栏点必须就是滚轮落点——给 --x/--y 时先 Human-Move 再回读核对，
    对不上就拒绝、一格都不滚；不给坐标时落点=当前光标，同样记进回执（guard_point/scroll_point）。
    """
    _dir = str(dir_ or "").strip().lower()
    if _dir not in ("up", "down", "left", "right"):
        return 2, {"ok": False, "reason": "bad_dir",
                   "why": "scroll 方向非法：%r（只允许 up/down/left/right）" % _dir}
    _amount = str(amount if amount not in (None, "") else "3")
    if rel and (x is None or y is None):
        return 2, {"ok": False, "why": "scroll 的 --rel 必须同时给 --x/--y：没有坐标就不知道相对哪个客户区点换算，已拒绝、未滚轮"}
    _src = "explicit"
    if x is None or y is None:
        _cc = _client_center(want_win)
        _w = (want_win or "").strip()
        if _cc:
            sx, sy = _cc
            _src = "client_center"
        elif _w:
            # 指名了窗口却算不出客户区中心（最小化/已关掉）：宁可拒绝，也别滚到光标所在的那个窗口去
            return 2, {"ok": False, "why": "没给 --x/--y，又算不出窗口「%s」的客户区中心（最小化或被关掉？）："
                                              "不知道滚在哪，已拒绝、未滚轮；先 restore/确认窗口，或显式给 --x/--y" % _w[:40]}
        else:
            _cur = _cursor_pos()
            if not _cur:
                return 2, {"ok": False, "why": "没给 --x/--y，又取不到当前前台客户区中心和当前光标：不知道滚在哪，已拒绝、未滚轮"}
            sx, sy = _cur
            _src = "cursor"
    else:
        sx, sy = int(x), int(y)
    _rc_g, _g = guard_common(sx, sy, want_win, rel, allow_covering=allow_covering, verb="scroll")
    if _rc_g:
        return _rc_g, _g
    sx, sy = _g["cx"], _g["cy"]
    _sout = {"verb": "scroll", "dir": _dir, "amount": _amount, "at": [sx, sy],
             "guard_point": [sx, sy], "point_from": _src,   # explicit / client_center / cursor
             "window_class": _g["window_class"], "window_title": (_g["window_title"] or "")[:40],
             "control_type": _g["control_type"]}
    for _k in ("popup_dismissed", "would_dismiss", "would_focus"):
        if _g.get(_k):
            _sout[_k] = _g[_k]
    if dry:
        _sout.update({"ok": True, "dry": True, "would_scroll": {"dir": _dir, "amount": _amount},
                      "scroll_point": [sx, sy], "point_from": _src})
        if _DRY_OB: _sout["owner_busy"] = _DRY_OB
        mark("滚动", True, dry=True)
        return 0, _sout
    _parked = None
    # 2026-11-24：客户区中心也要先真把光标移过去——mouse_event 的滚轮落在「光标当前处」，
    # 不移动就会出现「护栏点说在内容区、实际滚在标题栏」的错位（剪辑师报的正是这种）。
    if _src != "cursor":
        _okp, _parked = _park_cursor(sx, sy)
        if not _okp:
            _sout.update({"ok": False, "scroll_point": None, "cursor": _parked})
            _sout["why"] = _parked.get("why")
            mark("滚动", False, why="光标没到校验点")
            return 2, _sout
        # 2026-11-23（t7 残留观察，顺手补）：park 到发滚轮之间还有 ~0.15s，弹窗可能刚冒出来、
        # 窗口也可能换了——发滚轮前再轻量复查一次，变了一格都不滚。
        _cov2 = None if allow_covering else _covering_popup(sx, sy)
        if _cov2 is not None:
            _t2, _d2 = _popup_desc(_cov2)
            _sout.update({"ok": False, "scroll_point": None, "cursor": _parked,
                          "covered_by": _t2, "guard_step": "no_covering_popup",
                          "why": "移动光标后落点被 %s 挡住（%s）：已拒绝、未滚轮" % (_t2, _d2)})
            mark("滚动", False, why="移动后被弹窗挡住")
            return 2, _sout
        _h2, _c2, _t3 = window_at(sx, sy)
        if _g.get("window_hwnd") and int(_h2 or 0) != int(_g["window_hwnd"]):
            _sout.update({"ok": False, "scroll_point": None, "cursor": _parked,
                          "guard_step": "point_on_window",
                          "why": "移动光标后落点窗口变了（hwnd %r → %r）：已拒绝、未滚轮"
                                 % (_g.get("window_hwnd"), _h2)})
            mark("滚动", False, why="移动后窗口变了")
            return 2, _sout
    _spot = _cursor_pos() or [sx, sy]
    _sbox = _point_box(sx, sy)
    _sh0, _ = _hash_region(_sbox)
    rc7, b7 = run_motor("-Action", "scroll", "-Direction", _dir, "-Amount", _amount)
    mark("滚动", rc7 == 0, dir=_dir, amount=_amount)
    if rc7 == 6:
        return 6, {"ok": False, "why": "lock_blocked：另一个进程正在驱动（脊髓锁 15s）", "at": [sx, sy]}
    time.sleep(0.3)
    _sh1, _ = _hash_region(_sbox)
    _shifted = bool(_sh0 and _sh1 and _sh0 != _sh1)
    _sout.update({
        "ok": bool(rc7 == 0),
        # 滚到顶/到底本来就画面不变，所以 pixel_changed 只当观察值，不参与 ok
        "pixel_changed": _shifted,
        "hash_before": _sh0, "hash_after": _sh1,
        "scroll_point": [int(_spot[0]), int(_spot[1])],
        "cursor_parked": _parked,
    })
    # 2026-11-28（全面测试）：画面一点没变时把话说清楚，别让人以为滚了。
    # 不判 no_effect：滚到顶/到底本来就不该有变化，判失败会误伤正常调用。
    if rc7 == 0 and not _shifted:
        _sout["scroll_no_shift"] = True
        _sout["why"] = "画面没有变化（已到顶/到底，或内容不足一屏）：滚轮发了，但没有东西可滚"
    mark("回读判据", _sout["ok"], verb="scroll")
    return rc7, _sout


def _target_mod():
    """目标.py 只加载一次，挂在 sys.modules 上。

    2026-11-25（L0 目标缓存）：以前 find/click 每次都用 spec 重新 exec 目标.py，
    模块级状态（helper 管道、语义.py 的 uiautomation 初始化、L0 存储）每次都重建，
    光这一层就 40–150ms，把 L0 省下的 UIA 搜索全吃回去。缓存模块后，
    服务进程里第二次 find/click 只剩「查缓存 + ControlFromPoint 校验」。
    代价：改了 目标.py 要重启服务或设 SPINE_TARGET_RELOAD=1 才生效。
    """
    key = "_spine_target_mod_v1"
    m = sys.modules.get(key)
    if m is not None and not os.environ.get("SPINE_TARGET_RELOAD"):
        return m
    import importlib.util as _ilu
    spec = _ilu.spec_from_file_location("spine_target", os.path.join(HERE, "目标.py"))
    m = _ilu.module_from_spec(spec)
    spec.loader.exec_module(m)
    sys.modules[key] = m
    return m


def _cdp_for_window(win_title):
    """窗口 → 它的 CDP page（port/page/url）。

    2026-11-27（剪辑师实测报的）：Chromium/Electron 窗口用 printwindow 只能截一片空白，
    回执只说「建议改用 CDP」却不给端口，读的人容易理解成「脊髓做不了网页」，于是绕开脊髓
    自己写脚本。所以 see 里先问一次 CDP：有 page 就直接拒截图并给出端口和下一条命令。
    不是浏览器、没开调试端口、标题对不上 → 返回 (None, 原因)，see 照旧走 printwindow。
    """
    try:
        T = _target_mod()
        w, _wwhy = T.pick_window(win_title)
        if not w:
            return None, _wwhy or ("找不到窗口「%s」" % win_title)
        page, why = T.web_page_for_window(w)
        if not page:
            return None, why or "没有标题对得上的 CDP page"
        return {"port": int(page.get("port") or 0),
                "page": (page.get("title") or "")[:80],
                "url": (page.get("url") or "")[:120]}, ""
    except Exception as e:
        return None, "%s: %s" % (e.__class__.__name__, e)


MSG_LEDGER = os.path.join(HERE, "动作账本.jsonl")
MSG_WHITELIST = os.path.join(HERE, "消息动作白名单.json")


def _ledger(kind, **kw):
    """动作账本：一行一条 JSON。谁动了机器都要留痕（2026-11-27 炒股专家绕闸后加的）。"""
    try:
        rec = {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "kind": kind, "pid": os.getpid(),
               "owner": os.environ.get("SPINE_OWNER", ""), "seq": os.environ.get("SPINE_SEQ", "")}
        rec.update(kw)
        with open(MSG_LEDGER, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _msg_whitelist():
    try:
        with open(MSG_WHITELIST, "r", encoding="utf-8") as f:
            d = json.load(f)
        out = [str(x).strip().lower() for x in d if str(x).strip()]
    except Exception:
        out = []
    # 临时放行（测试/一次性）：SPINE_MSG_ALLOW="a.exe,b.exe"，不落文件
    out += [x.strip().lower() for x in str(os.environ.get("SPINE_MSG_ALLOW", "")).split(",") if x.strip()]
    return out


def _win_exe(hwnd):
    import ctypes
    from ctypes import wintypes
    k = ctypes.windll.kernel32
    u = ctypes.windll.user32
    pid = wintypes.DWORD()
    u.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
    k.OpenProcess.restype = wintypes.HANDLE
    h = k.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return "", pid.value
    try:
        buf = ctypes.create_unicode_buffer(1024)
        n = wintypes.DWORD(1024)
        if not k.QueryFullProcessImageNameW(wintypes.HANDLE(h), 0, buf, ctypes.byref(n)):
            return "", pid.value
        return os.path.basename(buf.value), pid.value
    finally:
        k.CloseHandle(wintypes.HANDLE(h))


def _win_basic(hwnd):
    import ctypes
    u = ctypes.windll.user32
    cls = ctypes.create_unicode_buffer(256)
    u.GetClassNameW(int(hwnd), cls, 256)
    n = int(u.GetWindowTextLengthW(int(hwnd)))
    tit = ctypes.create_unicode_buffer(n + 1)
    u.GetWindowTextW(int(hwnd), tit, n + 1)
    rc = ctypes.wintypes.RECT() if hasattr(ctypes, "wintypes") else None
    import ctypes.wintypes as wt
    rc = wt.RECT()
    u.GetWindowRect(int(hwnd), ctypes.byref(rc))
    return {"hwnd": int(hwnd), "class": cls.value, "title": tit.value,
            "rect": [rc.left, rc.top, rc.right - rc.left, rc.bottom - rc.top]}


VK_NAMES = {"ENTER": 0x0D, "RETURN": 0x0D, "ESC": 0x1B, "TAB": 0x09, "SPACE": 0x20,
            "UP": 0x26, "DOWN": 0x28, "LEFT": 0x25, "RIGHT": 0x27, "HOME": 0x24, "END": 0x23,
            "PGUP": 0x21, "PGDN": 0x22, "DEL": 0x2E, "DELETE": 0x2E, "BACK": 0x08, "BACKSPACE": 0x08}


def _vk_of(k):
    k = str(k).strip().upper()
    if k in VK_NAMES:
        return VK_NAMES[k], None
    if len(k) >= 2 and k[0] == "F" and k[1:].isdigit() and 1 <= int(k[1:]) <= 24:
        return 0x70 + int(k[1:]) - 1, None
    if len(k) == 1 and (k.isalnum()):
        return ord(k), None
    return None, "不认识的键：" + k


def msg_cmd():
    """2026-11-27：给窗口直接发消息（PostMessage/SendMessage），不移动鼠标、不抢前台。

    为什么：同花顺交易端是 MFC 自绘，UIA 只有 Pane、没有 Value/Invoke，坐标点还容易被
    桌宠或弹层吞掉。这类控件用 BM_CLICK / WM_KEYDOWN 比坐标点稳。
    边界：只对 消息动作白名单.json 里的 exe 生效；必须显式给 --hwnd（不按标题猜，避免发错窗口）；
         每次调用（含拒绝、含 dry）都写 动作账本.jsonl。
    """
    import ctypes
    from ctypes import wintypes
    u = ctypes.windll.user32
    u.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    u.SendMessageW.restype = ctypes.c_ssize_t
    u.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    u.PostMessageW.restype = wintypes.BOOL
    t0 = time.time()
    dry = has("--dry")
    # 只读：列出子窗口，让人挑 hwnd（不点、不发、不写账本）
    if has("--list"):
        _w = arg("--window", "") or ""
        _h = _hwnd_for_title(_w) if _w else 0
        if not _h:
            return 2, json.dumps({"ok": False, "why": "给 --window 才列得出子窗口"}, ensure_ascii=False)
        items = []
        CB = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
        def _cb(ch, lp):
            try:
                inf = _win_basic(ch)
                if u.IsWindowVisible(ch):
                    items.append(inf)
            except Exception:
                pass
            return True
        u.EnumChildWindows(wintypes.HWND(_h), CB(_cb), 0)
        return 0, json.dumps({"ok": True, "window": _w, "hwnd": int(_h), "children": items[:120],
                              "n": len(items)}, ensure_ascii=False)
    hwnd = str(arg("--hwnd", "") or "").strip()
    if not hwnd.isdigit():
        return 2, json.dumps({"ok": False, "why": "msg 必须显式给 --hwnd <数字>（先用 msg --window X --list 找按钮句柄）"}, ensure_ascii=False)
    h = int(hwnd)
    if not u.IsWindow(wintypes.HWND(h)):
        return 2, json.dumps({"ok": False, "why": "句柄无效或窗口已关闭：%s" % hwnd}, ensure_ascii=False)
    act = str(arg("--act", "click") or "click").strip().lower()
    exe, pid = _win_exe(h)
    base = {"act": act, "hwnd": h, "exe": exe, "pid": pid, "dry": dry}
    wl = _msg_whitelist()
    if exe.lower() not in wl:
        _ledger("msg_refused", reason="not_whitelisted", exe=exe, hwnd=h, act=act)
        return 2, json.dumps(dict(base, ok=False,
                              why="进程 %s 不在 消息动作白名单.json 里（当前：%s）；确认要发就把它加进去" % (exe or "?", ",".join(wl) or "空")),
                             ensure_ascii=False)
    info = _win_basic(h)
    base.update({"class": info["class"], "title": info["title"], "rect": info["rect"]})
    # 归属：发消息不抢焦点，但可能触发真动作（下单按钮），所以照样排在别人的锁后面
    _ow = _owner_load()
    _oe = _ow.get(str(h))
    _me = _owner_name()
    if _owner_live(_oe) and not (_me and str(_oe.get("owner")) == _me):
        _ledger("msg_refused", reason="owner_busy", hwnd=h, owner=str(_oe.get("owner")))
        return 7, json.dumps(dict(base, ok=False, code="owner_busy", owner=str(_oe.get("owner")),
                                  why="窗口被 %s 占用；消息动作也要排队" % _oe.get("owner")), ensure_ascii=False)
    if not dry and _me:
        try:
            _oe = {"owner": _me, "at": time.time(), "ttl": OWNER_TTL, "why": "msg"}
            _ow[str(h)] = _oe
            _owner_save(_ow)
        except Exception:
            pass
    if act == "click":
        if dry:
            _ledger("msg_dry", act="click", hwnd=h, exe=exe)
            return 0, json.dumps(dict(base, ok=True, would_post="BM_CLICK"), ensure_ascii=False)
        ok = bool(u.PostMessageW(wintypes.HWND(h), 0x00F5, 0, 0))
        _ledger("msg_click", hwnd=h, exe=exe, ok=ok, class_=info["class"], title=info["title"])
        return (0 if ok else 9), json.dumps(dict(base, ok=ok, posted="BM_CLICK",
                                                note="BM_CLICK 只代表消息投递成功，不代表按钮真响应；要确认请回读界面"),
                                               ensure_ascii=False)
    if act == "key":
        keys = [x for x in re.split(r"[,\s]+", str(arg("--keys", "") or "")) if x]
        if not keys:
            return 2, json.dumps(dict(base, ok=False, why="key 缺 --keys（例：--keys F1 或 --keys F1,F2）"), ensure_ascii=False)
        vks, bad = [], []
        for k in keys:
            v, err = _vk_of(k)
            (vks.append((k, v)) if v else bad.append(err))
        if bad:
            return 2, json.dumps(dict(base, ok=False, why="; ".join(bad)), ensure_ascii=False)
        if dry:
            _ledger("msg_dry", act="key", hwnd=h, exe=exe, keys=[k for k, _ in vks])
            return 0, json.dumps(dict(base, ok=True, would_send=[k for k, _ in vks]), ensure_ascii=False)
        sent = []
        for name, vk in vks:
            sc = u.MapVirtualKeyW(vk, 0)
            down = 1 | (int(sc) << 16)
            up = down | (1 << 30) | (1 << 31)
            u.PostMessageW(wintypes.HWND(h), 0x0100, vk, down)
            u.PostMessageW(wintypes.HWND(h), 0x0101, vk, up)
            sent.append(name)
            time.sleep(0.05)
        _ledger("msg_key", hwnd=h, exe=exe, keys=sent, title=info["title"])
        return 0, json.dumps(dict(base, ok=True, sent=sent,
                                  note="只投递了 WM_KEYDOWN/UP；控件不响应就先 SetFocus 或改用 key 动词"),
                                 ensure_ascii=False)
    if act == "text":
        txt = str(arg("--text", "") or "")
        if not txt:
            return 2, json.dumps(dict(base, ok=False, why="text 缺 --text"), ensure_ascii=False)
        if dry:
            _ledger("msg_dry", act="text", hwnd=h, exe=exe, chars=len(txt))
            return 0, json.dumps(dict(base, ok=True, would_settext_chars=len(txt)), ensure_ascii=False)
        # 指针必须指向活着的缓冲区：直接 cast(c_wchar_p(txt)) 会在调用前被回收，控件收到乱码
        _src = ctypes.create_unicode_buffer(txt)
        ptr = ctypes.cast(_src, ctypes.c_void_p).value
        r = u.SendMessageW(wintypes.HWND(h), 0x000C, 0, ptr)
        time.sleep(0.1)
        # 跨进程 GetWindowTextW 只回缓存的标题（对 .NET/MFC 自绘控件是空的），要真读内容得发 WM_GETTEXT
        _buf = ctypes.create_unicode_buffer(2048)
        u.SendMessageW(wintypes.HWND(h), 0x000D, 2048, ctypes.cast(_buf, ctypes.c_void_p).value)
        back = _buf.value
        _ledger("msg_text", hwnd=h, exe=exe, chars=len(txt), readback_ok=(back == txt))
        return 0, json.dumps(dict(base, ok=True, settext_ret=int(r), readback=back, readback_ok=(back == txt),
                                  note="WM_SETTEXT 对 MFC/自绘输入框经常不生效；readback_ok=false 就说明这个控件吃不到"),
                                 ensure_ascii=False)
    return 2, json.dumps(dict(base, ok=False, why="--act 只认 click / key / text"), ensure_ascii=False)

def ledger_cmd():
    """外部调用方跑完原始输入后必须来记一行：python 脊髓统.py ledger --kind bypass --note "..."。
    脊椎自己不拦别人发 SendInput（技术上拦不住），但账本让事后能追。
    """
    n = str(arg("--note", "") or "").strip()
    if not n:
        return 2, json.dumps({"ok": False, "why": "ledger 缺 --note（写清是谁、动了哪个窗口、为什么绕）"}, ensure_ascii=False)
    k = str(arg("--kind", "bypass") or "bypass")
    _ledger(k, note=n[:500], extra=str(arg("--extra", "") or "")[:200])
    return 0, json.dumps({"ok": True, "kind": k, "ledger": MSG_LEDGER}, ensure_ascii=False)


def _ops_parse(spec):
    """批量动作的输入：直接给 JSON，或给文件路径；两种形状都收——[{do:..},..] 或 {ops:[...]}"""
    s = str(spec or "").strip()
    if not s:
        return None, "缺 --ops <JSON> 或 --ops-file <路径>"
    if s.lower().endswith(".json") and os.path.exists(s):
        try:
            s = open(s, encoding="utf-8").read()
        except Exception as e:
            return None, "读不了 ops 文件：%s" % str(e)[:120]
    try:
        d = json.loads(s)
    except Exception as e:
        return None, "ops 不是合法 JSON：%s" % str(e)[:120]
    if isinstance(d, dict):
        d = d.get("ops")
    if not isinstance(d, list) or not d:
        return None, "ops 需要一个非空数组，每项形如 {\"do\":\"click\",\"window\":\"计算器\",\"name\":\"7\"}"
    return d, ""


def _run_op_isolated(verb, argv, timeout_ms):
    """单步带超时执行：起子进程跑这一步，到点直接杀。

    为什么不用进程内 main() + 线程：反射服务 8811 是常驻进程，强杀线程会留下半截状态，
    下一次请求可能踩到；子进程被杀只影响这一条回执。
    """
    try:
        p = subprocess.run([PY, os.path.join(HERE, "脊髓统.py")] + list(argv[1:]),
                           capture_output=True, text=True, encoding="utf-8", errors="replace",
                           env=ENV, creationflags=NO_WIN,
                           timeout=max(0.05, float(timeout_ms) / 1000.0))
        return p.returncode, ((p.stdout or "") + (p.stderr or "")).strip(), False
    except subprocess.TimeoutExpired:
        d = {"ok": False, "reason": "timeout", "timeout_ms": timeout_ms,
             "why": "步骤 %s 超过 %dms 上限，已终止" % (verb, timeout_ms)}
        return 124, json.dumps(d, ensure_ascii=False), True


def ops_cmd(spec=None):
    """25.24：一次进程跑一串动作。原来每一步都要起一次 python（约 250ms 固定开销），
    连着点五下就把 1.2 秒花在启动上；现在把整串交给一个进程，逐步回执。
    每步仍然各走自己的 STOP / 归属 / 让位闸 / 落点校验——批量不是绕过，只是省启动。
    输入：--ops '[{"do":"click","window":"计算器","name":"7"},{"do":"key","keys":"ENTER"}]'
          --ops-file D:\\...\\ops.json  （文件优先，路径以 .json 结尾且存在才读）
    stop_on_fail 默认 true；某步 rc!=0 就停，结果里 remaining 会写还剩几步没跑。
    25.36：某步可带 "timeout_ms": <毫秒>——给了就在子进程里跑，到点杀掉并回
    rc=124 / timed_out=true（不把常驻服务拖住）；不给仍按老路进程内跑。"""
    import io
    global _T
    _outer_T = _T          # 外层那条 ops 的 trace 先收起来，逐步各记一条，最后再还给外层
    spec = spec or arg("--ops", "") or arg("--ops-file", "")
    ops, err = _ops_parse(spec)
    if err:
        return 2, json.dumps({"ok": False, "why": err}, ensure_ascii=False)
    steps = []
    t_all = time.time()
    ok_n = 0
    stopped_by = None
    for i, op in enumerate(ops):
        if os.path.exists(os.path.join(HERE, "STOP")):
            stopped_by = "STOP"
            break
        if not isinstance(op, dict):
            steps.append({"i": i, "ok": False, "rc": 2, "why": "第 %d 项不是对象" % i})
            break
        verb = str(op.get("do") or op.get("verb") or "").strip()
        if not verb or verb == "ops":
            steps.append({"i": i, "do": verb, "ok": False, "rc": 2, "why": "缺 do，或不能在 ops 里再套 ops"})
            break
        argv = ["脊髓统.py", verb]
        for k, v in op.items():
            if k in ("do", "verb", "stop_on_fail", "note", "timeout_ms"):
                continue
            if v is True:
                argv.append("--" + k)
            elif v is None or v is False:
                continue
            else:
                argv += ["--" + k, str(v)]
        # 2026-11-28.43：服务里跑 ops/selfcheck 时，子步骤会回调 8811（/status 等），单 worker 会自锁；
        # 标了 skip_in_service 的步骤在服务内直接跳过并如实记账。
        if op.get("skip_in_service") and os.environ.get("SPINE_IN_SERVICE") == "1":
            steps.append({"i": i, "do": verb, "ok": True, "skipped": True,
                          "why": "服务内跳过：这一步会回调 8811，单 worker 会自锁；要验请走 CLI"})
            continue
        try:
            timeout_ms = int(op.get("timeout_ms") or 0)
        except (TypeError, ValueError):
            timeout_ms = 0
        t0 = time.time()
        timed_out = False
        if timeout_ms > 0:
            # 25.36：该步给了超时预算——用子进程跑，到点杀，不把常驻服务/主进程拖住。
            # 子进程自己会记 trace，这里不再包 trace_begin，免得一层 ops 记两条。
            rc, blob, timed_out = _run_op_isolated(verb, argv, timeout_ms)
            buf = None
        else:
            old_argv, old_out = sys.argv[:], sys.stdout
            buf = io.StringIO()
            _T = None
            try:
                trace_begin(verb)
            except Exception:
                pass
            try:
                sys.argv = argv
                sys.stdout = buf
                try:
                    rc, blob = main()
                except SystemExit as e:
                    rc, blob = (int(e.code) if isinstance(e.code, int) else 1), ""
                except Exception as e:
                    rc, blob = 1, json.dumps({"ok": False, "why": "未捕获异常：%s" % str(e)[:300]}, ensure_ascii=False)
            finally:
                sys.stdout = old_out
                sys.argv = old_argv
            try:
                trace_end(rc, blob)
            except Exception:
                pass
        d = None
        for line in reversed((str(blob or "") + chr(10) + (buf.getvalue() if buf is not None else "")).splitlines()):
            line = line.strip()
            if line.startswith("{"):
                try:
                    d = json.loads(line)
                    break
                except Exception:
                    continue
        _dok = bool(d.get("ok")) if (isinstance(d, dict) and "ok" in d) else (rc == 0)
        _stv = d.get("state") if isinstance(d, dict) else None
        if _stv not in RECEIPT_STATES:
            _stv = _receipt_state(d if isinstance(d, dict) else {"ok": _dok}, rc)
        st = {"i": i, "do": verb, "ok": _dok, "state": _stv,
              "rc": rc, "ms": int((time.time() - t0) * 1000), "result": d}
        if timeout_ms > 0:
            st["timeout_ms"] = timeout_ms
        if timed_out:
            st["timed_out"] = True
            # 2026-11-28.49：超时被掐不等于「找不到」——写清是哪一种，别让人猜。
            st["why"] = "超时：这一步 %dms 内没做完（不是找不到，是被预算掐了）" % timeout_ms
            if isinstance(d, dict):
                d.setdefault("why", st["why"])
                d.setdefault("reason", "timeout")
        if op.get("note"):
            st["note"] = str(op.get("note"))[:120]
        # 子进程里被超时杀掉时没有自己的回执，证据包在这里补；进程内那步通常已经写过。
        if _stv in ("refused", "no_effect") and isinstance(d, dict) and not d.get("evidence_dir"):
            _ev = _evidence_write(verb, d, _stv, rc)
            if _ev:
                d["evidence_dir"] = _ev
        steps.append(st)
        if rc == 0:
            ok_n += 1
        elif op.get("stop_on_fail", True):
            break
    _T = _outer_T
    left = len(ops) - len(steps)
    out = {"ok": (left == 0 and ok_n == len(steps) and not stopped_by),
           "n": len(steps), "ok_n": ok_n, "total_ms": int((time.time() - t_all) * 1000),
           "steps": steps, "remaining": left}
    _states = [x.get("state") for x in steps]
    out["state"] = ("ok" if out["ok"] else
                    ("refused" if (stopped_by or "refused" in _states) else "no_effect"))
    out["layer"] = "ops"
    out["contract"] = RECEIPT_CONTRACT
    if stopped_by:
        out["stopped"] = True
        out["why"] = "STOP 文件出现，后续步骤没跑"
    return (0 if out["ok"] else 1), json.dumps(out, ensure_ascii=False)


_EVIDENCE_KEYS = ("window", "hwnd", "rect", "center", "at", "point", "box", "control_type",
                  "control_from", "channel", "source", "tier", "engine", "score", "resolved",
                  "would_click", "guard_step", "reason", "why", "degraded", "truncated",
                  "n", "candidates", "files", "image", "path", "fallback",
                  "type_clickable", "is_leaf", "ident", "changed", "pixel_changed")


def _step_proof(res):
    """从单步回执里挑「能拿去对质」的实测字段，而不是让人再跑一遍。"""
    if not isinstance(res, dict):
        return {}
    proof = {}
    for k in _EVIDENCE_KEYS:
        if k not in res:
            continue
        v = res[k]
        if k in ("candidates", "files") and isinstance(v, list):
            v = v[:3]
        if isinstance(v, (dict, list)):
            try:
                s = json.dumps(v, ensure_ascii=False)
                if len(s) > 500:
                    v = s[:500] + "…"
            except Exception:
                v = str(v)[:300]
        proof[k] = v
    return proof


RECEIPT_CONTRACT = "spine-receipt/1"
RECEIPT_STATES = ("ok", "no_effect", "refused")
EVIDENCE_DIR = os.path.join(BASE, "训练", "ui-detect", "失败证据")
EVIDENCE_CAP = 500


def _receipt_cmd():
    return sys.argv[1] if len(sys.argv) > 1 else "status"


def _receipt_point(d):
    """回执里有没有落点？at/center/point/clicked，退回 --x/--y。"""
    for k in ("at", "center", "point", "clicked"):
        v = d.get(k)
        if isinstance(v, dict):
            v = [v.get("x"), v.get("y")]
        if isinstance(v, (list, tuple)) and len(v) >= 2:
            try:
                return int(v[0]), int(v[1])
            except (TypeError, ValueError):
                pass
    try:
        return int(arg("--x")), int(arg("--y"))
    except (TypeError, ValueError):
        return None


def _receipt_window(d):
    return str(d.get("window") or d.get("window_title") or arg("--window", "") or "")[:120]


def _receipt_hwnd(d):
    for k in ("window_hwnd", "hwnd", "fg_after"):
        try:
            v = int(d.get(k) or 0)
            if v:
                return v
        except (TypeError, ValueError):
            pass
    try:
        return int(_hwnd_for_title(_receipt_window(d)) or 0)
    except Exception:
        return 0


def _receipt_refused(d):
    """守卫 / STOP / 规则 / 归属 / 定位失败——动作没发出去，才叫 refused。"""
    if d.get("stopped") or d.get("blocked"):
        return True
    if d.get("guard_step"):
        return True
    code = " ".join(str(d.get(k) or "") for k in ("reason", "code", "error"))
    if str(d.get("code") or "") == "owner_busy":
        return True
    if any(k in code for k in ("window_not_found", "rel_window_missing")) or code.strip().startswith("handle_"):
        return True
    why = str(d.get("why") or d.get("error") or "")
    # 窗口/名字根本没解析出来 = 拒绝，不是「做了没效果」。
    if any(k in why for k in ("解析失败", "窗口没定位", "没有标题包含", "找不到窗口", "找不到目标窗口",
                              "请写更精确的名字",
                              # 2026-11-28：参数不合法也是「没发出去」，别记成 no_effect
                              "缺坐标或坐标非法", "方向非法")):
        return True
    return any(k in why for k in ("已拒绝", "不抢前台", "挡住"))


# 2026-11-28：守卫自己就把回执标成 no_effect（参数缺失、焦点不可编辑…），
# 但那些动作根本没发出去，按契约该是 refused。三态里 refuse 这一档之前几乎没被用上，
# 账本上「没做」和「做了没效果」分不开，模型训练也就没法正确排除。
_GUARD_REASONS = ("empty_text", "empty_keys", "focus_not_editable", "window_minimized",
                  "window_not_found", "not_on_window", "use_cdp", "no_display",
                  "bad_point", "bad_dir", "text_unreadable", "unknown_verb")


def _receipt_state(d, rc):
    """25.36：把老回执归一成 ok|no_effect|refused（加法字段，不改 ok/rc）。"""
    if str(d.get("reason") or "") in _GUARD_REASONS:
        return "refused"
    if _receipt_refused(d):
        return "refused"
    s = str(d.get("state") or "")
    if s in RECEIPT_STATES:
        return s
    if "ok" in d:
        return "ok" if d.get("ok") is True else "no_effect"
    # 老动词（如 status）回执里没有 ok：按退出码归一，避免把成功读成 no_effect。
    return "ok" if rc == 0 else "no_effect"


def _evidence_write(cmd, d, state, rc):
    """把一次失败钉成证据包：meta.json + 400x300 crop.png。
    SPINE_EVIDENCE=0 关；--no-snap 关；聚合回执（ops/selfcheck）不写，逐步已经写过。"""
    if os.environ.get("SPINE_EVIDENCE", "1").strip() == "0":
        return None
    if has("--no-snap") or d.get("steps"):
        return None
    if str(d.get("reason") or "") == "use_cdp":
        return None
    try:
        os.makedirs(EVIDENCE_DIR, exist_ok=True)
        today = time.strftime("%Y%m%d")
        used = sum(1 for n in os.listdir(EVIDENCE_DIR) if n.startswith(today + "-"))
        if used >= EVIDENCE_CAP:
            d["evidence_skipped"] = "daily_cap_%d" % EVIDENCE_CAP
            return None
        name = "%s-%s" % (time.strftime("%Y%m%d-%H%M%S") + "-" + ("%03d" % int((time.time() % 1) * 1000)),
                          cmd)
        path = os.path.join(EVIDENCE_DIR, name)
        os.makedirs(path, exist_ok=False)
        pt = _receipt_point(d)
        hwnd = _receipt_hwnd(d)
        rect = None
        if hwnd:
            try:
                rect = _win_basic(hwnd).get("rect")
            except Exception:
                rect = None
        if not pt and rect:
            pt = (int(rect[0]) + int(rect[2]) // 2, int(rect[1]) + int(rect[3]) // 2)
        if not pt:
            try:
                import ctypes
                u = ctypes.windll.user32
                pt = (u.GetSystemMetrics(0) // 2, u.GetSystemMetrics(1) // 2)
            except Exception:
                pt = (0, 0)
        x, y = int(pt[0]), int(pt[1])
        box = (max(0, x - 200), max(0, y - 150), max(0, x - 200) + 400, max(0, y - 150) + 300)
        crop = None
        try:
            from PIL import Image, ImageGrab
            im = ImageGrab.grab(bbox=box, all_screens=True).convert("RGB")
            canvas = Image.new("RGB", (400, 300), (0, 0, 0))
            canvas.paste(im, (0, 0))
            canvas.save(os.path.join(path, "crop.png"))
            crop = "crop.png"
        except Exception as e:
            d["crop_error"] = str(e)[:120]
        meta = {"contract": RECEIPT_CONTRACT, "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "verb": cmd, "state": state, "rc": rc, "ok": d.get("ok"),
                "why": str(d.get("why") or d.get("error") or "")[:300],
                "guard_step": d.get("guard_step") or "", "at": [x, y], "box": list(box),
                "hwnd": hwnd, "window": _receipt_window(d),
                "args": sys.argv[1:8], "crop": crop}
        with open(os.path.join(path, "meta.json"), "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False, indent=1)
        return os.path.relpath(path, BASE).replace("\\", "/")
    except Exception as e:
        d["evidence_error"] = str(e)[:120]
        return None


# ===== A5 回执收敛（2026-11-28 core）=====
_RECEIPT_BUDGET_BYTES = 1500
_RECEIPT_FOLD_DIR = os.path.join(BASE, "训练", "ui-detect", "回执折叠")
_RECEIPT_KEEP = ("ok", "state", "contract", "layer", "verb", "name", "query", "window",
                 "at", "ms", "actual_ms", "over_budget", "budget_ms",
                 "reason", "why", "next", "code", "error", "rc", "evidence_dir",
                 "evidence_path", "n", "count", "ok_n", "failed_steps", "state_why",
                 # 2026-11-28：状态差是「点没点中」的核心证据，折叠后必须还看得见
                 "effect", "window_changed", "window_diff", "state_fields",
                 # 视觉差异反射：变化在哪、离落点多远，折叠后也得留着，不然问「点偏没有」答不出来
                 "diff_center", "diff_distance", "diff_far_from_target", "effect_hint",
                  # 网页落地证据：点完这个点上是谁（elementFromPoint）
                  "hit_after", "hit_same",
                 "negative_n", "negative_ok_n", "failed_negative", "total_ms",
                 # 2026-11-30：find 的预算账要能看见——跳了哪层、花了多久、死线多少
                 "elapsed_ms", "deadline_ms", "skipped",
                 # 2026-11-30：坐标就是结论本身。折叠时把 rect/center/box 弄丢，调用方拿到
                 # ok:true 却没坐标（历史 trace 里「act 找到了但没给出坐标」两次）——必须留。
                 "rect", "center", "box", "tier", "source", "score", "candidates", "auto_picked")

_NEXT_HINTS = {
    "empty_text": "补 --text <内容>（不能为空）",
    "empty_keys": "补 --keys <键名>（如 {F5} 或 ^s）",
    "focus_not_editable": "先 --name <输入框> 定位到可编辑控件再打字",
    "window_minimized": "先恢复窗口（任务栏图标或 Alt+Tab）再重试",
    "window_not_found": "用 --window <更精确标题>，或先 status/see 看当前有哪些窗口",
    "not_on_window": "把目标窗口切前台，或补 --window 指定",
    "use_cdp": "网页壳改走 CDP 名字层：find --by web，别走像素",
    "no_display": "目标窗口可能最小化/已关，先恢复再试",
    "bad_point": "补有效 --x --y 或 --name，坐标需落在窗口内",
    "bad_dir": "--dir 只支持 up/down/left/right",
    "text_unreadable": "目标字回读不到，换更清晰的窗口或先切前台",
    "timeout": "目标没在预算内就位，加大 --budget-ms 或换窗口",
    "rel_window_missing": "补 --window <目标窗口标题>，相对定位要有基准窗口",
    "rel_window_dead": "基准窗口已关，重新打开后再定位",
    "foreground_not_target": "先 --window <目标窗口> 切前台再发动作",
    "idle_ge_4s": "刚有键鼠操作，等她停手满 4 秒再发",
}


def _next_for(d):
    """拒绝回执补 next：按 reason/code/why/error/hint 给一句「下一步能做什么」；没有就返回空串。"""
    reason = str(d.get("reason") or "")
    code = str(d.get("code") or "")
    why = str(d.get("why") or "")
    error = str(d.get("error") or "")
    hint = str(d.get("hint") or "")
    blob = " ".join(x for x in (reason, code, why, error, hint) if x)
    if d.get("stopped") or d.get("blocked"):
        return "STOP 急停已触发，先确认原因并清 STOP 标记再重试"
    if d.get("guard_step"):
        return "守卫拦下，先看 guard_step 是哪一步、补齐参数/前置再重试"
    if code == "owner_busy":
        return "目标窗口正被别人操作，等她停手 4 秒再试"
    if reason in _NEXT_HINTS:
        return _NEXT_HINTS[reason]
    if reason.startswith("handle_"):
        return "句柄失效，用 find 重新定位，别复用旧 H1 句柄"
    if "window_not_found" in code or "rel_window" in code:
        return "用 --window <更精确标题>，或先 status/see 看当前窗口"
    for k, hint2 in (("解析失败", "名字没解析出来，换更精确 --name 或加 --by uia"),
                     ("窗口没定位", "用 --window <更精确标题> 定位窗口"),
                     ("找不到窗口", "先 status/see 看当前窗口，再给精确标题"),
                     ("请写更精确的名字", "换更精确 --name，或 --by uia 走 UIA 名字层"),
                     ("缺坐标或坐标非法", "补 --x --y 或 --name 定位"),
                     ("坐标越界", "给落在屏幕内的 --x --y，或 --name 按名字定位"),
                     ("方向非法", "--dir 只支持 up/down/left/right")):
        if k in blob:
            return hint2
    if hint:
        return hint
    return ""


def _fold_receipt(d, cmd):
    # 2026-11-28.51：失败回执必须能机读——缺 reason 的（如「名字没解析出来」那条）补一个稳定值。
    if isinstance(d, dict) and not d.get("ok") and not d.get("reason"):
        d["reason"] = "target_missing" if "解析失败" in str(d.get("why", "")) else "failed"
    # 2026-11-28.51：拒绝必须带下一步（干净会话就是被「没下一步」劝去绕路的）
    if isinstance(d, dict) and not d.get("ok") and not (d.get("next") or d.get("next_cmd")):
        _nx = ""
        try:
            _nx = _next_for(d.get("reason") or "", d.get("why") or "", d.get("code") or "")
        except Exception:
            _nx = ""
        if _nx:
            d["next"] = _nx
    """默认回执 ≤1500 字节：超限就把全量写到回执折叠目录，回执只留结论+失败步骤+证据路径。
    --full 给全量；不改 ok/rc/state，语义不变。"""
    if has("--full"):
        return json.dumps(d, ensure_ascii=False)
    full = json.dumps(d, ensure_ascii=False)
    if len(full.encode("utf-8")) <= _RECEIPT_BUDGET_BYTES:
        return full
    path = None
    try:
        os.makedirs(_RECEIPT_FOLD_DIR, exist_ok=True)
        fp = os.path.join(_RECEIPT_FOLD_DIR, "%s-%s-receipt.json" % (
            time.strftime("%Y%m%d-%H%M%S"), cmd or "verb"))
        with open(fp, "w", encoding="utf-8") as f:
            f.write(full)
        path = os.path.relpath(fp, BASE).replace("\\", "/")
    except Exception as e:
        d["fold_error"] = str(e)[:120]
    keep = {k: d[k] for k in _RECEIPT_KEEP if k in d}
    # 2026-11-29：scan 是「找不到时扫一眼」的结果，属于结论的一部分——
    # 被 1500B 折叠掉等于白扫（实测：扫了 3 秒，回执里一个字都没有）。
    for _sk in ("scan", "scan_note", "scan_err"):
        if _sk in d:
            keep[_sk] = d[_sk]
    # 2026-11-28：click 回执的 steps 是鼠标分几步（int），不是步骤列表——
    # 直接迭代会抛 'int' object is not iterable，整个包装失败、回执退回未加 state 的原样。
    _steps = d.get("steps")
    _steps = _steps if isinstance(_steps, list) else []
    _bad = [st.get("do") or st.get("step") or "?"
            for st in _steps if isinstance(st, dict) and st.get("ok") is not True]
    if _bad:
        keep["failed_steps"] = _bad
    keep["steps_omitted"] = len(_steps)
    keep["full_hint"] = "回执超 %dB 已折叠，全量加 --full" % _RECEIPT_BUDGET_BYTES
    if path:
        keep["evidence_path"] = path
    return json.dumps(keep, ensure_ascii=False)


def _receipt_wrap(rc, blob, cmd=None, elapsed_ms=None):
    """25.36：所有动词的出口都从这里过一遍——补 state/contract/layer，失败时落证据包。
    A5（2026-11-28 core）：拒绝回执补 next；--budget-ms 标 over_budget；默认回执折叠 ≤1500B。"""
    d = _parse_json_blob(blob)
    if not isinstance(d, dict):
        return blob
    cmd = cmd or _receipt_cmd()
    if "state" not in d:
        d["state"] = _receipt_state(d, rc)
    if d["state"] not in RECEIPT_STATES:
        d["state"] = "no_effect"
    d.setdefault("contract", RECEIPT_CONTRACT)
    d.setdefault("layer", "verb")
    # 2026-11-29.61：每个回执都带 ms（这次调用的总耗时）。以前只有给了 --budget-ms 才落 actual_ms，
    # 结果「迅捷」这条只能靠感觉说。有了 ms，bench 和任何调用方都能直接算 p50/p95。
    if isinstance(elapsed_ms, int) and "ms" not in d:
        d["ms"] = elapsed_ms
    # A5：拒绝回执补 next（只加不覆盖已有 next）
    if d["state"] == "refused" and not d.get("next"):
        _nx = _next_for(d)
        if _nx:
            d["next"] = _nx
    # A5：--budget-ms 每步超预算标记（只标不改 ok/rc，动作照常完成）
    _budget_raw = arg("--budget-ms", "")
    if _budget_raw and isinstance(elapsed_ms, int):
        try:
            _b = max(1, int(float(_budget_raw)))
        except (TypeError, ValueError):
            _b = None
        if _b is not None:
            d["actual_ms"] = elapsed_ms
            d["budget_ms"] = _b
            if elapsed_ms > _b:
                d["over_budget"] = True
    # 25.37：契约里写了 target/identity，但 find/click 过去只有零散字段（rect/box/at/uia_identity）。
    # 这里补两个只增不改名的别名，下游按契约读就不用记每家的字段名。
    _res = d.get("resolved") if isinstance(d.get("resolved"), dict) else {}
    if "target" not in d:
        _nm = d.get("name") or d.get("query") or d.get("uia_name") or _res.get("name")
        _rc = d.get("rect") or d.get("box") or _res.get("rect")
        _ct = d.get("center") or d.get("at") or d.get("point") or _res.get("center")
        if _nm or _rc or _ct:
            d["target"] = {"name": _nm, "rect": _rc, "center": _ct}
    if "identity" not in d:
        if isinstance(d.get("uia_identity"), dict):
            d["identity"] = d["uia_identity"]
        elif _res or d.get("control_type") or d.get("handle"):
            d["identity"] = {"name": _res.get("name") or d.get("uia_name") or d.get("name"),
                             "type": d.get("control_type") or _res.get("control_type"),
                             "rect": _res.get("rect") or d.get("rect") or d.get("box"),
                             "handle": d.get("handle") if isinstance(d.get("handle"), str) else None}
    if d["state"] in ("refused", "no_effect"):
        ev = _evidence_write(cmd, d, d["state"], rc)
        if ev:
            d["evidence_dir"] = ev
    return _fold_receipt(d, cmd)


def selfcheck_cmd():
    """一条命令把「看→找→点(dry)→打(dry)→回读」跑一遍，出一张表 + 证据包。

    25.35 起只做 dry，不动鼠标——真要动手还是 click/type。
    25.36 起：
      - 顶层 state=ok|no_effect|refused（verdict 保留给老调用方，值相同）；
      - evidence 带每步实测（超时预算/ms/是否超时/窗口/坐标/来源/守卫拒绝原因）；
      - find/see 默认 1500ms、click 默认 3000ms 的硬超时，超时该步 rc=124、timed_out=true；
        可用 --timeout-find/--timeout-see/--timeout-click 覆盖（毫秒）。
    用法：selfcheck [--window <标题>] [--name <目标>] [--text <字>]（不给 --window 就自检前台窗口）
    """
    w = arg("--window", "")
    nm = arg("--name", "")
    tx = arg("--text", "")
    if not w:
        # 2026-11-28.43：不给 --window 就自检前台窗口（她问「selfcheck 怎么是红的」——其实是没给目标窗口）
        try:
            import 目标 as _T0
            _fw, _ = _T0.pick_window("")
            if _fw and _fw.get("title"):
                w = _fw["title"].lstrip("* ")  # 标题前面的 * 是未保存标记，当片段传进去会失配
        except Exception:
            pass
    if not w:
        return 2, json.dumps({"ok": False, "why": "selfcheck 需要 --window <标题片段>（也可以先让目标窗口在前台）"}, ensure_ascii=False)
    # 2026-11-28：默认 1500ms 在服务里会误杀——每步是独立子进程（启动≈200ms）+ 服务本身
    # 有其它请求在排队，实测 see 582ms/CLI 到服务里就 1536ms。放宽到 3s（click 4s）。
    # 2026-11-28.43：服务里单 worker 排队 + 子进程冷启，实测 see 3041ms 被 3000 误杀；统一放宽'
    budgets = {"find": 6000, "see": 8000, "click": 8000}
    for k, flag in (("find", "--timeout-find"), ("see", "--timeout-see"), ("click", "--timeout-click")):
        raw = arg(flag, "")
        if raw:
            try:
                budgets[k] = max(1, int(float(raw)))
            except (TypeError, ValueError):
                return 2, json.dumps({"ok": False, "why": "%s 需要毫秒数，收到 %r" % (flag, raw)}, ensure_ascii=False)
    _in_svc = os.environ.get("SPINE_IN_SERVICE") == "1"
    steps = [{"do": "status", "note": "服务/闸门/元素库"},
             {"do": "elements", "window": w, "note": "窗口控件树"},
             # see 对 Chromium 按设计回 rc=2/use_cdp（该走 CDP）；ops 默认遇非 0 就停，
             # 会让 selfcheck 永远跑不到 find/click。这一步单独关掉 stop_on_fail。
             {"do": "see", "window": w, "note": "看一眼窗口", "stop_on_fail": False, "skip_in_service": True}]
    if nm:
        steps += [{"do": "find", "window": w, "name": nm, "note": "按名字找"},
                  {"do": "click", "window": w, "name": nm, "dry": True, "note": "点（dry）"},
                  # 2026-11-28：这里原来写 {"do":"resolve"}，可 脊髓统.py 根本没有 resolve 动词
                  # （resolve 是 目标.py 的）——selfcheck 第 6 步必然 rc=2「未知动词: resolve」，
                  # 整条 verdict 被拖成失败。改用 find 再查一次（UIA 0 命中时它自己会兜到名字层）。
                  {"do": "find", "window": w, "name": nm,
                   "note": "回读身份（名字层）"}]
    if tx:
        steps.append({"do": "type", "window": w, "text": tx, "dry": True, "note": "打字（dry）"})
    for st in steps:
        if st["do"] in budgets:
            st["timeout_ms"] = budgets[st["do"]]
    rc, blob = ops_cmd(json.dumps(steps, ensure_ascii=False))
    try:
        d = json.loads(blob)
    except Exception:
        return 1, json.dumps({"ok": False, "why": "selfcheck 内部回执解析失败", "raw": str(blob)[:300]}, ensure_ascii=False)
    rows = []
    ev_steps = []

    def _implied_refusal(st):
        """守卫/规则拒绝才算 refused；超时（reason=timeout）只是没跑完，归 no_effect。"""
        res = st.get("result") or {}
        s = res.get("state")
        if s in RECEIPT_STATES:
            return s == "refused"
        if res.get("guard_step"):
            return True
        reason = str(res.get("reason") or "")
        return bool(reason) and reason != "timeout"

    for st in d.get("steps", []):
        res = st.get("result") or {}
        # 2026-11-28：Chromium 窗口 see 按设计回 reason=use_cdp（自己去走 CDP 名字层），
        # 这是「这条路不该看像素」，不是失败。selfcheck 里当通过，否则 DSH/网页壳永远判失败。
        if st.get("do") == "see" and (res.get("reason") == "use_cdp" or res.get("channel") == "cdp"):
            st = dict(st)
            st["ok"] = True
            st["note"] = (st.get("note") or "") + "（走 CDP，本步按通过）"
        layer = res.get("source") or res.get("channel") or res.get("engine") or res.get("fallback") or ""
        detail = res.get("why") or res.get("note") or res.get("reason") or ""
        timed_out = bool(st.get("timed_out"))
        budget = st.get("timeout_ms")
        ms = st.get("ms")
        # 带超时的步走在子进程里，ms 是父进程壁钟（含启动≈200ms）；给 250ms 余量，
        # 免得把「刚好在预算内跑完」误标成超预算。
        over = bool(budget and isinstance(ms, int) and (timed_out or ms > budget + 250))
        # 2026-11-28：超时的步子进程没回 why，detail 会空，看着像「看不见窗口」而不是「超预算」。
        # 这里补一句 step_timeout + 实际毫秒（剪辑师报的 28.46 偶发就是这种空 detail）。
        _det = str(detail)[:200]
        if not _det and timed_out:
            _det = "step_timeout: 超过 %s ms 未返回（子进程已终止，实际 %s ms）" % (budget, ms)
        rows.append({"step": st.get("do"), "note": st.get("note", ""), "ok": st.get("ok"),
                     "rc": st.get("rc"), "ms": ms, "timeout_ms": budget, "timed_out": timed_out,
                     "layer": layer, "guard": res.get("guard_step") or "",
                     "detail": _det})
        ev_steps.append({"step": st.get("do"), "ok": bool(st.get("ok")), "rc": st.get("rc"),
                         "state": (res.get("state") if res.get("state") in RECEIPT_STATES else
                                   ("ok" if st.get("ok") else
                                    ("refused" if _implied_refusal(st) else "no_effect"))),
                         "ms": ms, "timeout_ms": budget, "timed_out": timed_out,
                         "refused": _implied_refusal(st), "over_budget": over,
                         "proof": _step_proof(res)})
    bad = [r for r in rows if not r["ok"]]
    refused = any(x["state"] == "refused" for x in ev_steps)
    # 25.41：之前直接信 ops 的 ok，而 ops 按 rc 计数——see 对 Chromium 故意回 rc=2/use_cdp，
    # 于是六步全行 ok、failed 为空，整体却报 no_effect。整体状态从「行」推，不从 ops 的 ok 推。
    state = "ok" if (rows and not bad) else ("refused" if refused else "no_effect")
    if state == "refused":
        _ref = set(x["step"] for x in ev_steps if x["refused"] and not x["ok"])
        state_why = "; ".join("%s:%s" % (r["step"], r["detail"] or r["guard"]) for r in bad if r["step"] in _ref)[:300]
    elif state == "no_effect":
        state_why = ("未完成步骤：" + "，".join(
            "%s(%s)" % (r["step"], (r["detail"] or "无原因")[:60]) for r in bad))[:300]
    else:
        state_why = ""
    evidence = {"window": w, "name": nm, "state": state, "budgets_ms": budgets,
                "total_ms": d.get("total_ms"),
                "timed_out_steps": [x["step"] for x in ev_steps if x["timed_out"]],
                "refused_steps": [x["step"] for x in ev_steps if x["state"] == "refused"],
                "no_effect_steps": [x["step"] for x in ev_steps if x["state"] == "no_effect"],
                "over_budget_steps": [x["step"] for x in ev_steps if x["over_budget"]],
                "steps": ev_steps}
    # === 负向用例：该失败的时候必须真失败（2026-11-28）===
    # selfcheck 原来只测「能不能成」。于是工具报假成功时它一句都喊不出来——
    # 菜单上打字报 chars:6（字根本没进去）、空参数报 ok、守卫拦下的记成 no_effect，
    # 全是人肉一条条试才发现的。这一组每条都**该被拒**，只要有一条 ok=true 就是 bug。
    # 全部不动鼠标（只走参数校验和窗口解析），所以放在 dry 的 selfcheck 里安全。
    neg_cases = [
        {"do": "type", "window": w, "text": "", "stop_on_fail": False, "note": "空 text 必须拒"},
        {"do": "key", "window": w, "keys": "", "stop_on_fail": False, "note": "空 keys 必须拒"},
        {"do": "click", "window": w, "stop_on_fail": False, "note": "缺坐标必须拒"},
        {"do": "scroll", "window": w, "dir": "sideways", "stop_on_fail": False, "note": "非法方向必须拒"},
        {"do": "elements", "window": "__spine_selfcheck_no_such_window__",
         "stop_on_fail": False, "note": "不存在的窗口必须拒"},
    ]
    if has("--neg-selftest"):
        # 检查器自己也会瞎。混进一条「本来该成功」的用例，它必须被判 fail——
        # 要是这条也显示 held=true，说明这组负向用例根本没在起作用。
        neg_cases.append({"do": "status", "stop_on_fail": False,
                          "note": "[neg-selftest] status 该成功，这里必须被判 fail"})
    neg_out = []
    neg_bad = []
    try:
        _neg_rc, _neg_blob = ops_cmd(json.dumps(neg_cases, ensure_ascii=False))
        _neg_d = json.loads(_neg_blob)
    except Exception:
        _neg_d = {}
    for st in _neg_d.get("steps", []):
        res = st.get("result") or {}
        st_state = res.get("state") if res.get("state") in RECEIPT_STATES else (
            "ok" if st.get("ok") else "no_effect")
        # 「该失败」的用例：没成功就算守住；它要是 ok=true，就是它替我们成功了。
        held = st.get("ok") is not True
        item = {"case": st.get("do"), "note": st.get("note", ""), "held": bool(held),
                "state": st_state,
                "detail": str(res.get("reason") or res.get("why") or res.get("error") or "")[:120]}
        neg_out.append(item)
        if not held:
            neg_bad.append(item)
    evidence["negative_ok"] = not neg_bad
    evidence["negative_failed"] = [x["case"] for x in neg_bad]
    evidence["negative"] = neg_out
    # 25.38：默认只回摘要（rows 一行一步 + evidence），整棵控件树太重（几千字，
    # 下游 agent 每次都得截断读）。要全量回执用 --full。
    _full = has("--full")
    out = {"ok": (state == "ok" and not neg_bad), "window": w, "name": nm, "state": state,
           "verdict": ("fail" if (state != "ok" or neg_bad) else state),
           "state_why": state_why, "n": len(rows), "ok_n": len(rows) - len(bad),
           "ops_ok_n": d.get("ok_n"), "total_ms": d.get("total_ms"),
           "failed_steps": [r["step"] for r in bad], "rows": rows, "evidence": evidence,
           "negative": neg_out, "negative_n": len(neg_out),
           "negative_ok_n": len(neg_out) - len(neg_bad),
           "failed_negative": [x["case"] for x in neg_bad],
           "layer": "selfcheck", "contract": RECEIPT_CONTRACT, "brief": (not _full)}
    if _full:
        out["steps"] = d.get("steps")
    else:
        out["steps_omitted"] = len(d.get("steps") or [])
        out["full_hint"] = "需要每步原始回执（含 elements 全树）加 --full"
    return (0 if out["ok"] else 1), json.dumps(out, ensure_ascii=False)


_VERBS_QUICK = [
    "status", "see", "windows", "find", "act", "click", "rclick", "dbl", "hover",
    "drag", "type", "key", "scroll", "settext", "text", "verify", "wait", "observe",
    "elements", "icons", "learn", "popups", "plan", "ops", "sheet", "macro", "arc",
    "go", "msg", "ledger", "gate", "selfcheck", "lessons", "vitals", "models",
    "region", "preflight", "focus", "record",
]

# ==== 演示生成宏：record 记录脊髓执行过的动作，macro learn 把这段动作编成 chain ====
_REC_DIR = os.path.join(HERE, "录制")
_REC_FILE = os.path.join(_REC_DIR, "当前录制.jsonl")
_REC_STEP_VERBS = {"click", "dbl", "rclick", "act", "type", "key", "scroll", "settext", "msg", "drag"}
_REC_READ_VERBS = {"find", "verify", "wait", "see", "elements"}


def _rec_active():
    return os.path.exists(_REC_FILE)


def _args_dict(lst):
    d, i = {}, 0
    while i < len(lst):
        a = lst[i]
        if a.startswith("--"):
            if i + 1 < len(lst) and not lst[i + 1].startswith("--"):
                d[a] = lst[i + 1]
                i += 2
            else:
                d[a] = True
                i += 1
        else:
            i += 1
    return d


_REC_PENDING = []


def _rec_append(cmd):
    """先挂在内存里，等这次动词真跑完、rc==0 才落盘——拒掉的点击（被守卫拦、窗口没置前）
    录进宏只会让回放必挂。"""
    try:
        _REC_PENDING.append({"ts": int(time.time() * 1000), "verb": cmd,
                             "args": list(sys.argv[2:])})
    except Exception:
        pass


def _rec_flush(depth=0, ok=True):
    """把这次调用新增的步骤落盘（ok=False 就丢掉）。"""
    try:
        new = _REC_PENDING[depth:]
        del _REC_PENDING[depth:]
        if not ok or not new:
            return
        os.makedirs(_REC_DIR, exist_ok=True)
        with open(_REC_FILE, "a", encoding="utf-8") as f:
            for row in new:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _rec_load(path=None):
    p = path or _REC_FILE
    rows = []
    if os.path.exists(p):
        for line in open(p, encoding="utf-8"):
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except Exception:
                continue
    return rows


def _rec_op(row):
    v, d = row.get("verb"), _args_dict(row.get("args") or [])
    win = d.get("--window") if isinstance(d.get("--window"), str) else None
    if v in ("click", "act", "dbl", "rclick"):
        name = d.get("--name") or d.get("--text")
        if name:
            op = {"do": "click" if v == "act" else v, "name": name}
            if win: op["window"] = win
            if d.get("--by"): op["by"] = d.get("--by")
            return op
        if d.get("--x") is not None and d.get("--y") is not None:   # 坐标点击也编进去
            op = {"do": "click" if v == "act" else v, "x": d.get("--x"), "y": d.get("--y")}
            if win: op["window"] = win
            return op
        return None
    if v == "type":
        if not d.get("--text"):
            return None
        op = {"do": "type", "text": d.get("--text")}
        if win: op["window"] = win
        return op
    if v == "key":
        if not d.get("--keys"):
            return None
        op = {"do": "key", "keys": d.get("--keys")}
        if win: op["window"] = win
        return op
    if v == "scroll":
        op = {"do": "scroll", "dir": d.get("--dir", "down"), "amount": d.get("--amount", "3")}
        if win: op["window"] = win
        return op
    if v == "settext":
        if not d.get("--text"):
            return None
        op = {"do": "settext", "text": d.get("--text")}
        if win: op["window"] = win
        return op
    if v == "msg":
        op = {"do": "msg", "act": d.get("--act", "click")}
        for k in ("--name", "--text"):
            if d.get(k): op[k[2:]] = d.get(k)
        if win: op["window"] = win
        return op
    if v == "drag" and d.get("--from") and d.get("--to"):
        op = {"do": "drag", "from": d.get("--from"), "to": d.get("--to")}
        if win: op["window"] = win
        return op
    return None


def macro_learn(name, src=None, title=None):
    """把一段录制编成 宏/<id>.chain.json：requires 取出现最多的窗口，post 取最后一次 verify 的字。"""
    rows = _rec_load(src)
    if not rows:
        return 2, json.dumps({"ok": False, "why": "没有录制内容：先 spine record --action start，操作完再 record stop",
                              "file": src or _REC_FILE}, ensure_ascii=False)
    ops, wins, post_text = [], {}, None
    for row in rows:
        v = row.get("verb")
        if v in _REC_STEP_VERBS:
            op = _rec_op(row)
            if op:
                if ops and ops[-1] == op:
                    continue
                ops.append(op)
                if op.get("window"):
                    wins[op["window"]] = wins.get(op["window"], 0) + 1
        elif v == "verify":
            d = _args_dict(row.get("args") or [])
            if isinstance(d.get("--text"), str) and d.get("--text"):
                post_text = (d.get("--text"), d.get("--window") if isinstance(d.get("--window"), str) else None)
    if not ops:
        return 2, json.dumps({"ok": False, "why": "录制里没有可编成宏的动作（只录到查找/等待这类只读动作）",
                              "steps_seen": len(rows)}, ensure_ascii=False)
    win = max(wins, key=wins.get) if wins else None
    # 录制时通常是我先 focus 再动手，focus 本身不记；回放时若前台不是它，第一个 click 会被守卫拒。
    # 所以只要动作带窗口、录到的第一步又不是 focus，就在最前面补一条 focus。
    if win and (not ops or ops[0].get("do") != "focus"):
        ops.insert(0, {"do": "focus", "window": win})
    # 宏 id 有校验：只认小写字母/数字/._-，所以中文名进 title，id 另生成
    _id = re.sub(r"[^a-z0-9._-]+", "-", str(name or "").lower()).strip("-")
    if len(_id) < 2:
        _id = "demo-" + base36(int(time.time()))[-6:] if "base36" in globals() else "demo-" + str(int(time.time()))[-6:]
    _id = _id[:64]
    title_txt = title or ("演示生成：" + str(name or _id))
    chain = {
        "schema": 1, "id": _id, "title": title_txt,
        "business": "演示生成", "risk": "write",
        "requires": ([{"kind": "window", "title": win, "why": "这条链的动作用在这扇窗口里"}] if win else []),
        "source_arc": None, "params": {},
        "steps": [{"do": "ops", "ops": ops, "note": "由 spine record 录制生成"}],
        "post": ([{"kind": "expect", "window": post_text[1] or win, "text": post_text[0]}] if post_text else []),
        "notes": "演示一次→生成宏：动作来自实际执行序列；post 为空说明录制里没有 verify，跑完只保证动作发出去，不保证结果。",
    }
    out = os.path.join(HERE, "宏", _id + ".chain.json")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        json.dump(chain, f, ensure_ascii=False, indent=1)
    return 0, json.dumps({"ok": True, "file": out, "id": _id, "title": title_txt, "steps": len(ops),
                          "requires": chain["requires"], "post": chain["post"],
                          "hint": "试跑：spine macro --name %s --dry；没问题去掉 --dry" % _id},
                         ensure_ascii=False)



def _main_impl():
    global MODE, _DRY_OB
    # 2026-11-22（独立验收 #222403 实测发现）：这里以前**没**设 DPI awareness。
    # 动作.ps1/输入序列.ps1 都是 DPI-aware 物理坐标，而本进程不是 —— 于是：
    #   GetSystemMetrics 报 1707x960（真实 2560x1440），右下 1/3 屏幕被误判「越界」；
    #   WindowFromPoint 查的是逻辑坐标下的点，窗口守卫看错了位置（可能放过桌面、误拒真窗口）。
    # 必须在任何窗口/坐标计算之前调用，所以放在 main 第一行。
    _dpi()
    if has("--careful"):
        MODE = "careful"   # 2026-11-19：环境变量在 import 后改不了，命令行 --careful 也得真生效
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    # 2026-11-22：急停开关——STOP 文件存在时，所有会动手的动词一律拒绝（只读动词照常）。
    # 她和我在任何时刻都能 touch 一个文件刹车，不用 kill 进程。
    _stop = os.path.join(HERE, "STOP")
    if os.path.exists(_stop) and cmd in ("click", "rclick", "dbl", "drag", "hover", "type", "key",
                                         "scroll", "arc", "seq", "learn", "focus", "maximize_active", "msg", "ops",
                                         "scroll_bottom", "focus_input", "cleanup_edge"):
        return 3, json.dumps({"ok": False, "stopped": True,
                              "why": "STOP 文件存在：所有动手动作已停用（删掉 %s 恢复；只读动词如 status/see/icons/find 照常）" % _stop},
                             ensure_ascii=False)
    # 2026-11-27（keeper）：句柄统一入口——读句柄+校验+--refind 重定位，把坐标/窗口/hwnd 补回 argv。
    # 放在 STOP 之后、窗口归属守卫之前：坏/过期/失效句柄就地拒绝（鼠标一格没动），
    # 通过后 --window 已补上，归属守卫正好检查句柄带的那扇窗口。resolve/GetWindowRect 都只读、不动鼠标。
    _happ = _handle_apply(cmd)
    if _happ is not None:
        return _happ
    # 2026-11-25 t30：动手前查窗口归属。放在 STOP 之后、规则/守卫/任何 Win32 调用之前，
    # 保证「拒绝时鼠标一格都没动」。--dry 不碰机器，放行（只读探测不算抢窗口）。
    if cmd in OWNER_MOVING and not has("--dry"):
        _ob = _owner_guard(cmd)
        if _ob:
            return 7, json.dumps(_ob, ensure_ascii=False)
    if cmd in OWNER_MOVING and has("--dry"):
        # t31（P1）：排练不 claim、不拦（不该被挡），但回执里带上锁信息——干跑就能看见冲突
        _DRY_OB = _owner_peek(cmd)
    act_map = {"click": "click", "type": "type", "key": "type", "scroll": "click",
               "see": "click", "learn": "click"}
    if cmd in act_map:
        rr = check_rules(act_map[cmd], arg("--interface", ""))
        if rr.get("blocked"):
            return 1, json.dumps({"ok": False, "blocked": True, "rules": rr.get("rules")}, ensure_ascii=False)
        for rule in rr.get("rules", []):
            print("[规则 %s] %s  <- %s" % (rule["id"], "; ".join(rule["require"]), rule["why"]), file=sys.stderr)
    if _rec_active() and cmd != "record" and not has("--dry"):
        _rec_append(cmd)
    if cmd == "ops": return ops_cmd()
    if cmd == "selfcheck": return selfcheck_cmd()
    if cmd == "status": return status()
    if cmd in ("windows", "window", "list-windows"):
        # 2026-11-30：历史 trace 里「未知动词: window/windows」——目标.py 早就有 cmd_windows，
        # 只是这里没分发。列可见窗口是最常用的第一眼，不该报未知动词。
        return run_py("目标.py", "windows")
    if cmd == "preflight": return preflight_cmd()
    if cmd == "vitals": return vitals_cmd()
    if cmd == "models": return models_cmd()
    if cmd == "region": return region_cmd()
    if cmd == "popups": return popups_cmd()
    if cmd == "lessons": return lessons_cmd()
    if cmd == "plan": return plan_cmd()
    if cmd == "sheet":
        # 筛一张候选小表（本地筛完只送小图，省 token）
        _w = arg("--window", "")
        _a = ["--window", _w] if _w else []
        return run_py("筛图.py", *_a)
    if cmd == "settext":
        # 2026-11-19：UIA ValuePattern 直接写值——不点、不抢焦点、可读回
        _w = arg("--window", ""); _n = arg("--name", ""); _t = arg("--text", "")
        if not (_w and _n):
            return 2, json.dumps({"ok": False, "why": "settext 需要 --window 与 --name"}, ensure_ascii=False)
        return run_py("设值.py", "--window", _w, "--name", _n, "--text", _t)
    if cmd == "text":
        # 2026-11-19：按文字找元素（Windows 自带 OCR，返回屏幕坐标），可选 --click
        _w = arg("--window", "") or fg_title() or "@fg"
        rc_t, blob_t = run_py("脊髓2.py", "text", "--text", arg("--text", ""), "--window", _w)
        _d = {}
        for _line in reversed(blob_t.splitlines()):
            _s = _line.strip()
            if _s.startswith("{"):
                try:
                    _d = json.loads(_s); break
                except Exception:
                    continue
        if not has("--click"):
            return (0 if _d.get("ok") else 1), json.dumps(_d, ensure_ascii=False)
        _cands = _d.get("candidates") or []
        if not _cands:
            return 1, json.dumps({"ok": False, "why": "OCR 没找到该文字"}, ensure_ascii=False)
        # 2026-11-20 敏化（修）：这里在 main() 的 OCR 分支，没有 kind；键要用 OCR 出来的文字
        try:
            import importlib.util as _il3
            _sp3 = _il3.spec_from_file_location("elem_fb2", os.path.join(HERE, "元素反馈.py"))
            _fb2 = _il3.module_from_spec(_sp3); _sp3.loader.exec_module(_fb2)
            _tkey = str(_cands[0].get("text") or "")
            _pen = _fb2.penalty(_tkey) if _tkey else 1.0
            _raw = float(_cands[0].get("score") or 0)
            if _pen < 1.0 and _raw * _pen <= 0.5:
                return 1, json.dumps({"ok": False,
                                      "why": "敏化拒绝：这条元素历史失败多（权重 %.2f，加权分 %.2f ≤ 0.5）" % (_pen, _raw * _pen),
                                      "penalty": round(_pen, 3), "raw_score": _raw}, ensure_ascii=False)
        except Exception as _e:
            try:
                with open(os.path.join(HERE, "脊髓统-异常.log"), "a", encoding="utf-8") as _lf:
                    _lf.write("%s 敏化(OCR分支) 失败: %s\n" % (time.strftime("%H:%M:%S"), str(_e)[:120]))
            except Exception:
                pass
        _b = _cands[0]["box"]
        _fok, _fwhy = focus_window(_w.replace("(printwindow)", ""))
        if not _fok:
            return 1, json.dumps({"ok": False, "why": "置前失败：" + _fwhy}, ensure_ascii=False)
        _rc, _b2 = run_motor("-Action", "click", "-X", str(_b[0] + _b[2] // 2), "-Y", str(_b[1] + _b[3] // 2))
        if _rc == 6:
            return 6, json.dumps({"ok": False, "why": "lock_blocked"}, ensure_ascii=False)
        return _rc, json.dumps({"ok": _rc == 0, "clicked": [_b[0] + _b[2] // 2, _b[1] + _b[3] // 2],
                                "text": _cands[0].get("text"), "score": _cands[0].get("score"),
                                "note": _b2[-80:]}, ensure_ascii=False)
    if cmd == "focus":
        ok_f, why_f = focus_window(arg("--window", ""))
        mark("置前", ok_f, why=why_f)
        return (0 if ok_f else 1), json.dumps({"ok": ok_f, "why": why_f, "window": arg("--window", "")}, ensure_ascii=False)
    if cmd == "elements":
        # 2026-11-19：元素清单——不只给 box，还给 role + 文本（走 UIA；Chromium 需 --force-renderer-accessibility）
        # 2026-11-27（剪辑师实测：记事本上 30s/120s 都不返回）：UIA 深层枚举可能卡在某个 provider 上，
        # 这里给死预算：先让 语义.py 自己按 --timeout-ms 收口（有 truncated/degraded），
        # 外层再加一道进程超时；真超时就退回 Win32 子窗列表（毫秒级、没有语义），绝不无限等。
        win = arg("--window", "")
        if not win: return 2, "elements 需要 --window <窗口名>"
        _budget_ms = int(arg("--timeout-ms", "8000") or 8000)
        try:
            _rc_el, _b_el = run_py("语义.py", "tree", "--window", win, "--depth", arg("--depth", "10"),
                                   "--timeout-ms", str(_budget_ms),
                                   timeout=max(6.0, _budget_ms / 1000.0 + 6.0))
        except subprocess.TimeoutExpired:
            _fb = _win32_tree(win)
            if _fb.get("ok"):
                _fb["why"] = ("UIA 枚举超过 %.0f 秒还没返回（该窗口的 UIA provider 卡住，常见于 WinUI/UWP/异形控件），"
                              "已退回 Win32 子窗列表：只有类名/标题/矩形，没有控件语义" % (max(6.0, _budget_ms / 1000.0 + 6.0)))
            mark("元素树", bool(_fb.get("ok")), src="win32", suspect=True)
            return (0 if _fb.get("ok") else 2), json.dumps(_fb, ensure_ascii=False)
        mark("元素树", _rc_el == 0, src="uia", suspect=True)
        return _rc_el, _b_el
    def _find_web_first(win):
        """默认 find 的判层（2026-11-28）：窗口进程是浏览器/Electron 才先走名字层。
        本地窗口仍先走模板——模板本来就是为它学的，快；网页壳（DSH/Edge/Electron）
        的 UIA 名字树是空的，模板也常跨窗口误配，先问 CDP 才是对的路。
        返回 (是否网页壳, 进程名或原因)。"""
        try:
            h = _hwnd_for_title(win)
            if not h:
                return False, "no_hwnd"
            import ctypes as _cf
            _uf = _cf.windll.user32
            _pid = _cf.wintypes.DWORD()
            _uf.GetWindowThreadProcessId(h, _cf.byref(_pid))
            _tmf = _target_mod()
            exe = (_tmf._proc_exe(int(_pid.value)) or "").lower()
            names = tuple(_tmf.BROWSER_EXES) + tuple(_tmf.ELECTRON_EXES)
            return (any(b in exe for b in names), exe or "unknown")
        except Exception as _e:
            return False, "err:%s" % str(_e)[:60]

    def _layer_of(d):
        """把 目标.py 回执的 source 归到层名，写进 find 回执的 layer 字段（2026-11-28 A3）。
        web→web；uia/text/win32→name；template→template；其余原样。"""
        s = str((d or {}).get("source") or "")
        return "name" if s in ("uia", "text", "win32") else (s or "none")

    if cmd == "act":
        # 2026-11-29（她问「脊髓能不能简便一些」）：一条命令 = 找 + 点（+ 验）。
        # 名字用 --name，窗口用 --window（可省，省了按前台窗口）。--dry 只看不点。
        _anm = arg("--name", sys.argv[2] if len(sys.argv) > 2 and not sys.argv[2].startswith("--") else "")
        _aw = str(arg("--window", "") or "").strip()
        if not _anm:
            return 2, json.dumps({"ok": False, "state": "refused", "reason": "bad_args",
                                  "why": "act 需要 --name（要点的东西叫什么）",
                                  "next": "spine act --name 新会话 --window 'DeepSeek Harness' --dry"},
                                 ensure_ascii=False)
        _aold = sys.argv[:]
        try:
            _fa = ["脊髓统.py", "find", "--name", _anm]
            # 2026-11-29（T5）：act 要自己解析这一步的回执取重心点，所以必须要全量——
            # 默认回执 >1500B 会折叠掉 center/rect，act 就会误报 no_point
            # （实测 DSH 的 CDP 回执 2.6KB → 一条命令点不动）。--full 只关折叠，不改语义。
            _fa.append("--full")
            if _aw:
                _fa += ["--window", _aw]
            if arg("--by"):
                _fa += ["--by", arg("--by")]
            if has("--dry"):
                _fa.append("--dry")
            sys.argv = _fa
            try:
                _arc, _ab = main()
            except SystemExit as _e:
                _arc, _ab = int(getattr(_e, "code", 1) or 1), ""
            finally:
                sys.argv = _aold
        except Exception as _e:
            return 1, json.dumps({"ok": False, "why": "act 找的那一步崩了：%s" % str(_e)[:200],
                                  "step": "find"}, ensure_ascii=False)
        _ad = _parse_json_blob(str(_ab or "")) or {}
        if not (isinstance(_ad, dict) and _ad.get("ok")):
            # 2026-11-29（她原话「不怕做错了」）：找不到唯一目标时试错——
            # 候选挨个点，界面真变了就停在哪一个。默认 3 个，--try N 调，--no-try 关。
            _cands = []
            for _c0 in (_ad.get("candidates") or []):
                if not isinstance(_c0, dict):
                    continue
                _p0 = _c0.get("at") or _c0.get("center")
                if isinstance(_p0, (list, tuple)) and len(_p0) >= 2:
                    _cands.append({"at": [int(_p0[0]), int(_p0[1])],
                                   "text": str(_c0.get("text") or _c0.get("name") or "")[:40],
                                   "src": "candidates"})
            for _it0 in ((_ad.get("scan") or {}).get("items") or []):
                if not isinstance(_it0, dict):
                    continue
                _p0 = _it0.get("at")
                if isinstance(_p0, (list, tuple)) and len(_p0) >= 2:
                    _cands.append({"at": [int(_p0[0]), int(_p0[1])],
                                   "text": str(_it0.get("text") or "")[:40],
                                   "src": "scan"})
            _seen0, _uniq = [], []
            for _c0 in _cands:
                if any(abs(_c0["at"][0] - _x0) <= 2 and abs(_c0["at"][1] - _y0) <= 2
                       for _x0, _y0 in _seen0):
                    continue
                _seen0.append((_c0["at"][0], _c0["at"][1]))
                _uniq.append(_c0)
            _cands = _uniq
            try:
                _try_n = max(1, min(5, int(str(arg("--try", "3") or "3"))))
            except Exception:
                _try_n = 3
            _tried = []
            if _cands and not has("--dry") and not has("--no-try"):
                for _c0 in _cands[:_try_n]:
                    _rc6, _b6 = 1, ""
                    _aold2 = sys.argv[:]
                    try:
                        _c6 = ["脊髓统.py", "click", "--x", str(_c0["at"][0]),
                               "--y", str(_c0["at"][1]), "--full"]
                        _t0 = str(_ad.get("window") or _aw or "").strip()
                        if _t0:
                            _c6 += ["--window", _t0]
                        sys.argv = _c6
                        try:
                            _rc6, _b6 = main()
                        except SystemExit as _e6:
                            _rc6 = int(getattr(_e6, "code", 1) or 1)
                    except Exception:
                        _rc6 = 1
                    finally:
                        sys.argv = _aold2
                    _d6b = _parse_json_blob(str(_b6 or "")) or {}
                    _hit = bool(_d6b.get("changed_any") or _d6b.get("window_changed")
                                or _d6b.get("effect") in ("screen", "screen_elsewhere", "state"))
                    _tried.append({"at": _c0["at"], "text": _c0["text"],
                                   "src": _c0["src"], "changed": _hit,
                                   "effect": _d6b.get("effect")})
                    if _hit:
                        _d6b["ok"] = True
                        _d6b["state"] = "ok"
                        _d6b["tried"] = _tried
                        _d6b["why"] = ("按名字没找到唯一目标；试错点到第 %d 个候选「%s」时界面变了。%s"
                                       % (len(_tried), _c0["text"],
                                          str(_d6b.get("why") or "")))[:300]
                        _d6b["find_first"] = {"want": _anm, "why": str(_ad.get("why") or "")[:150],
                                              "cands": len(_cands)}
                        return 0, json.dumps(_d6b, ensure_ascii=False)
            _ao = {"ok": False, "state": "refused", "reason": "target_missing",
                   "layer": "act", "want": _anm, "window": _aw, "step": "find",
                   "why": str(_ad.get("why") or "按名字没找到")[:300],
                   "next": "加 --by auto / --fuzzy 再试，或从 also_try 里挑一个"}
            if _tried:
                _ao["tried"] = _tried
                _ao["why"] = ("按名字没找到唯一目标；试错点了 %d 个候选，界面都没变化" % len(_tried))[:300]
                _ao["next"] = "换更准确的名字（从 scan.items 里挑一个），或用 --by ocr 扫一遍看候选"
            # 别把查询词自己当「相近名字」推荐出去：维修师实测 act 找不到「输入框提示」，
            # also_try 里又给了同一个「输入框提示」，回执自相矛盾。
            _ac = [n for n in _near_names(_anm) if str(n).strip() != str(_anm).strip()]
            if _ac:
                _ao["also_try"] = _ac
            if _cands:
                _ao["candidates_available"] = len(_cands)
            return 2, json.dumps(_ao, ensure_ascii=False)
        # 找着了：取中心点
        _at = _ad.get("at") or _ad.get("center")
        if not _at:
            _tg = _ad.get("target") or {}
            _at = _tg.get("center") or _tg.get("at")
        if not _at:
            _bx = _ad.get("box")
            if isinstance(_bx, (list, tuple)) and len(_bx) == 4:
                _at = [int(_bx[0] + _bx[2] / 2), int(_bx[1] + _bx[3] / 2)]
        if not _at:
            return 2, json.dumps({"ok": False, "state": "refused", "reason": "no_point",
                                  "why": "找到了但没给出坐标（回执里没有 at/box）",
                                  "found": {k: _ad.get(k) for k in ("source", "tier", "text")},
                                  "next": "改用 spine find 看候选框，再 click --rel"}, ensure_ascii=False)
        _ax, _ay = int(_at[0]), int(_at[1])
        _ca = ["脊髓统.py", "click", "--x", str(_ax), "--y", str(_ay)]
        _atitle = str(_ad.get("window") or _aw or "").strip()
        if _atitle:
            _ca += ["--window", _atitle]
        if has("--dry"):
            _ca.append("--dry")
        if arg("--expect"):
            _ca += ["--expect", arg("--expect")]
        if has("--force"):
            _ca.append("--force")
        try:
            sys.argv = _ca
            try:
                _crc, _cb = main()
            except SystemExit as _e:
                _crc, _cb = int(getattr(_e, "code", 1) or 1), ""
            finally:
                sys.argv = _aold
        except Exception as _e:
            return 1, json.dumps({"ok": False, "why": "act 点的那一步崩了：%s" % str(_e)[:200],
                                  "step": "click", "at": [_ax, _ay]}, ensure_ascii=False)
        _cd = _parse_json_blob(str(_cb or "")) or {}
        if isinstance(_cd, dict):
            _cd["verb"] = "act"
            _cd["name"] = _anm
            _cd["found"] = {"source": _ad.get("source"), "tier": _ad.get("tier"),
                            "box": _ad.get("box"), "ms": _ad.get("ms")}
            # 2026-11-29（T5）：一条命令要能看出走了哪条路——把找那一步的判层信息抬到顶层，
            # 否则顶层的 layer 只会是 "verb"（verb 收口处补的），看不出是 CDP 还是视觉还是 OCR。
            # 只加字段，ok/at/found/ms 一个都不动。
            _cd["layer"] = _ad.get("layer") or _ad.get("tier") or _cd.get("layer")
            _cd["source"] = _ad.get("source")
            _cd["find_ms"] = _ad.get("ms")
            _cd["route"] = _ad.get("route")
            _cd["tiers"] = _ad.get("tiers")
            _cd["degraded"] = _ad.get("degraded") or []
            _cd["degrade_why"] = _ad.get("degrade_why")
            _cd["find_why"] = str(_ad.get("why") or "")[:400] or None
        return _crc, json.dumps(_cd, ensure_ascii=False)

    if cmd == "find":
        # 2026-11-25：统一目标解析器入口（目标.py）。
        # 不带 --by 时与以前完全一样（仍走 手眼.py 模板）；--by auto|uia 才走三级链。
        # 以前 arg() 不校验多余参数，--by auto 会被静默吞掉（Lead 2026-11-25 指出的坑），
        # 所以这里先做白名单：认不出的 --xxx 直接 rc=2，不静默继续。
        _FIND_FLAGS = {"--name", "--window", "--by", "--type", "--cls", "--nth", "--dry",
                       "--no-write", "--fuzzy", "--uia-timeout", "--text-timeout", "--careful", "--fast", "--tpl", "--min-score",
                       "--no-snap", "--full", "--pick", "--deadline-ms", "--timeout-find",
                       # 2026-11-29（T5）：回执折叠时会提示「全量加 --full」，但 find 过去不认它
                       # → 提示指了条死路。补进白名单（只影响是否折叠，不改语义）。
                       }
        _unknown = [t for t in sys.argv[2:] if t.startswith("--") and t not in _FIND_FLAGS]
        if _unknown:
            return 2, json.dumps({"ok": False, "why": "find 不认识的参数：%s" % " ".join(_unknown),
                                  "next": "可用 --name --window --by auto|uia|web|vision|tpl|text --type --cls --nth --fuzzy --uia-timeout --text-timeout --tpl --min-score --dry --no-write"},
                                 ensure_ascii=False)
        nm = arg("--name", sys.argv[2] if len(sys.argv) > 2 and not sys.argv[2].startswith("--") else "")
        _w = arg("--window", "")
        _by = (arg("--by", "") or "").lower()
        if _by:
            if _by not in ("auto", "uia", "web", "vision", "template", "tpl", "text", "ocr"):
                return 2, json.dumps({"ok": False, "why": "不认识的 --by=%s" % _by,
                                      "next": "auto|uia|web|vision|tpl|template|text|ocr"}, ensure_ascii=False)
            if _by == "text" and not nm:
                return 2, json.dumps({"ok": False, "why": "--by text 需要 --name（要查的文本片段）",
                                      "next": "--by text --name 插件 --window 维修师"}, ensure_ascii=False)
            if not nm and not arg("--cls") and not arg("--tpl"):
                return 2, json.dumps({"ok": False, "why": "find 需要 --name、--cls 或 --tpl 之一",
                                      "next": "元素库 201/204 条记录没有名字，只给 --tpl <图片路径> 也能找"}, ensure_ascii=False)
            if _by == "ocr":
                _d_o, _oe = _ocr_resolve(nm, _w)
                if _d_o:
                    mark("查找", True, target=nm, src="ocr")
                    return 0, json.dumps(_d_o, ensure_ascii=False)
                mark("查找", False, target=nm, src="ocr")
                return 2, json.dumps({"ok": False, "reason": "ocr_miss", "why": _oe,
                                      "layer": "ocr", "window": _w, "want": nm},
                                     ensure_ascii=False)
            _args = ["resolve", "--by", _by]
            if nm: _args += ["--name", nm]
            if _w: _args += ["--window", _w]
            for _k in ("--type", "--cls", "--nth", "--uia-timeout", "--text-timeout", "--tpl"):
                _v = arg(_k)
                if _v is not None: _args += [_k, _v]
            for _f in ("--dry", "--no-write", "--fuzzy"):
                if has(_f): _args.append(_f)
            _rc_f, _b_f = None, ""
            # 热路径：进程内直接调 目标.py 的 main()，不再套一层 python（省 ~200ms）。
            # 出错才回退子进程，保证「慢/崩都不影响主链路」。
            try:
                import contextlib as _cl, io as _io
                _tm = _target_mod()
                _buf, _ebuf = _io.StringIO(), _io.StringIO()
                with _cl.redirect_stdout(_buf), _cl.redirect_stderr(_ebuf):
                    _rc_f = _tm.main(["目标.py"] + _args)
                _b_f = (_buf.getvalue() + _ebuf.getvalue()).strip()
            except Exception as _e:
                _rc_f, _b_f = run_py("目标.py", *_args)
            _d_f = _parse_json_blob(_b_f) or {}
            mark("查找", _rc_f == 0, target=nm or arg("--cls"), src=_d_f.get("source"),
                 tier=_d_f.get("tier"))
            return _rc_f, _b_f
        # 2026-11-28（A3 core）：默认判层。网页壳先问名字层（CDP），本地窗口默认也先走名字层
        # （resolve --by auto：UIA/文本 → Win32 → L3 模板兜底），模板只在名字层无果时兜底，
        # 修复「79 条失效坐标」被模板 top-1 误用的根因。回退：设 SPINE_FIND_TEMPLATE_FIRST=1
        # 恢复旧的「本地先模板」行为。
        _template_first = os.environ.get("SPINE_FIND_TEMPLATE_FIRST", "0").strip().lower() in ("1", "on", "true", "yes")
        # 2026-11-30：find 总预算。实测同一次查找里 resolve 被跑了 2–3 遍、模板/OCR/扫描各一段，
        # 未命中要 8–11 秒。这里按整条命令计时：超预算的后备手段直接跳过，回执写明跳了哪些，
        # 不让调用方在「没有同名元素」上等十几秒。默认 4 秒，SPINE_FIND_DEADLINE_S 可调。
        _t_find0 = time.perf_counter()
        try:
            _budget_ms = int(float(arg("--deadline-ms") or arg("--timeout-find")
                                  or os.environ.get("SPINE_FIND_DEADLINE_S", "4") or 4) * 1000)
        except Exception:
            _budget_ms = 4000
        _skipped = []
        _dn, _dw = {}, {}

        def _left_ms():
            return _budget_ms - int((time.perf_counter() - _t_find0) * 1000)

        _resolve_cache = {}

        def _resolve(args_list):
            """同一组 resolve 参数只跑一次（find 里名字层会被问两三遍，重复跑白花 2.4s）。

            缓存键不算 --deadline-ms：两次调用的预算值不同，但查询本身一样；
            按值算会让「web-first 失败后再问一遍名字层」实打实再跑一次 4s。
            """
            _norm, _skip_next = [], False
            for _a in args_list:
                if _skip_next:
                    _skip_next = False
                    continue
                if _a == "--deadline-ms":
                    _skip_next = True
                    continue
                _norm.append(_a)
            _key = tuple(_norm)
            if _key in _resolve_cache:
                return _resolve_cache[_key]
            try:
                import contextlib as _clr, io as _ior
                _tmr = _target_mod()
                _br, _er = _ior.StringIO(), _ior.StringIO()
                with _clr.redirect_stdout(_br), _clr.redirect_stderr(_er):
                    _rcr = _tmr.main(["目标.py"] + args_list)
                _brs = (_br.getvalue() + _er.getvalue()).strip()
            except Exception:
                _rcr, _brs = run_py("目标.py", *args_list)
            _resolve_cache[_key] = (_rcr, _brs)
            return _rcr, _brs

        if _w:
            _wf, _wexe = _find_web_first(_w)
            if _wf:
                _args_w = ["resolve", "--by", "auto", "--name", nm, "--window", _w]
                if arg("--type"): _args_w += ["--type", arg("--type")]
                if arg("--cls"): _args_w += ["--cls", arg("--cls")]
                if arg("--nth"): _args_w += ["--nth", arg("--nth")]
                if has("--dry"): _args_w.append("--dry")
                if arg("--pick"): _args_w += ["--pick", arg("--pick")]
                _args_w += ["--deadline-ms", str(max(400, _left_ms()))]
                _rc_w, _b_w = _resolve(_args_w)
                _dw = _parse_json_blob(_b_w) or {}
                if _rc_w == 0 and _dw.get("ok"):
                    _dw["by_auto"] = "web-first"
                    _dw["layer"] = _layer_of(_dw)
                    _dw["window_exe"] = _wexe
                    _dw.setdefault("state", "ok")
                    mark("查找", True, target=nm, src=_dw.get("source"), tier=_dw.get("tier"))
                    return 0, json.dumps(_dw, ensure_ascii=False)
                # 名字层没拿到唯一目标：继续走模板，回执里会带 by_auto_miss
            # A3 core：本地窗口默认名字层优先，模板只在名字层无果时兜底。
            # 2026-11-28.22：模板命中分数下限（任何来源的模板结果都过这道闸）
        def _score_gate(_d):
            try:
                _lo = float(arg("--min-score") or 0) or None
            except Exception:
                _lo = None
            if _lo and isinstance(_d, dict) and _d.get("layer") == "template":
                _sc = _d.get("score")
                if _sc is not None and float(_sc) < _lo:
                    _d["ok"] = False; _d["state"] = "refused"
                    _d["reason"] = "template_low_score"
                    _d["min_score"] = _lo
                    _d["why"] = ("模板匹配分数 %.3f 低于下限 %.3f：不返回这个坐标" % (float(_sc), _lo))
            return _d
        if not _template_first:
                _args_n = ["resolve", "--by", "auto", "--name", nm, "--window", _w]
                if arg("--type"): _args_n += ["--type", arg("--type")]
                if arg("--cls"): _args_n += ["--cls", arg("--cls")]
                if arg("--nth"): _args_n += ["--nth", arg("--nth")]
                if has("--dry"): _args_n.append("--dry")
                if arg("--pick"): _args_n += ["--pick", arg("--pick")]
                _args_n += ["--deadline-ms", str(max(400, _left_ms()))]
                _rc_n, _b_n = _resolve(_args_n)
                _dn = _parse_json_blob(_b_n) or {}
                if _rc_n == 0 and _dn.get("ok"):
                    _dn["by_auto"] = "name-first"
                    _dn["layer"] = _layer_of(_dn)
                    _dn.setdefault("state", "ok")
                    mark("查找", True, target=nm, src=_dn.get("source"), tier=_dn.get("tier"))
                    return 0, json.dumps(_dn, ensure_ascii=False)
                # 名字层没拿到唯一目标：退回模板（旧路径），回执会在模板段带 layer=template
        # 预算守卫：模板这一趟要跑子进程+模板库比对，预算不够就不跑了，直接进后面更快的层
        #（OCR / 名字层复用），并在回执写 skipped，别让调用方以为「所有层都试过了」。
        if _left_ms() < 2500 and not arg("--tpl"):
            _skipped.append("template")
            _rc_f, _b_f = 2, json.dumps({"ok": False, "layer": "template",
                                         "why": "预算用完（剩 %dms），跳过模板层" % _left_ms()},
                                        ensure_ascii=False)
        else:
            _rc_f, _b_f = run_py("手眼.py", "find", nm, *(["--window", _w] if _w else []))
        # 2026-11-28（Lead 实测抓到）：模板库会把「在 A 窗口学的图」套到 B 窗口上，
        # 且 score 可以高到 0.99——例如 DSH 主窗查「对话」返回桌宠窗口学来的模板坐标，
        # 偏了 500+px 却是 ok:true。高置信度错答案比报错更危险，所以这里加一道归属校验：
        # 模板记录的 learned_from 与目标窗口标题对不上时，先问名字层；名字层也拿不到唯一目标就拒绝返回坐标。
        _d_t = _parse_json_blob(_b_f) or {}
        # 2026-11-28.22：模板命中也要有分数下限。默认不设（行为不变），调用方嫌不可靠可传 --min-score。
        _ms_arg = arg("--min-score")
        if _ms_arg and _rc_f == 0 and _d_t.get("ok"):
            try:
                _msf = float(_ms_arg)
            except Exception:
                _msf = None
            _sc_t = _d_t.get("score")
            if _msf is not None and _sc_t is not None and float(_sc_t) < _msf:
                _d_t["ok"] = False
                _d_t["state"] = "refused"
                _d_t["reason"] = "template_low_score"
                _d_t["why"] = ("模板匹配分数 %.3f 低于下限 %.3f：不返回这个坐标" % (float(_sc_t), _msf))
                _d_t["min_score"] = _msf
                _rc_f = 2
        _lf_t = str(_d_t.get("learned_from") or "")
        if _rc_f == 0 and _lf_t and _w:
            _nrm = lambda s: re.sub(r"\s+", "", str(s or "")).lower()
            if _nrm(_lf_t) not in _nrm(_w) and _nrm(_w) not in _nrm(_lf_t):
                _rc_g, _b_g = run_py("目标.py", "resolve", "--by", "auto", "--name", nm, "--window", _w)
                _d_g = _parse_json_blob(_b_g) or {}
                if _rc_g == 0 and _d_g.get("ok"):
                    _d_g["template_rejected"] = {"learned_from": _lf_t,
                                                 "box": _d_t.get("box"), "score": _d_t.get("score")}
                    _d_g["note"] = "模板命中的图是在「%s」学的，跨窗口不可信；已改用名字层结果" % _lf_t
                    _d_g.setdefault("state", "ok")
                    mark("查找", True, target=nm, src=_d_g.get("source"))
                    return 0, json.dumps(_d_g, ensure_ascii=False)
                _d_t["ok"] = False
                _d_t["state"] = "refused"
                _d_t["why"] = ("模板命中的图是在「%s」窗口学的（跨窗口），名字层也没找到唯一目标："
                               "拒绝返回这个坐标，避免点到错误位置" % _lf_t)
                _d_t["template_rejected"] = {"learned_from": _lf_t, "box": _d_t.get("box"),
                                             "score": _d_t.get("score")}
                mark("查找", False, target=nm, src="tpl-crosswindow")
                return 2, json.dumps(_d_t, ensure_ascii=False)
        # 2026-11-27（同花顺行情实测）：手眼只走模板，模板库里没有的窗口一律回「没有同名元素」，
        # 可 UIA 名字树里明明有（语义.py find 能拿到）。默认路径在模板失败后补一次 UIA 名字兜底：
        # 唯一命中就返回，多个同名照旧不猜、把候选交回去——让「看得见的名字」在统一入口也查得到。
        if _rc_f != 0 and nm and _w:
            # 2026-11-28：兜底从 --by uia 改成 --by auto。起因：DSH 主窗查「对话」时模板被
            # 手眼「跨界面模板不比」拒掉，而 Chromium 的 UIA 名字树是空的（AX 不自开），
            # 于是 find 明明有 CDP 名字层却回 refused。auto 会按进程先试网页层再退本地，
            # 覆盖 DSH/Edge 这类窗口；记事本/桌面这类非网页壳零探测，行为不变。
            # 2026-11-30：不再重跑一次 resolve——上面的 `_dn/_dw` 就是同一组参数的结果，
            # 直接复用；只有两个都没跑过（模板优先的老路径）才真去问一遍。
            _d2 = _dn if _dn else (_dw if _dw else {})
            _rc2 = 0 if (_d2.get("ok") or _d2.get("candidates")) else 2
            if not _d2 and _left_ms() > 500:
                _rc2, _b2 = _resolve(["resolve", "--by", "auto", "--name", nm, "--window", _w,
                                      "--deadline-ms", str(max(400, _left_ms()))])
                _d2 = _parse_json_blob(_b2) or {}
            if _d2.get("ok"):
                _d2["fallback"] = "name-layer"
                _d2["layer"] = _layer_of(_d2)
                _d2["note"] = "模板库没有/不适用这个窗口；按名字层（auto 判层）唯一命中"
                mark("查找", True, target=nm, src="uia-name")
                return 0, json.dumps(_d2, ensure_ascii=False)
            if _d2.get("candidates"):
                _d2["fallback"] = "uia-name"
                _d2["layer"] = _layer_of(_d2)
                _d2["note"] = "模板库没有；UIA 名字有多个同名，不猜，候选交回"
                mark("查找", False, target=nm, src="uia-name")
                return _rc2, json.dumps(_d2, ensure_ascii=False)
        # 2026-11-28：名字层和模板都没拿到，最后看屏幕（OCR）。
        # 默认开；OCR 一次 2-4 秒，嫌慢就设 SPINE_OCR_FALLBACK=0（--by ocr 仍可显式用）。
        _ocr_fb = os.environ.get("SPINE_OCR_FALLBACK", "1").strip().lower() not in ("0", "off", "false", "no")
        if _ocr_fb and _rc_f != 0 and nm and _w:
            if _left_ms() > 1500:
                _rc_o, _b_o = _resolve(["resolve", "--by", "ocr", "--name", nm, "--window", _w,
                                        "--deadline-ms", str(max(800, _left_ms()))])
                _d_o = _parse_json_blob(_b_o) or {}
                if _d_o.get("ok"):
                    _d_o["fallback"] = "ocr"
                    mark("查找", True, target=nm, src="ocr")
                    return 0, json.dumps(_d_o, ensure_ascii=False)
            else:
                _skipped.append("ocr")
        _d_last = _parse_json_blob(_b_f) or {}
        _d_last = _score_gate(_d_last)
        _rc_last = 0 if (_d_last.get("ok") and _rc_f == 0) else (_rc_f or 2)
        # 2026-11-28.58：find 失败也要给下一步。之前这里只回 reason:"failed"，
        # 干净会话拿到「没有同名元素」就只能自己乱试——跟 click/key 的拒绝保持一致。
        if _rc_last != 0:
            if not _d_last.get("next"):
                _d_last.setdefault("reason", "target_missing")
                _d_last["next"] = ("名字换成界面里真实的字（含标点/空格都可能不同）；"
                                   "网页用 --by web --selector，自绘区用 --by ocr，控件树用 --by uia 或 elements 看候选")
                _d_last["next_cmd"] = "python 脊髓统.py find --window <窗口标题片段> --name <更精确的名字> --by auto"
            # 2026-11-29：失败时顺手扫一眼——把窗口里认得出的字递回去，比让人对着
            # 「没有同名元素」自己编名字强。她原话：「找不到可以先看或者扫描」。
            if _w and _left_ms() > 2500:
                try:
                    _sc_items, _sc_meta = _scan_window_text(_w, want=nm)
                    if _sc_items:
                        _d_last["scan"] = {
                            "n": (_sc_meta or {}).get("n"),
                            "ms": (_sc_meta or {}).get("ms"),
                            "via": (_sc_meta or {}).get("via"),
                            "items": [{"text": x["text"], "at": x["center"]} for x in _sc_items],
                        }
                        _d_last["scan_note"] = ("视觉扫描（不是控件树）：这些是窗口里认得出的字，"
                                                "挑一个准确的再 find；扫一次约 2-4 秒")
                    elif _sc_meta and _sc_meta.get("err"):
                        # 扫不出来也得说清为什么（找不到窗口/OCR 失败），不能静默——
                        # 静默失败等于扫了个寂寞，调用方还以为「窗口里就是没字」。
                        _d_last["scan_err"] = str(_sc_meta["err"])[:160]
                except Exception as _sc_e:
                    _d_last["scan_err"] = repr(_sc_e)[:160]
            else:
                _skipped.append("scan")
        _d_last["elapsed_ms"] = int((time.perf_counter() - _t_find0) * 1000)
        _d_last["deadline_ms"] = _budget_ms
        if _skipped:
            _d_last["skipped"] = _skipped
        mark("查找", _rc_last == 0, target=nm)
        return _rc_last, json.dumps(_d_last, ensure_ascii=False)
    if cmd == "see":
        _rc_s, _bs = see()
        if globals().get("_HANDLE"):
            try:
                _ds = _bs if isinstance(_bs, dict) else json.loads(_bs)
                if isinstance(_ds, dict):
                    _bs = json.dumps(_stamp_handle(_ds), ensure_ascii=False)
            except Exception:
                pass
        return _rc_s, _bs
    if cmd == "icons":
        _iw = arg("--window", "")
        _rc_i, _b_i = run_py("探针.py", "--tag", arg("--tag", "_icons"), "--want", arg("--want", "20"),
                             *(["--window", _iw] if _iw else []))
        mark("图标", _rc_i == 0, src="omni_icon")
        try:
            _d_i = json.loads(_b_i)
            _items = _d_i.get("items") or []
            _sorted = sorted(_items, key=lambda x: ((x.get("center_abs") or [0, 0])[1], (x.get("center_abs") or [0, 0])[0]))
            _rows = []
            for _it in _sorted:
                _cy = (_it.get("center_abs") or [0, 0])[1]
                if (not _rows) or abs(_cy - _rows[-1]["y"]) > 20:
                    _rows.append({"y": _cy, "items": []})
                _rows[-1]["items"].append(_it)
            for _ri, _r in enumerate(_rows, 1):
                for _it in _r["items"]:
                    _it["row"] = _ri
                    _it["row_y"] = _r["y"]
            _d_i["rows"] = [{"row": i, "y": r["y"], "count": len(r["items"]),
                             "files": [x.get("file") for x in r["items"]]} for i, r in enumerate(_rows, 1)]
            _d_i["rows_note"] = "同一行按 center_abs y 聚类（±20px）；row 从 1 开始，可按行挑候选"
            return _rc_i, json.dumps(_d_i, ensure_ascii=False)
        except Exception:
            return _rc_i, _b_i
    if cmd == "learn":
        return run_py("学习弧.py", "--tag", arg("--tag"), "--index", arg("--index"), "--name", arg("--name", ""),
                      *(["--dry"] if has("--dry") else []))
    if cmd == "focus":
        # 2026-11-28.45：把窗口带到前台，过让位闸（她在动键鼠就不抢）。
        # 加这个动词的原因：前台守卫拒绝时只说「没置前」，干净会话就去写 pwsh AppActivate 了。
        _fw = arg("--window", "") or arg("--name", "")
        if not _fw:
            return 2, json.dumps({"ok": False, "reason": "missing_window",
                                  "why": "focus 需要 --window 标题片段",
                                  "next": "先 spine(find) 或 spine(elements) 确认标题"}, ensure_ascii=False)
        _idle_f = _idle_sec()
        if _idle_f is not None and _idle_f < 4 and not _idle_is_mine(_idle_f):
            return 2, json.dumps({"ok": False, "reason": "idle_ge_4s",
                                  "why": "她正在用键鼠（空闲 %.1fs），不抢前台" % _idle_f,
                                  "next": "等 5 秒再跑同一条"}, ensure_ascii=False)
        _ok_f, _msg_f = focus_window(_fw)
        time.sleep(0.35)
        _fg_f = fg_title() or ""
        _hit = _fw.lower() in _fg_f.lower()
        mark("置前", bool(_ok_f and _hit), target=_fw)
        return (0 if (_ok_f and _hit) else 2), json.dumps({
            "ok": bool(_ok_f and _hit), "want": _fw, "fg": _fg_f, "msg": _msg_f,
            "hint": "置前后再跑原来那条 click/type/key（带同一个 --window）",
            "next": None if _hit else "窗口没置前：确认标题片段唯一，或手动点一下它",
        }, ensure_ascii=False)
    if cmd == "record":
        _act = arg("--action", "status") or "status"
        if _act == "start":
            os.makedirs(_REC_DIR, exist_ok=True)
            open(_REC_FILE, "w", encoding="utf-8").close()
            return 0, json.dumps({"ok": True, "record": "start", "file": _REC_FILE,
                                  "hint": "现在开始操作（脊髓执行的 click/type/key/scroll 都会被记）；结束用 spine record --action stop"},
                                 ensure_ascii=False)
        _rows = _rec_load(arg("--from", None))
        if _act in ("stop", "status"):
            _verbs = {}
            for _r in _rows:
                _verbs[_r.get("verb")] = _verbs.get(_r.get("verb"), 0) + 1
            return 0, json.dumps({"ok": True, "record": _act, "n": len(_rows), "verbs": _verbs,
                                  "file": arg("--from", None) or _REC_FILE,
                                  "next": ("spine macro learn --name <宏名>" if _act == "stop" and _rows else
                                           ("先 record start" if _act == "status" and not _rows else None))},
                                 ensure_ascii=False)
        if _act == "clear":
            try:
                os.remove(_REC_FILE)
            except Exception:
                pass
            return 0, json.dumps({"ok": True, "record": "clear"}, ensure_ascii=False)
        return 2, json.dumps({"ok": False, "why": "record 的 --action 只认 start/stop/status/clear",
                              "got": _act}, ensure_ascii=False)
    if cmd == "macro":
        if len(sys.argv) > 2 and sys.argv[2] == "learn":
            # 演示一次→生成宏：把刚才 record 到的动作序列编成 宏/<名字>.chain.json
            return macro_learn(arg("--name", "") or "演示宏", arg("--from", None), arg("--title", None))
        # 2026-11-28：宏库（宏\*.chain.json）以前没有统一入口——只能人进 宏.py 敲。
        # 现在任何会话一句话：spine(macro, name=模板id/标题片段, dry=true)。
        nm = arg("--name", "") or arg("--id", "")
        if not nm:
            return 2, json.dumps({"ok": False, "reason": "missing_name",
                                  "why": "macro 需要 --name 模板 id 或标题片段",
                                  "hint": "先 spine(list) 看宏库，或 宏.py library list"}, ensure_ascii=False)
        _ma = ["library", "run", nm]
        if has("--dry"): _ma.append("--dry")
        if has("--allow-write"): _ma.append("--allow-write")
        _prev_inproc = ENV.get("SPINE_OPS_INPROC")
        ENV["SPINE_OPS_INPROC"] = "1"
        try:
            _rc_m, _b_m = run_py("宏.py", *_ma, timeout=300)
        finally:
            if _prev_inproc is None:
                ENV.pop("SPINE_OPS_INPROC", None)
            else:
                ENV["SPINE_OPS_INPROC"] = _prev_inproc
        mark("宏", _rc_m == 0, target=nm)
        return _rc_m, _b_m
    if cmd == "arc":
        # 一次调用干完整件事：把已固化的弧按名字跑掉
        nm = arg("--name", "")
        if not nm: return 2, "arc 需要 --name 弧名（先 弧.py --list 看）"
        _rc_a, _b_a = run_py("弧.py", nm)
        mark("固化弧", _rc_a == 0, target=nm)
        return _rc_a, _b_a
    if cmd == "go":
        # 网页按名字去（导航.py；没记录的用 --learn 学）
        pg = arg("--page", "")
        if not pg: return 2, "go 需要 --page 页面名"
        extra = ["--learn"] if has("--learn") else []
        return run_py("导航.py", pg, *extra)
    if cmd == "observe":
        _rc_o, _b_o = run_py("手眼.py", "watch-events", arg("--seconds", "5"))
        mark("观察", _rc_o == 0)
        return _rc_o, _b_o
    if cmd == "wait":
        if has("--stable"):
            # 2026-11-21（剪辑线指出）：原来直接把 手眼.py 的判定吐出来，只有 {"stable": false}，
            # 不说等了几秒、差多少——DSH 这类一直有动画的界面永远不稳定，等于没给信息。
            _tw0 = time.time()
            _rc_w, _b_w = run_py("手眼.py", "stable", timeout=120)
            _d_w = _last_json(_b_w) if _b_w else {}
            if not isinstance(_d_w, dict):
                _d_w = {"raw": str(_b_w)[:200]}
            _d_w["waited_ms"] = int((time.time() - _tw0) * 1000)
            _d_w.setdefault("hint", "stable=false 只说明这段时间画面一直在变（动画界面常态），不等于等待失败；看 waited_ms 与实际差值")
            mark("等待", bool(_d_w.get("stable")), waited_ms=_d_w["waited_ms"])
            return _rc_w, json.dumps(_d_w, ensure_ascii=False)
        time.sleep(float(arg("--seconds", "1"))); return 0, "waited"
    # 2026-11-20 独立验收 F4：不传坐标时 PowerShell 把空串当 0，会真的点屏幕原点 (0,0)。
    # 缺参数或坐标非法 → 直接拒绝，不许下发。
    # 2026-11-25（文本层落地）：click 支持「按名字点」——只给 --name 不给坐标时，
    # 先用 目标.py resolve 解析（默认 --by auto：文本层 → UIA → 视觉），再取控件中心当坐标。
    # 省掉调用方「先 find、再抄 center、再 click」两步；给了坐标时代码路径完全不变。
    if cmd == "click":
        _nm_c = str(arg("--name", "") or "").strip()
        _sel_c = str(arg("--selector", "") or "").strip()
        _xy_ok = (str(arg("--x", "") or "").strip().lstrip("-").isdigit()
                  and str(arg("--y", "") or "").strip().lstrip("-").isdigit())
        if (_nm_c or _sel_c) and not _xy_ok:
            _by_c = str(arg("--by", "") or "auto").lower()
            _rargs = ["resolve", "--window", str(arg("--window", "") or ""),
                      "--name", _nm_c, "--by", _by_c]
            if _sel_c:
                _rargs += ["--selector", _sel_c]
            # --nth/--fuzzy 以前没往 resolve 转发：按名字点网页时「名字是页面里一段文字」的场景必然要模糊，
            # 不转发就会 0 命中（2026-11-25 实测 click --name "ps out of bounds" 失败即此）。
            if arg("--nth") is not None:
                _rargs += ["--nth", arg("--nth")]
            if has("--fuzzy"):
                _rargs.append("--fuzzy")
            _b_r = ""
            # 与 find 同一条热路径：进程内调 目标.py（L0 命中时整条按名字点 <50ms）。
            try:
                import contextlib as _cl2, io as _io2
                _tm2 = _target_mod()
                _buf2, _ebuf2 = _io2.StringIO(), _io2.StringIO()
                with _cl2.redirect_stdout(_buf2), _cl2.redirect_stderr(_ebuf2):
                    _rc2 = _tm2.main(["目标.py"] + _rargs)
                _b_r = (_buf2.getvalue() + _ebuf2.getvalue()).strip()
            except Exception as _e2:
                _rc2, _b_r = run_py("目标.py", *_rargs)
            _d_r = _last_json(_b_r) or {}
            if not _d_r.get("ok"):
                return 2, json.dumps({"ok": False,
                                      "why": "按名字解析失败：%s" % (_d_r.get("why") or str(_b_r)[:200]),
                                      "source": _d_r.get("source"), "tier": _d_r.get("tier"),
                                      "degraded": _d_r.get("degraded")}, ensure_ascii=False)
            # 2026-11-28.16（不会的不硬闯）：OCR 认字本身有分数，低于 0.90 就当「没把握」，
            # 不点、交人。OCR 一次 2-4 秒，点错一次可能要她收拾半天，这笔账不划算。
            # --force 可以强行点（调试/已知就那一个字）。
            if _low_conf(_d_r) and not has("--force"):
                try:
                    _nh = int(_d_r.get("n_hits") or 0)
                except Exception:
                    _nh = 0
                return 2, json.dumps({"ok": False,
                                      "reason": "low_confidence",
                                      "what": ("同一个名字认到 %d 处，不知道点哪个" % _nh) if _nh > 1
                                              else "OCR 认到的文字分数不够，没点",
                                      "score": _d_r.get("score"),
                                      "n_hits": _nh,
                                      "min_score": _LOW_CONF_SCORE,
                                      "at": _d_r.get("at"),
                                      "text": _d_r.get("text"),
                                      "candidates": _d_r.get("candidates"),
                                      "human_required": True,
                                      "next": "先 find --by ocr 看一眼原图/坐标，确认后再点；已知就是它可加 --force",
                                      "source": "ocr"}, ensure_ascii=False)
            # 2026-11-28.20（不会的不硬闯·元素身份）：同一个名字，位置比例变了就说明不是上次那个控件——
            # 长链跑到一半最容易在这里点错（同名元素被重建/换位置）。按窗口比例比，挪窗口不算变。
            if has("--guard-same") and str(_d_r.get("source") or "") != "web":
                _bxg = _d_r.get("box") or _d_r.get("rect") or []
                _wg = str(arg("--window", "") or "").strip() or str(_d_r.get("window") or "")
                _hxg = _hwnd_for_title(_wg) if _wg else 0
                _rg = _win_rect(_hxg) if _hxg else None
                _eg = {"ok": False, "why": "没有窗口矩形/元素框，没法比"}
                if len(_bxg) >= 4 and _rg:
                    _wwg = max(1, _rg[2] - _rg[0])
                    _hhg = max(1, _rg[3] - _rg[1])
                    _relg = [(_bxg[0] - _rg[0]) / float(_wwg), (_bxg[1] - _rg[1]) / float(_hhg),
                             _bxg[2] / float(_wwg), _bxg[3] / float(_hhg)]
                    try:
                        import 轨迹 as _TRg
                        _eg = _TRg.elem_note(_wg, _nm_c, _relg)
                    except Exception as _egx:
                        _eg = {"ok": False, "why": "元素指纹不可用：%s" % _egx}
                globals()["_RES_SAME"] = _eg
                if _eg.get("same") is False and not has("--force"):
                    return 2, json.dumps({"ok": False, "reason": "element_moved",
                                          "what": "这个名字上次在 %.3f,%.3f 附近，这次在 %.3f,%.3f——像换了控件"
                                                  % (_eg["before"][0], _eg["before"][1], _eg["after"][0], _eg["after"][1]),
                                          "before": _eg.get("before"), "after": _eg.get("after"),
                                          "delta": _eg.get("delta"), "tol": _eg.get("tol"),
                                          "window": _wg, "name": _nm_c,
                                          "human_required": True,
                                          "next": "先 find 看一眼：是新界面就 --force 过这次，是点错窗口就换 --window",
                                          "state": "refused"}, ensure_ascii=False)
            # 网页元素（source=web）：不要用系统鼠标点换算出来的屏幕坐标——CDP 的
            # Input.dispatchMouseEvent 直接按视口 CSS 坐标点，天然不受窗口边框/标题栏/DPI 影响。
            if str(_d_r.get("source") or "") == "web":
                _wargs = ["webclick", "--name", _nm_c]
                if _sel_c:
                    _wargs += ["--selector", _sel_c]
                if str(arg("--window", "") or "").strip():
                    _wargs += ["--window", str(arg("--window", "") or "").strip()]
                for _k in ("--nth",):
                    _v = arg(_k)
                    if _v is not None: _wargs += [_k, _v]
                for _f in ("--fuzzy", "--dry"):
                    if has(_f): _wargs.append(_f)
                # 点前先量一小块画面（CDP 点不动真实光标，只能用像素判断有没有效果）
                _ctr3 = _d_r.get("center") or []
                _bx3 = None
                if len(_ctr3) >= 2 and not has("--dry"):
                    _bx3 = (max(0, int(_ctr3[0]) - 80), max(0, int(_ctr3[1]) - 60),
                            int(_ctr3[0]) + 80, int(_ctr3[1]) + 60)
                _h30 = _hash_region(_bx3)[0] if _bx3 else None
                # 2026-11-28：CDP 点不动真实光标，静区（页面别处更新/标签标题变）像素看不出来。
                # 点前拍一帧状态快照，点后用「窗口整幅 + 前台/窗口数/标题」补证据。
                _wtx = str(arg("--window", "") or "").strip()
                _hwx = _hwnd_for_title(_wtx) if _wtx else 0
                _st0x = _snap_state(_hwx or _fg_hwnd())
                try:
                    import contextlib as _cl3, io as _io3
                    _tm3 = _target_mod()
                    _buf3, _ebuf3 = _io3.StringIO(), _io3.StringIO()
                    with _cl3.redirect_stdout(_buf3), _cl3.redirect_stderr(_ebuf3):
                        _rc3 = _tm3.main(["目标.py"] + _wargs)
                    _b3 = (_buf3.getvalue() + _ebuf3.getvalue()).strip()
                except Exception as _e3:
                    _rc3, _b3 = run_py("目标.py", *_wargs)
                _d3 = _last_json(_b3) or {}
                # 2026-11-27：回执带 channel，一眼看出走的是 CDP 还是 Win32 物理坐标
                if isinstance(_d3, dict):
                    _d3["channel"] = ("cdp" if _d3.get("click_via") == "cdp" else "win32")
                    # 2026-11-27（入口可见）：web 点击所用端口不在调试端口登记表里 → 只标注不拒点
                    _wp3 = _d3.get("web") or {}
                    if _wp3.get("port"):
                        try:
                            _reg3 = _target_mod().registered_ports()
                        except Exception:
                            _reg3 = {}
                        if str(_wp3["port"]) not in _reg3:
                            _d3["warning"] = "port_not_registered"
                mark("点击", _rc3 == 0, target=_nm_c, src="web", tier="L1w")
                if _h30:
                    time.sleep(0.25)
                    _h31 = _hash_region(_bx3)[0]
                    _d3["hash_before"], _d3["hash_after"] = _h30, _h31
                    _d3["effect"] = "screen" if (_h31 and _h30 != _h31) else "none"
                    _st1x = _snap_state(_hwx or _fg_hwnd())
                    _wdx = _img_diff(_st0x.get("win_px"), _st1x.get("win_px"))
                    _sfx = _state_diff(_st0x, _st1x)
                    _d3["window_changed"] = bool(_wdx.get("significant"))
                    _wbb3 = _wdx.get("bbox") or None
                    _wcen3 = _diff_center_screen(_wdx, _hwx or _st0x.get("fg"))
                    _d3["window_diff"] = {"ratio": _wdx.get("ratio"), "changed_px": _wdx.get("changed_px"),
                                          "bbox": _wbb3, "center": _wcen3}
                    _c3 = _d3.get("center") or [0, 0]
                    if _wcen3:
                        _d3["diff_center"] = _wcen3
                        _d3["diff_distance"] = int(((_wcen3[0] - _c3[0]) ** 2 + (_wcen3[1] - _c3[1]) ** 2) ** 0.5)
                        _d3["diff_far_from_target"] = bool(_d3["diff_distance"] > 250)
                    _d3["state_fields"] = _sfx
                    _d3["state_before"] = {"fg": _st0x.get("fg"), "wins": _st0x.get("wins"),
                                           "title": (_st0x.get("title") or "")[:40]}
                    _d3["state_after"] = {"fg": _st1x.get("fg"), "wins": _st1x.get("wins"),
                                          "title": (_st1x.get("title") or "")[:40]}
                    if _d3["effect"] == "none":
                        if _d3["window_changed"]:
                            _d3["effect"] = "screen_elsewhere"
                            _d3.pop("effect_hint", None)
                            if _d3.get("diff_far_from_target"):
                                _d3["effect_hint"] = ("页面变了，但变化中心在 %s，离落点 %spx："
                                                      "先怀疑坐标偏了或页面跳了") % (_d3.get("diff_center"),
                                                                                     _d3.get("diff_distance"))
                        elif _sfx:
                            _d3["effect"] = "state"
                            _d3["effect_hint"] = "页面状态变了（%s）：点到了，只是变化不在落点 160×120 里" % ",".join(_sfx)
                    if _d3["effect"] == "none":
                        _d3["effect_hint"] = ("按名字点（CDP）：前后画面、窗口整幅、状态都没变。可能①本来就处于"
                                              "这个状态，②目标不响应。浮层拦截会在 resolve 阶段先报 occluded。")
                globals()["_RES_CLICK"] = {"name": _nm_c, "by": "web", "source": "web", "tier": "L1w",
                                           "rect": _d3.get("rect"), "center": _d3.get("center"),
                                           "dry": _d3.get("dry"), "click_via": _d3.get("click_via"),
                                           "ms": _d3.get("ms")}
                return _rc3, json.dumps(_d3, ensure_ascii=False)
            _ctr_c = _d_r.get("center") or []
            if len(_ctr_c) < 2:
                return 2, json.dumps({"ok": False,
                                      "why": "解析命中但没返回 center：%s" % json.dumps(_d_r, ensure_ascii=False)[:300]},
                                     ensure_ascii=False)
            # 解析到的控件可能在屏幕外（资源管理器「详细信息窗格」这类折叠/超长窗常见）：
            # 直接报「元素在屏幕外」，比下面通用的坐标越界好排查。
            import ctypes as _ctc
            _SWc, _SHc = _ctc.windll.user32.GetSystemMetrics(0), _ctc.windll.user32.GetSystemMetrics(1)
            if not (0 <= int(_ctr_c[0]) < _SWc and 0 <= int(_ctr_c[1]) < _SHc):
                return 2, json.dumps({"ok": False,
                                      "why": "解析命中了，但控件中心在屏幕外（%d,%d 超出 %dx%d）——先把窗口最大化或滚动到可见再点"
                                             % (int(_ctr_c[0]), int(_ctr_c[1]), _SWc, _SHc),
                                      "source": _d_r.get("source"), "tier": _d_r.get("tier"),
                                      "rect": _d_r.get("rect"), "center": _ctr_c,
                                      "visible": _d_r.get("visible")}, ensure_ascii=False)
            sys.argv += ["--x", str(int(_ctr_c[0])), "--y", str(int(_ctr_c[1]))]
            globals()["_RES_CLICK"] = {"name": _nm_c, "by": _d_r.get("by") or _by_c,
                                       "source": _d_r.get("source"), "tier": _d_r.get("tier"),
                                       "rect": _d_r.get("rect"), "center": _ctr_c,
                                       "glyph_trusted": _d_r.get("glyph_trusted"),
                                       "ms": _d_r.get("ms")}
    # 2026-11-26（剪辑师报）：文档写「--rel 相对窗口」，他照字面写 `click --window X --rel 0.5 0.5`，
    # 实现里 --rel 只是个开关（坐标还得另给 --x/--y），报错却说「缺坐标 --x」，两处对不上。
    # 现在两种写法都收：① --x 180 --y 90 --rel（老写法，像素）② --rel 0.5 0.5（新写法，比例，0..1）。
    # 2026-11-27（keeper）：--handle 已上移到 main() 顶部由 _handle_apply() 统一处理（扩到全部动词 + --refind）。
    if cmd in ("hover", "rclick", "dbl", "click") and str(arg("--x", "")).strip() == "" and "--rel" in sys.argv:
        _rvi = sys.argv.index("--rel")
        _raw = []
        for _t in sys.argv[_rvi + 1:_rvi + 3]:
            try:
                _raw.append(float(_t))
            except Exception:
                break   # 后面不是数字（如 --dry）就停，不能把已经读到的数值也丢掉
        _rv = list(_raw)
        # 2026-11-27（剪辑师报：click --rel 0.5 报「坐标非法 --x=0.5」）：
        # 只给一个 0..1 的数时按「两轴同一个比例」处理——--rel 0.5 就是窗口客户区正中心；
        # 这样「写一个数」也符合直觉，不必猜它是 x 还是 y。两轴要不同比例仍写两个数。
        if len(_rv) == 1 and 0.0 <= _rv[0] <= 1.0:
            _rv = [_rv[0], _rv[0]]
        if len(_rv) == 2 and all(0.0 <= v <= 1.0 for v in _rv):
            _rwin = (arg("--window", "") or "").replace("(printwindow)", "").strip()
            _rhw = _hwnd_for_title(_rwin) if _rwin else None
            if not _rhw:
                return 2, json.dumps({
                    "ok": False, "reason": "rel_window_missing",
                    "why": "--rel 0.5 0.5 是「相对目标窗口客户区的比例」，必须同时给 --window（想对前台窗口就用 --window @fg）；"
                           "现在解不出窗口句柄，已拒绝、未移动鼠标",
                    "got": {"window": _rwin, "rel": _rv}}, ensure_ascii=False)
            import ctypes as _ctr
            from ctypes import wintypes as _wtr
            _ur = _ctr.windll.user32
            _wtr.RECT
            _rc = _wtr.RECT()
            if not _ur.GetClientRect(int(_rhw), _ctr.byref(_rc)):
                return 2, json.dumps({"ok": False, "reason": "rel_window_dead",
                                      "why": "--rel 换算失败：目标窗口 hwnd=%s 取不到客户区（可能已销毁）" % int(_rhw)},
                                     ensure_ascii=False)
            _cw, _ch = int(_rc.right - _rc.left), int(_rc.bottom - _rc.top)
            _pt = _wtr.POINT(int(_cw * _rv[0]), int(_ch * _rv[1]))
            _ur.ClientToScreen(int(_rhw), _ctr.byref(_pt))
            _absx, _absy = int(_pt.x), int(_pt.y)
            _news = []
            _skip = {_rvi} | {_rvi + 1 + _k for _k in range(len(_raw))}  # 只跳过真正读到的数字，别把 --dry 一起吞掉
            for _i, _t in enumerate(sys.argv):
                if _i in _skip or _t == "--rel":
                    continue
                _news.append(_t)
            sys.argv = _news
            sys.argv += ["--x", str(_absx), "--y", str(_absy)]
            globals()["_REL_FRAC"] = {"frac": _rv, "client": [_cw, _ch], "hwnd": int(_rhw),
                                      "abs": [_absx, _absy], "window": _rwin}
    if cmd in ("hover", "rclick", "dbl", "click"):
        for k in ("--x", "--y"):
            v = str(arg(k, "")).strip()
            if not v.lstrip("-").isdigit():
                return 2, json.dumps({"ok": False, "reason": "bad_point",
                                      "error": "缺坐标或坐标非法：" + k + "=" + repr(v),
                                      "hint": "给法：① --x 180 --y 90 [--rel]（像素） ② --rel 0.5 0.5（窗口客户区比例，0..1） ③ --rel 0.5（两轴同比例，0.5=中心）"},
                                     ensure_ascii=False)
        # 2026-11-21 修（D3 的 CLI 侧）：插件层拦了越界，但直接跑 CLI 时没拦——
        # SetCursorPos 会把 99999 夹到屏幕边，点在别处还报成功。这里先按屏幕尺寸拒掉。
        import ctypes as _ct
        _u2 = _ct.windll.user32
        _SW, _SH = _u2.GetSystemMetrics(0), _u2.GetSystemMetrics(1)
        _px, _py = int(arg("--x")), int(arg("--y"))
        if not (0 <= _px < _SW and 0 <= _py < _SH):
            return 2, json.dumps({"ok": False, "reason": "bad_point",
                                  "error": "坐标越界：(%d,%d) 不在屏幕范围 0..%d / 0..%d，已拒绝，未移动鼠标" % (_px, _py, _SW - 1, _SH - 1)},
                                  ensure_ascii=False)
    if cmd == "drag" and (arg("--from") or arg("--to")):
        # 2026-11-30：文档/模型都写 --from x,y --to x,y，但校验只认 --x/--y/--x2/--y2。
        # 在参数校验之前把 --from/--to 展开成 --x/--y/--x2/--y2，两种写法等价。
        _pt = {}
        for _k, _o in (("--from", ("--x", "--y")), ("--to", ("--x2", "--y2"))):
            _v = str(arg(_k) or "").strip()
            if _v and not (arg(_o[0]) and arg(_o[1])):
                _parts = re.split(r"[,\s]+", _v)
                if len(_parts) == 2 and all(re.fullmatch(r"-?\d+", p) for p in _parts):
                    _pt[_o[0]], _pt[_o[1]] = _parts
        if _pt:
            for _o, _v in _pt.items():
                sys.argv += [_o, _v]
    if cmd == "drag":
        for k in ("--x", "--y", "--x2", "--y2"):
            v = str(arg(k, "")).strip()
            if not v.lstrip("-").isdigit():
                return 2, json.dumps({"ok": False, "error": "drag 缺坐标：" + k + "=" + repr(v)}, ensure_ascii=False)
        # 2026-11-23：终点也必须在屏幕里（原来只查起点范围，终点会被 SetCursorPos 夹到屏幕边）
        import ctypes as _ct3
        _u3 = _ct3.windll.user32
        _SW3, _SH3 = _u3.GetSystemMetrics(0), _u3.GetSystemMetrics(1)
        for _kx, _kv, _lim in (("--x", int(arg("--x")), _SW3), ("--y", int(arg("--y")), _SH3),
                               ("--x2", int(arg("--x2")), _SW3), ("--y2", int(arg("--y2")), _SH3)):
            if not (0 <= _kv < _lim):
                return 2, json.dumps({"ok": False, "error": "坐标越界：%s=%d 不在屏幕范围 0..%d，已拒绝，未移动鼠标" % (_kx, _kv, _lim - 1)}, ensure_ascii=False)
    if cmd == "hover":
        # 2026-11-21 修（D10）：hover 原来恒 ok:true 且 out 为空，调用方什么也拿不到
        _hx, _hy = int(arg("--x")), int(arg("--y"))
        _hwin = str(arg("--window", "") or "").strip()
        # 2026-11-23：给了 --window 就走同一套前置（归属/弹窗/桌面）并支持 --dry；
        # 不给 --window 保持旧路径，免得打扰既有调用。
        if _hwin:
            _rc_h, _gh = guard_common(_hx, _hy, _hwin, has("--rel"),
                                      allow_covering=has("--allow-covering"), verb="hover")
            if _rc_h:
                return _rc_h, json.dumps(_gh, ensure_ascii=False)
            _hx, _hy = _gh["cx"], _gh["cy"]
        if has("--dry"):
            mark("悬停", True, dry=True)
            _hout = {"ok": True, "dry": True, "at": [_hx, _hy], "would_hover": True,
                     "window_title": (window_at(_hx, _hy)[2] or "")[:40],
                     "control_at": control_at(_hx, _hy)}
            if _DRY_OB: _hout["owner_busy"] = _DRY_OB
            return 0, json.dumps(_hout, ensure_ascii=False)
        rc5, b5 = run_motor("-Action", "hover", "-X", str(_hx), "-Y", str(_hy))
        d5 = _last_json(b5)
        d5["ok"] = bool(rc5 == 0) or bool(d5.get("control_at"))
        d5.pop("raw", None)
        d5["at"] = [_hx, _hy]
        d5["control_at"] = control_at(_hx, _hy)
        d5["focus"] = focused_info()
        return rc5, json.dumps(d5, ensure_ascii=False)
    if cmd == "rclick":
        _want_win, _err = _require_window("rclick")
        if _err:
            return 2, json.dumps(_err, ensure_ascii=False)
        _rc_v, _dv = cmd_rclick(int(arg("--x")), int(arg("--y")), _want_win, has("--rel"),
                                allow_covering=has("--allow-covering"), dry=has("--dry"))
        return _rc_v, json.dumps(_dv, ensure_ascii=False)
    if cmd == "dbl":
        _want_win, _err = _require_window("dbl")
        if _err:
            return 2, json.dumps(_err, ensure_ascii=False)
        _rc_v, _dv = cmd_dbl(int(arg("--x")), int(arg("--y")), _want_win, has("--rel"),
                             allow_covering=has("--allow-covering"), dry=has("--dry"))
        return _rc_v, json.dumps(_dv, ensure_ascii=False)
    if cmd == "drag":
        _want_win, _err = _require_window("drag")
        if _err:
            return 2, json.dumps(_err, ensure_ascii=False)
        # 2026-11-30：--from/--to 是文档和模型最自然的写法，之前只认 --x/--y/--x2/--y2，
        # 于是「按示例照抄」必然报 drag 缺坐标。两种写法都收。
        _dx1, _dy1 = arg("--x"), arg("--y")
        _dx2, _dy2 = arg("--x2"), arg("--y2")
        for _k, _vals in (("--from", (_dx1, _dy1)), ("--to", (_dx2, _dy2))):
            _v = str(arg(_k) or "").strip()
            if _v and (not _vals[0] or not _vals[1]):
                _parts = re.split(r"[,\s]+", _v)
                if len(_parts) == 2 and all(re.match(r"^-?\d+$", p) for p in _parts):
                    if _k == "--from":
                        _dx1, _dy1 = _parts
                    else:
                        _dx2, _dy2 = _parts
        if not all(str(x or "").strip() for x in (_dx1, _dy1, _dx2, _dy2)):
            return 2, json.dumps({"ok": False, "why": "drag 缺坐标：给 --x --y --x2 --y2，或 --from x,y --to x,y",
                                  "got": {"from": arg("--from"), "to": arg("--to")}}, ensure_ascii=False)
        _rc_v, _dv = cmd_drag(int(_dx1), int(_dy1), int(_dx2), int(_dy2),
                              _want_win, has("--rel"),
                              allow_covering=has("--allow-covering"), dry=has("--dry"))
        return _rc_v, json.dumps(_dv, ensure_ascii=False)
    if cmd == "click":
        # 2026-11-21 修（D7）：原来「画面变 或 焦点变」都算成功，点窗口空白处也 ok:true。
        # 新判据：像素变 或 该坐标上的控件身份变了 才算成功；只有焦点变不算。
        _cx, _cy = int(arg("--x")), int(arg("--y"))
        _want_win = str(arg("--window", "") or "").strip()
        # 2026-11-23（动作模型落地）：前置统一抽成 guard_common——rclick/dbl/drag/scroll 共用同一份。
        # 判决集合与顺序对 click 完全保持旧样：置前 → 让位闸 → --rel → 弹窗覆盖 → 落点归属 → 控件类型 → 桌面 → dry。
        _rc_g, _gc = guard_common(_cx, _cy, _want_win, has("--rel"),
                                  allow_covering=has("--allow-covering"), verb="click")
        if _rc_g:
            return _rc_g, json.dumps(_gc, ensure_ascii=False)
        _cx, _cy = _gc["cx"], _gc["cy"]
        _wcls, _wtitle = _gc["window_class"], _gc["window_title"] or ""
        _before0, _ctype0 = _gc["control_before"], _gc["control_type"]
        _type_ok, _is_leaf = _gc["type_clickable"], _gc["is_leaf"]
        _dry = has("--dry")
        if _dry:
            mark("点击", True, dry=True)
            _d6 = {
                "ok": True, "dry": True, "at": [_cx, _cy],
                "window_class": _wcls, "window_title": _wtitle[:40], "would_click": True,
                "effect": None,   # 预演没有真实效果；判成功要真点后看 effect 与界面回读
                "effect_note": "dry：只回执落点，不产生效果",
                "control_type": _ctype0, "type_clickable": _type_ok, "is_leaf": _is_leaf,
            }
            for _k in ("popup_dismissed", "would_dismiss", "would_focus"):
                if _gc.get(_k):
                    _d6[_k] = _gc[_k]
            if _DRY_OB:
                _d6["owner_busy"] = _DRY_OB
            # 2026-11-27（lead）：把 guard 的耗时/来源透出来（改前改后能直接对照）
            for _k in ("control_from", "control_ms", "guard_ms"):
                if _gc.get(_k) is not None:
                    _d6[_k] = _gc[_k]
            if globals().get("_RES_CLICK"):
                _d6["resolved"] = globals()["_RES_CLICK"]
            _d6["channel"] = "cdp" if ((globals().get("_RES_CLICK") or {}).get("by") == "web") else "win32"
            _attach_handle(_d6)
            return 0, json.dumps(_d6, ensure_ascii=False)
        # 2026-11-26（剪辑师报的存疑）：叠加窗口时可能点到别的窗口。点前记下目标句柄与
        # 「当时已经在的顶层窗口」，点后看前台还是不是它——新弹出的对话框不算错，
        # 前台换成点前就存在的另一个窗口才是「点错了」。
        _tgt_h = _hwnd_for_title(_want_win) if _want_win else 0
        _pre_hw = _top_hwnds()
        # 2026-11-23：动作.ps1 不回 changed，像素变化自己量（否则 pixel_changed 恒 False）
        _box = (max(0, _cx - 80), max(0, _cy - 60), _cx + 80, _cy + 60)
        _ph0, _img0 = _hash_region(_box)
        # 2026-11-28（状态差当证据）：点前拍一帧状态快照（前台/顶层窗口数/目标标题/窗口整幅）
        _st0 = _snap_state(_tgt_h or _fg_hwnd())
        _chain_before = control_chain_at(_cx, _cy)
        _before = _chain_before[-1] if _chain_before else control_at(_cx, _cy)
        _fi0 = focused_info() or ""
        # 2026-11-28.24：--elem-state 点前读控件自己的状态（选中/展开/开关/值）。
        # 只读；找不到控件或超预算就不记，不影响点击。
        _es0, _esm = None, None
        _nmx = str((globals().get("_RES_CLICK") or {}).get("name") or "")
        if has("--elem-state") and _nmx:
            try:
                import 元素状态 as _esm
                _ec6, _ew6 = _esm.find_control(_tgt_h or _fg_hwnd(), _nmx, budget_ms=800)
                if _ec6 is not None:
                    _es0 = _esm.state_of(_ec6)
            except Exception as _ee6:
                _es0, _esm = None, None
        rc6, b6 = run_motor("-Action", "click", "-X", str(_cx), "-Y", str(_cy))
        mark("点击", rc6 == 0, at=[_cx, _cy])
        time.sleep(0.2)
        _chain_after = control_chain_at(_cx, _cy)
        _after = _chain_after[-1] if _chain_after else control_at(_cx, _cy)
        mark("回读", True, after=_after)
        d6 = _last_json(b6)
        if isinstance(d6, dict):
            for _k in ("control_from", "control_ms", "guard_ms"):
                if _gc.get(_k) is not None:
                    d6[_k] = _gc[_k]
        # 2026-11-27：回执带一行 channel——cdp＝走页面坐标投递，win32＝真实鼠标/消息
        if isinstance(d6, dict):
            _by6 = (globals().get("_RES_CLICK") or {}).get("by")
            d6["channel"] = "cdp" if (_by6 == "web" or d6.get("click_via") == "cdp") else "win32"
        # 2026-11-26：点完看一眼前台窗口是不是目标（叠加窗口/多标签记事本时最容易点错）
        try:
            _fg1 = _fg_hwnd()
            d6["fg_after"] = _fg1
            if _tgt_h:
                d6["window_hwnd"] = _tgt_h
                d6["fg_is_target"] = bool(_fg1 == _tgt_h)
                if rc6 == 0 and _fg1 and _fg1 != _tgt_h:
                    if _fg1 in _pre_hw:
                        d6["clicked_other_window"] = True
                    else:
                        d6["fg_after_is_new"] = True
        except Exception as _efg:
            d6["fg_check_error"] = str(_efg)[:80]
        _ph1, _img1 = _hash_region(_box)
        if _ph0 and _ph1:
            d6["changed"] = (_ph0 != _ph1)
            d6["hash_before"] = _ph0
            d6["hash_after"] = _ph1
        pixel_changed = bool(d6.get("changed"))
        d6["pixel_changed"] = pixel_changed
        # 2026-11-28（状态差当证据）：落点像素之外，再看「界面结构」和「窗口整幅」变没变。
        # 起因：静区动作（点画布/点空白但远处面板更新）只比 160×120，被判 no_effect；
        # 反过来，光标闪烁又会让整幅比较误报——所以整幅要过 _img_diff 的双判据。
        _st1 = _snap_state(_tgt_h or _st0.get("fg") or _fg_hwnd())
        _wdiff = _img_diff(_st0.get("win_px"), _st1.get("win_px"))
        _sf = _state_diff(_st0, _st1)
        window_changed = bool(_wdiff.get("significant"))
        state_changed = bool(_sf) or bool(d6.get("elem_state_fields"))
        d6["window_changed"] = window_changed
        _wbb = _wdiff.get("bbox") or None
        _wcen = _diff_center_screen(_wdiff, _tgt_h or _st0.get("fg"))
        d6["window_diff"] = {"ratio": _wdiff.get("ratio"), "changed_px": _wdiff.get("changed_px"),
                             "bbox": _wbb, "center": _wcen}
        if _wcen:
            # 视觉差异反射（EFR 启发）：不只说「变了」，还说变在哪、离落点多远。
            # 变化点离点击点很远 → 要么坐标偏了，要么真正生效的是别处（窗口跳转/弹窗/快捷键副作用）。
            import math as _m
            _dist = int(_m.hypot(_wcen[0] - _cx, _wcen[1] - _cy))
            d6["diff_center"] = _wcen
            d6["diff_distance"] = _dist
            d6["diff_far_from_target"] = bool(_dist > 250)
        d6["state_fields"] = _sf
        d6["state_before"] = {"fg": _st0.get("fg"), "wins": _st0.get("wins"),
                              "title": (_st0.get("title") or "")[:40]}
        d6["state_after"] = {"fg": _st1.get("fg"), "wins": _st1.get("wins"),
                             "title": (_st1.get("title") or "")[:40]}
        # 2026-11-28.24：点后同一控件再读一次，只报真变了的字段（比像素硬）。
        if _es0 is not None and _esm is not None:
            try:
                _ec7, _ew7 = _esm.find_control(_tgt_h or _st1.get("fg") or _fg_hwnd(), _nmx, budget_ms=800)
                if _ec7 is None:
                    # 点完找不回同一个控件（导航展开把它重建了这类）：不拿空状态去比，
                    # 否则会报成「enabled/focusable 从 True 变 null」，看着像控件坏了。
                    d6["elem_state_after"] = None
                    d6["elem_state_why"] = "点后找不回这个控件：%s" % (str(_ew7)[:60],)
                else:
                    _es1 = _esm.state_of(_ec7)
                    _edf = _esm.diff(_es0, _es1)
                    d6["elem_state_fields"] = list(_edf.keys())
                    if _edf:
                        d6["elem_state"] = _edf
            except Exception as _ee7:
                d6["elem_state_error"] = str(_ee7)[:80]
        _chain_moved = bool(_chain_before) and bool(_chain_after) and (_chain_before != _chain_after)
        ident_changed = bool(_before) and bool(_after) and (_before != _after) or _chain_moved
        focus_only = bool(d6.get("focus_changed")) and not pixel_changed and not ident_changed
        # 2026-11-21 修（D7 二次，她实测发现）：点「本来就聚焦的输入框」不该判失败——
        # 输入框里早等着光标，点它只是把插入点挪进去，画面天然不变、控件身份也不变。
        # 上一版把这类点法一律判 ok:false，等于把「点中了但没变化」误判成没点中。
        # 判据：坐标上本来就是可输入控件（Edit/Document）且点完焦点确实落在输入控件里 → 算点中。
        # 2026-11-22（#48d0ac 四，实测「点中输入框却报 ok:false」）：
        # 原来要求 control_at 本身就是 Edit——但 Electron/Chromium 的网页画布在 UIA 里是
        # GroupControl，输入框只出现在焦点控件里。判据改成：点后焦点落在可输入控件，
        # 且（落点在该控件矩形内 或 点前落点上就是可输入控件）。
        _rect_f, _fi = focused_rect()
        _fi = _fi or ""
        _typed_before = ("Edit" in (_before or "")) or ("Document" in (_before or ""))
        _focus_is_typed = ("Edit" in _fi) or ("Document" in _fi)
        _point_in_focus = point_in_rect(_rect_f, _cx, _cy)
        _into_typed = bool(rc6 == 0 and _focus_is_typed and (_typed_before or _point_in_focus))
        # 2026-11-22（#cddedc 剪辑线报的边界）：点列表项时焦点从搜索框移到该项、画面与控件身份都不变。
        # 放宽，但只认「焦点落到的正是落点上的那个控件」——类型相同、名字互为前缀。
        # 不认「只要焦点变了」（那会把点空白也算成功）。
        def _same_control(a, b):
            if not a or not b:
                return False
            ta, na = (a.split(":", 1) + [""])[:2]
            tb, nb = (b.split(":", 1) + [""])[:2]
            if ta != tb:
                return False
            na, nb = (na or "").strip(), (nb or "").strip()
            if not na or not nb:
                return False
            return na.startswith(nb) or nb.startswith(na)

        # 焦点落在「落点控件链」上的任意一层都算命中（按钮里的文字标签/列表项都覆盖）
        _focus_is_at_point = bool(rc6 == 0 and _fi and any(_same_control(_fi, c) for c in _chain_after))
        d6["focused_before"] = _fi0
        d6["focused_after"] = _fi
        d6["focus_rect"] = list(_rect_f) if _rect_f else None
        d6["point_in_focus"] = _point_in_focus
        d6["focus_is_at_point"] = _focus_is_at_point
        d6["into_input"] = _into_typed
        d6["at"] = [_cx, _cy]
        d6["control_before"] = _before
        d6["control_after"] = _after
        d6["control_chain_before"] = _chain_before
        d6["control_chain_after"] = _chain_after
        d6["control_type"] = _ctype0
        d6["type_clickable"] = _type_ok
        d6["is_leaf"] = _is_leaf
        # 2026-11-28（状态差）：落点像素没变，但窗口整幅或界面状态变了，也算这次动作有落地证据。
        _changed_any = bool(pixel_changed or window_changed or state_changed)
        d6["changed_any"] = _changed_any
        # 2026-11-23（t7 F1）：改成关键字实参——历史上这里位置参数对调过一次（M12），
        # 关键字下再对调会直接写错名字；验收 G8 还会跑主流程 5 个场景钉住映射。
        d6["ok"] = bool(rc6 == 0 and click_verdict(
            pixel_changed=_changed_any, ident_changed=ident_changed, focus_only=focus_only,
            into_typed=_into_typed, focus_is_at_point=_focus_is_at_point))
        # 2026-11-26：前台落到了点前就存在的另一个窗口 → 明确判失败（她截图那次的真因）
        if d6.get("clicked_other_window") and d6.get("ok"):
            d6["ok"] = False
            d6["why"] = ("点完前台变成了另一个已存在的窗口（hwnd %s，目标 %s）：很可能点到了叠在上面的窗口，"
                          "不是目标窗口吃了这次点击") % (d6.get("fg_after"), d6.get("window_hwnd"))
        if rc6 == 0 and not d6["ok"]:
            if _focus_is_typed and not _point_in_focus:
                d6["why"] = "焦点在可输入控件上，但落点不在它的矩形内（点在边框/空白上）：不算点中输入框"
            else:
                d6["why"] = ("画面没变、该坐标上的控件也没变" + ("，只有焦点变了（不能算点中了）" if focus_only else "") +
                             "：这个坐标可能落在空白处，或目标没响应（窗口整幅与界面状态也没变）")
        elif rc6 == 0 and _into_typed:
            d6["why"] = ("点中了输入框（输入框不随点击改变画面），焦点已落在可输入控件内"
                         + ("，落点也在它的矩形里" if _point_in_focus else ""))
        elif rc6 == 0 and _focus_is_at_point:
            d6["why"] = "点中了：焦点落到的正是落点上的那个控件（画面与控件身份不变也算，如列表项/按钮）"
        d6["ident_changed"] = bool(ident_changed)
        # 2026-11-26（25.17）：把「到底什么变了」单独写成 effect，别只看 ok。
        # 起因：按名字点 DSH 侧栏，坐标对、CDP 也真投递了，但点击被一层 overlay 吃掉——
        # 只有 changed/focus 这些观察值，读回执的人分不出「点中了但界面本来就这状态」和
        # 「点空了/被挡住」。effect 只做观察记录（screen>ident>focus>none），不参与 ok 判定。
        if pixel_changed:
            d6["effect"] = "screen"
        elif window_changed:
            d6["effect"] = "screen_elsewhere"
        elif state_changed:
            d6["effect"] = "state"
        elif ident_changed:
            d6["effect"] = "ident"
        elif _focus_is_at_point or _into_typed:
            d6["effect"] = "focus"
        else:
            d6["effect"] = "none"
        if d6["effect"] == "none" and globals().get("_RES_CLICK"):
            d6["effect_hint"] = ("按名字点：界面、控件身份、焦点都没动。可能①本来就处于这个状态，"
                                 "②点击被浮层吃掉（resolve 里 hit_check/occluded 会先报），"
                                 "③目标不响应。别只凭 ok 判成功。")
        if d6.get("diff_far_from_target"):
            # 变了，但变的地方离落点很远：可能是弹窗/跳转/快捷键副作用，也可能是坐标偏了。
            # 只给观察和建议，不替调用方改动作——自动「照着变化点再点一下」会点错东西。
            d6["effect_hint"] = ("界面变了，但变化中心在 %s，离落点 %spx："
                                 "若不是这次点击该有的结果，先怀疑坐标偏了或窗口换了，别当成就点中了。"
                                 ) % (d6.get("diff_center"), d6.get("diff_distance"))
        if rc6 == 0 and (not d6["ok"]) and (not _changed_any) and (not ident_changed):
            # 慢响应：再等 0.45s 看一次；动画/加载中的界面在这一步才动
            time.sleep(0.45)
            _ph2, _img2 = _hash_region(_box)
            _slow = bool(_ph1 and _ph2 and _ph1 != _ph2)
            if not _slow:
                # 2026-11-28（状态差）：慢响应也看窗口整幅/状态，别只盯落点那 160×120
                _st2 = _snap_state(_tgt_h or _st0.get("fg") or _fg_hwnd())
                _w2 = _img_diff(_st0.get("win_px"), _st2.get("win_px"))
                _sf2 = _state_diff(_st0, _st2)
                if _w2.get("significant") or _sf2:
                    _slow = True
                    d6["window_diff_slow"] = {"ratio": _w2.get("ratio"), "bbox": _w2.get("bbox")}
                    d6["state_fields_slow"] = _sf2
            d6["slow_change"] = _slow
            d6["no_change_kind"] = "slow" if _slow else "nothing"
            if _slow:
                d6["why"] = "点后 0.2s 画面没变、0.65s 才变（慢响应/动画）：可能点中了，只是回读太早"
                if _img2 is not None:
                    _img1 = _img2
            else:
                d6["why"] = ("0.65s 内画面和控件都没变，也没有慢响应：这个坐标可能落在空白处，或目标确实没响应"
                             + ("（只有焦点变了）" if focus_only else ""))
                _sw = soft_window(d6.get("window_title") or arg("--window", ""))
                if _sw:
                    d6["soft_pass"] = True
                    d6["soft_count"] = _sw
                    d6["why"] += ("｜这个窗口的点击本来就没有视觉反馈（历史上 %d 次同款）——"
                                  "已记为软通过，不算动作失败" % _sw)
                _h6 = lesson_hint("click", d6.get("window_title") or arg("--window", ""))
                if _h6:
                    d6["lesson"] = _h6
                    d6["why"] += "｜教训：这个窗口同类没变化发生过 %d 次——%s" % (
                        int(_h6.get("fails") or 0), _h6.get("advice") or "")
            mark("无变化细分", True, kind=d6["no_change_kind"])
        mark("回读判据", d6["ok"], why=(d6.get("why") or "")[:80])
        # 2026-11-21（剪辑线 b0dc182c 指出「两套实现打架」）：把 点并验.py 的 --expect 能力搬进来，
        # 这样 spine click 只走这一条实现。原来插件走 点并验.py、CLI 走这里，
        # 于是昨晚修的 D7 判据（control_before/into_input/像素）在插件路径上是死代码。
        _exp = str(arg("--expect", "") or "").strip()
        if _exp:
            _rc_e, _b_e = run_py("验.py", _exp, timeout=90)
            try:
                d6["expect"] = _last_json(_b_e)
            except Exception:
                d6["expect"] = {"ok": False, "raw": str(_b_e)[:160]}
            if not bool((d6.get("expect") or {}).get("ok")):
                d6["ok"] = False
                d6["why"] = "目标状态没等到：" + _exp
            mark("目标状态", bool((d6.get("expect") or {}).get("ok")), expect=_exp)
        # 2026-11-23：样本在最终判定之后存（--expect 可能把 ok 翻成 false，别把负样本标成正样本）
        try:
            d6["window_title"] = (_wtitle or "")[:80]
            d6["sample"] = _click_samples(_cx, _cy, d6, _img1 if _img1 is not None else _img0, _box)
        except Exception as _es:
            d6["sample"] = {"err": str(_es)[:80]}
        if globals().get("_RES_CLICK"):
            d6["resolved"] = globals()["_RES_CLICK"]
        _attach_handle(d6)
        return rc6, json.dumps(d6, ensure_ascii=False)
    if cmd == "verify":
        # 2026-11-28（A2）：打字之后必须能把字读回来，否则「报成功但没做」永远发现不了。
        return verify_cmd()
    if cmd == "type":
        # 2026-11-21 修（D4）：type 原来只证明「发了」，不证明「落到了」。
        # 判据：输入前后焦点控件类型必须一致；变了就判没落到（回执带前后焦点）
        _txt = str(arg("--text", "") or "")
        # 2026-11-26（剪辑师实测 BUG 1）：type 只认 --text，位置参数被 arg() 静默吞掉、
        # 空文本也报 ok:true/chars:0 —— 「什么都没打，回执说成功」。
        if not _txt:
            _pos = []
            _i = 2
            while _i < len(sys.argv):
                _t = sys.argv[_i]
                if _t.startswith("-"):
                    _i += 2
                    continue
                _pos.append(_t)
                _i += 1
            _why = "type 没有要打的字（--text 为空）"
            if _pos:
                _why = ("type 只认 --text，你给的是位置参数 %r —— 一个字都没打出去（旧版会静默吞掉并报 ok:true）" % _pos[0])
            return 2, json.dumps({"ok": False, "reason": "empty_text", "chars": 0, "text": _txt,
                                  "positional": _pos[:3], "why": _why,
                                  "hint": "写法：type --window <标题> --text \"要打的字\""}, ensure_ascii=False)
        # 2026-11-28.34：--by web 走 CDP（Input.insertText），不抢前台键盘。
        if str(arg("--by", "") or "") == "web":
            import 目标 as _T
            _w_t = str(arg("--window", "") or "")
            if not _w_t:
                return 2, json.dumps({"ok": False, "reason": "no_window",
                                      "why": "type --by web 需要 --window（哪个网页）"},
                                     ensure_ascii=False)
            _r_t = _T.web_type(_w_t, _txt, selector=arg("--selector") or None)
            _r_t["text"] = _txt
            if has("--dry"):
                _r_t["dry"] = True
            return (0 if _r_t.get("ok") else 2), json.dumps(_r_t, ensure_ascii=False)
        # 2026-11-26（剪辑师 T4）：type 原来完全不看 --window —— 「type --window X」会把字打进
        # 当时真正有焦点的别人窗口（实测打进了 DSH 输入框）。与 key_cmd 同款前台守卫。
        _want_t = str(arg("--window", "") or "")

        _would_focus_t = None
        if _want_t:
            if not fg_is_target(_want_t):
                if has("--dry"):
                    _would_focus_t = _want_t
                else:
                    focus_window(_want_t)
                    time.sleep(0.2)
            if (not has("--dry")) and not fg_is_target(_want_t):
                return 1, json.dumps({"ok": False, "reason": "foreground_not_target", "chars": 0,
                                      "want": _want_t, "foreground": fg_title() or "",
                                      "why": "前台不是目标窗口，拒绝打字（字会打进别人窗口）",
                                      "hint": "先 spine focus --window，或核对窗口标题"}, ensure_ascii=False)
        # 2026-11-27（keeper）：句柄带 center 时先点一下聚焦——把焦点落到句柄记的那个控件上，
        # 这样 type 的字会进对输入框，而不是打到「前台窗口当前焦点」。让位闸跟 click 同款。
        _focus_clicked = None
        _hrec_t = globals().get("_HANDLE")
        if _hrec_t and not has("--dry"):
            _hc_t = _hrec_t.get("center") or []
            if len(_hc_t) >= 2:
                _idle_t = _idle_sec()
                if _idle_t is not None and not _idle_is_mine(_idle_t):
                    return 2, json.dumps({"ok": False, "reason": "idle_ge_4s",
                                          "why": "她正在用键鼠（空闲 %.1fs），不抢：稍等 4 秒再 type --handle" % _idle_t},
                                         ensure_ascii=False)
                run_motor("-Action", "click", "-X", str(int(_hc_t[0])), "-Y", str(int(_hc_t[1])))
                time.sleep(0.2)
                _focus_clicked = [int(_hc_t[0]), int(_hc_t[1])]
        f0 = focused_info()
        if has("--dry"):
            _dt = {"ok": True, "dry": True, "would_type": _txt,
                   "chars": len(_txt), "focus": f0,
                   "why": "--dry：只判焦点，没有打字"}
            if _focus_clicked:
                _dt["would_focus_click"] = _focus_clicked
            if _would_focus_t:
                _dt["would_focus"] = _would_focus_t
            if _DRY_OB:
                _dt["owner_busy"] = _DRY_OB
            _dt = _stamp_handle(_dt)
            return 0, json.dumps(_dt, ensure_ascii=False)
        # 2026-11-28（全面测试）：焦点不在可输入控件时，type 原来照样报 ok:true/chars:N。
        # 实测：把焦点点到 MenuItemControl:文件(F) 上再 type，回 chars:6，截图看一个字没进去。
        # 与 key_cmd 的 focus_editable 判据对齐：读得到焦点、且不是可输入控件 → 拒打。
        if f0 and not is_edit(f0):
            return 2, json.dumps({"ok": False, "reason": "focus_not_editable", "chars": 0,
                                  "text": _txt, "focus": f0,
                                  "why": "焦点不在可输入控件（当前 %s）：字会打进空处，一个都落不进输入框" % f0,
                                  "hint": "先 spine click 输入框（或 --handle 指到输入框）再 type"},
                                 ensure_ascii=False)
        # 2026-11-28（状态优先）：打字前先读一次焦点控件的文字，打完再读。
        # 读得到、前后一样 → 不能算成功（字可能打进了只读控件/空处）；读不到就不下结论。
        _tb = None
        if not has("--dry"):
            try:
                _tb = _read_ui_text()[0]
            except Exception:
                _tb = None
        # 2026-11-30（维修师实测）：输入框里已有 25 字草稿时 type 9 字，25 字被整段替换掉了
        # （焦点进来时常带全选，粘贴就顶掉原文；撤一步也只撤得掉新打的字）。
        # 默认改成「接着写」：先把光标挪到末尾（顺带清选区）；要覆盖请显式 --replace。
        _append_mode = None
        if _tb and not has("--replace") and not has("--dry"):
            run_motor("-Action", "key", "-Keys", "^{END}")
            time.sleep(0.08)
            _append_mode = True
        rc3, b3 = run_motor("-Action", "type", "-Text", _txt)
        mark("输入", rc3 == 0, n=len(str(arg("--text", ""))))
        time.sleep(0.2)
        f2 = focused_info()
        _t0 = (f0 or "").split(":", 1)[0].strip()
        _t2 = (f2 or "").split(":", 1)[0].strip()
        kept = (not f0) or (_t0 == _t2)
        mark("回读焦点", kept, before=f0, after=f2)
        try:
            d = json.loads([x for x in (b3 or "").splitlines() if x.strip().startswith("{")][-1])
        except Exception:
            d = {"ok": rc3 == 0, "raw": (b3 or "")[-200:]}
        d["focus_before"] = f0
        d["focus_after"] = f2
        d["focus_kept"] = kept
        if d.get("ok") and not kept:
            d["ok"] = False
            d["why"] = "文字发出去了但焦点变了（" + _t0 + " → " + _t2 + "）：可能没落到目标输入框"
        if _focus_clicked:
            d["focus_clicked"] = _focus_clicked
        if _append_mode:
            d["append_mode"] = True
            d["hint_append"] = "原内容已保留，新字接在末尾；要覆盖请加 --replace"
        # 状态优先：能读到文字就比前后；一样就判「没落地」（这一条不靠像素、不靠 chars 自报）
        try:
            _ta = _read_ui_text()[0]
        except Exception:
            _ta = None
        d = _type_state_verdict(d, _tb, _ta)
        # 2026-11-28（A2）：--expect 时打完立刻回读，读不到就判没落地（不靠 chars 自证）。
        _exp = str(arg("--expect", "") or "")
        if _exp and d.get("ok"):
            _now, _eng, _finfo = _read_ui_text()
            _hit = bool(_now is not None and _exp in _now)
            d["verified"] = _hit
            d["verify_engine"] = _eng
            d["verify_focus"] = _finfo
            if _now is not None:
                d["verify_len"] = len(_now)
            if not _hit:
                d["ok"] = False
                d["why"] = "字发出去了但回读不到期望串（验 %r，读回 %s）——判没落地" % (_exp[:40], ("%d 字" % len(_now)) if _now is not None else _eng)
        d = _stamp_handle(d)
        return (0 if d.get("ok") else 9), json.dumps(d, ensure_ascii=False)
    if cmd == "key":
        # 2026-11-28.34：--by web 走 CDP，不抢前台键盘。
        if str(arg("--by", "") or "") == "web":
            import 目标 as _T
            _w_k = str(arg("--window", "") or "")
            _k_k = str(arg("--key", "") or arg("--name", "") or "ENTER")
            if not _w_k:
                return 2, json.dumps({"ok": False, "reason": "no_window",
                                      "why": "key --by web 需要 --window（哪个网页）"},
                                     ensure_ascii=False)
            _r_k = _T.web_key(_w_k, _k_k)
            return (0 if _r_k.get("ok") else 2), json.dumps(_r_k, ensure_ascii=False)
        # 2026-11-20：原来直接 run_ps 发键（SendKeys 无窗口参数、不验焦点）→ ^L 打空。
        # 现在走 key_cmd：前台守卫 + 地址栏先取焦点 + 回读焦点，见文件上方函数注释。
        return key_cmd()
    if cmd == "scroll":
        # 2026-11-21 修（D8）：方向原来不校验，dir=sideways 也照样 ok:true 并回执 SCROLL sideways
        # 2026-11-21（剪辑线指出）：缺 --dir 时原来默认 down 并真滚屏，属于「静默动作」。
        _raw_dir = str(arg("--dir", "") or "").strip()
        if not _raw_dir:
            return 2, json.dumps({"ok": False, "why": "scroll 缺 --dir：必须显式给 up/down/left/right（不再默认 down 静默滚屏）"}, ensure_ascii=False)
        _want_win, _err = _require_window("scroll")
        if _err:
            return 2, json.dumps(_err, ensure_ascii=False)
        _xv = str(arg("--x", "") or "").strip()
        _yv = str(arg("--y", "") or "").strip()
        # 2026-11-23（t7 F4）：原来 --x 数字、--y 非数字时把 y 静默当「没给」，等于悄悄换了个落点滚。
        # 现在只要给了任一坐标，就必须两个都是整数，否则显式拒绝、一格都不滚。
        if _xv or _yv:
            if not (_xv.lstrip("-").isdigit() and _yv.lstrip("-").isdigit()):
                return 2, json.dumps({"ok": False,
                                      "why": "scroll 的 --x/--y 必须同时给且都是整数（x=%r y=%r）：坐标非法，已拒绝、未滚轮"
                                             % (_xv, _yv)}, ensure_ascii=False)
            _sx, _sy = int(_xv), int(_yv)
        else:
            _sx = _sy = None
        _rc_v, _dv = cmd_scroll(_raw_dir, arg("--amount", "3"), _sx, _sy, _want_win,
                                has("--rel"), allow_covering=has("--allow-covering"), dry=has("--dry"))
        _dv = _stamp_handle(_dv)
        return _rc_v, json.dumps(_dv, ensure_ascii=False)
    if cmd == "msg":
        _rc_m, _bm = msg_cmd()
        if globals().get("_HANDLE"):
            try:
                _dm = _bm if isinstance(_bm, dict) else json.loads(_bm)
                if isinstance(_dm, dict):
                    _bm = json.dumps(_stamp_handle(_dm), ensure_ascii=False)
            except Exception:
                pass
        return _rc_m, _bm
    if cmd == "ledger":
        return ledger_cmd()
    if cmd == "gate":
        return run_motor("-Action", "probe")
    if cmd in ("--help", "-h", "help", "verbs", "?"):
        # 2026-11-30：以前 --help 会落到「未知动词」，等于这个入口没有说明书。
        return 0, json.dumps({"ok": True, "help": True,
                              "verbs": _VERBS_QUICK,
                              "how": "每个动词都支持 python 脊髓统.py <动词> --help（参数白名单见各动词）",
                              "examples": ["windows", "find --name 新会话 --window \"DeepSeek Harness\"",
                                           "act --name 新会话 --window \"DeepSeek Harness\"",
                                           "drag --from 100,100 --to 400,300 --window 记事本",
                                           "record --action start",
                                           "macro learn --name 演示宏",
                                           "macro --name 演示宏 --dry",
                                           "see --kind overlay"]}, ensure_ascii=False)
    return 2, json.dumps({"ok": False, "human_required": True, "reason": "unknown_verb",
                          "why": "未知动词: %s（找不到对应动作，交给人判断）" % cmd,
                          "verbs": _VERBS_QUICK,
                          "next": "确认动词拼写，或跑 --help 看清单"}, ensure_ascii=False)

# ==== 2026-12-05（C1）：退化路也要有验收关 ====
# 这份副本是 dsh-spine 插件自带的脊髓统（老版本，没有 menu 动词）。原来它就是个独立实现，
# 8814 服务不在时 index.js 直接跑它 —— 于是生产判据只挂在主仓那份上，这条退化路一条判据都没有。
# 现在两条规矩：
#   ① 主仓那份在 → 原样转发给它跑（判据只能有一份，不在副本里复制第二份定义）；
#   ② 主仓不在 → 仍然用本文件的老实现，但回执必须过 主仓的 判据验收.关卡()；
#      连判据模块都拿不到时 fail-closed：ok 判红，验收.拒因 写「判据不可用」。
_CANON = {"dir": None, "mtime": None}


def _canonical_dirs():
    """主仓 工具\界面反射 的候选位置：环境变量 → 相对本文件向上 → 绝对路径 BASE。"""
    out = []
    for k in ("GUGA_SPINE_HOME", "SPINE_HOME"):
        v = str(os.environ.get(k) or "").strip()
        if v:
            out.append(v)
    out.append(os.path.abspath(os.path.join(HERE, "..", "..", "..", "工具", "界面反射")))
    out.append(os.path.abspath(os.path.join(HERE, "..", "..", "..", "..", "工具", "界面反射")))
    out.append(os.path.join(BASE, "工具", "界面反射"))
    seen, uniq = set(), []
    for p in out:
        q = os.path.abspath(p)
        if q.lower() not in seen:
            seen.add(q.lower())
            uniq.append(q)
    return uniq


def _canonical_spine():
    """主仓 脊髓统.py 的路径；找不到返回 None。"""
    for d in _canonical_dirs():
        p = os.path.join(d, "脊髓统.py")
        if os.path.isfile(p):
            return p
    return None


def _run_canonical(path):
    """把这次调用原样转给主仓那份（同一套 argv）。拿不到 JSON 回执就返回 (None, "")，
    让调用方走「老实现 + 验收关」的路，而不是把一段非 JSON 当回执交出去。"""
    try:
        import subprocess
        p = subprocess.run([sys.executable, path] + sys.argv[1:],
                           capture_output=True)
        out = (p.stdout or b"").decode("utf-8", "replace").strip()
        if out.startswith("{"):
            return int(p.returncode), out
        return None, ""
    except Exception:
        return None, ""


def _判据模块():
    """同一份判据：只从主仓 工具\界面反射\判据验收.py 加载（按 mtime 热载）。
    返回 (mod, err)；err 非空 = 判据不可用，调用方必须 fail-closed。"""
    p = None
    for d in _canonical_dirs():
        cand = os.path.join(d, "判据验收.py")
        if os.path.isfile(cand):
            p = cand
            break
    if not p:
        return None, "主仓 工具\\界面反射\\判据验收.py 找不到（找过：%s）" % "; ".join(_canonical_dirs())
    try:
        mt = os.path.getmtime(p)
    except Exception:
        mt = None
    if _CANON["dir"] == p and _CANON["mtime"] is not None and mt == _CANON["mtime"]:
        if _CANON.get("mod") is not None:
            return _CANON["mod"], None
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location("判据验收_生产", p)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _CANON.update({"dir": p, "mtime": mt, "mod": mod})
        return mod, None
    except Exception as e:
        return None, "%s: %s" % (type(e).__name__, str(e)[:160])


def _验收关卡(动词, d, **上下文):
    """退化路的验收关：证据不足时 true → false；判据不可用时也判红（不许静默跳过）。"""
    mod, err = _判据模块()
    _was_ok = bool(d.get("ok"))
    if mod is None:
        d["验收"] = {"verb": 动词, "pass": False,
                     "拒因": "判据不可用：%s" % err,
                     "checks": [{"判据": "判据模块可用", "绿": False, "why": err}]}
    else:
        try:
            d["验收"] = mod.关卡(动词, d, **上下文)
        except Exception as e:
            d["验收"] = {"verb": 动词, "pass": False, "checks": [],
                         "拒因": "关卡调用出错：%s: %s" % (type(e).__name__, str(e)[:120])}
    # 2026-12-05（fix-5 / review-5 C1）：退化路的判决也要自带 级别——
    # 主仓那份走 关卡() 会写 级别/未验证；这里两条兜底分支以前只写 pass，
    # 折叠后读的人就看不出「这一条到底是红还是没判」。
    if isinstance(d.get("验收"), dict):
        d["验收"].setdefault("级别", "红" if not d["验收"].get("pass") else "绿")
        d["验收"].setdefault("gate_pass", bool(d["验收"].get("pass")))
    if _was_ok and not d["验收"].get("pass"):
        d["ok"] = False
        d["验收_拒因"] = d["验收"].get("拒因")
        d["why"] = ((d.get("why") or "") + "｜验收关：%s" % (d["验收"].get("拒因") or ""))[:600]
    return d


def _退化路验收(rc, blob):
    """老实现跑出来的回执，出主入口之前过一遍验收关（click/type/find/menu）。
    ok 被翻红时 rc 一起改，不然调用方看退出码还是 0。"""
    try:
        cmd0 = (sys.argv[1] if len(sys.argv) > 1 else "").strip().lower()
    except Exception:
        cmd0 = ""
    if cmd0 not in ("click", "type", "find", "menu", "menupath"):
        return rc, blob
    try:
        d = json.loads(blob)
    except Exception:
        return rc, blob
    if not isinstance(d, dict):
        return rc, blob
    d = _验收关卡(cmd0, d)
    if rc == 0 and not d.get("ok"):
        rc = 9
    return rc, json.dumps(d, ensure_ascii=False)


def main():
    """25.36 统一出口：动词原样跑 _main_impl，回执过一遍 _receipt_wrap。
    这样所有动词（含 ops/selfcheck 的每一步）都带 state/contract/layer；失败时落证据包。

    2026-12-05（C1）：主仓那份在就转给它；不在就用本文件的老实现 + 验收关。"""
    _t0 = time.time()
    _canon = _canonical_spine()
    if _canon:
        _rc_c, _blob_c = _run_canonical(_canon)
        if _blob_c:
            return _rc_c, _blob_c
    _rec_depth = len(_REC_PENDING)
    rc, blob = _main_impl()
    try:
        _rec_flush(_rec_depth, ok=(rc == 0))
    except Exception:
        pass
    try:
        rc, blob = _receipt_wrap(rc, blob, elapsed_ms=int((time.time() - _t0) * 1000))
    except Exception as e:
        try:
            sys.stderr.write("[receipt] 包装失败，原样返回：%s\n" % str(e)[:200])
        except Exception:
            pass
    try:
        return _退化路验收(rc, blob)
    except Exception:
        return rc, blob


if __name__ == "__main__":
    _CMD0 = sys.argv[1] if len(sys.argv) > 1 else "status"
    # 2026-11-25.43 她 m16615：整段活都亮着——动作类动词从进程开始到结束持续心跳
    _HUDTIP = None
    if _CMD0 in ("click", "type", "key", "scroll", "drag", "hover", "rclick", "dbl", "msg", "ops", "selfcheck"):
        try:
            import 提示 as _HUDTIP
            _HUDTIP.begin("脊髓·" + _CMD0)
        except Exception:
            _HUDTIP = None
    trace_begin(sys.argv[1] if len(sys.argv) > 1 else "status")
    try:
        rc, blob = main()
    except Exception as _e:
        rc, blob = 1, json.dumps({"ok": False, "why": "未捕获异常：%s" % str(_e)[:300]}, ensure_ascii=False)
        try:
            with open(os.path.join(HERE, "脊髓统-异常.log"), "a", encoding="utf-8") as _lf:
                _lf.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), str(_e)[:300]))
        except Exception:
            pass
    try:
        trace_end(rc, blob)
    except Exception:
        pass
    try:
        if _HUDTIP is not None:
            _HUDTIP.end()
    except Exception:
        pass
    print(blob)
    sys.exit(rc)
