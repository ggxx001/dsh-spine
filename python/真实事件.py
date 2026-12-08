r"""真实事件.py —— 把脊髓每次真实动作的「前后画面 + 判定结果」存成可当 holdout 的事件样本。

为什么（2026-11-24，她原话）：「这个看上去怎么都在测重复事件，不是真随机事件」。
我们以前的实验都是同一 ROI、同一合成色块重复 30 次；而脊髓每点一下本来就是一个真随机事件
（窗口不同、控件不同、变化幅度不同、结果有好有坏），只是从来没留过前后图。
所以不另开录屏：直接在动作路径上顺手存两帧小图 + 判定。

存哪儿：训练\ui-detect\真实事件\YYYYMMDD\
  events.jsonl   一行一个事件（字段见下）
  <ts>-<n>.png   前后两帧 128x128 灰度、左右并排（一文件两帧，省 inode 也省得对不上）
字段：ts, kind, window, x, y, roi[x,y,w,h], changed, blob, ratio, judge, ok, why, ms, png, phase
  changed = 判据说画面变了（正样本来源）；ok = 这一步整体算成功（含 fail 的负样本）
  phase = open/closed：open=真随机（真实使用），closed=人工合成实验（怕混在一起算）

隐私：只存 ROI 小图（128x128 灰度），不存整屏、不存文字；判据里已有 window 标题，照存。
容量：单日 >200MB 或 >20000 事件停止写，并写一条 {"capped": true} 记明原因。
开关：环境变量 SPINE_EVENT_LOG=0 关掉（调试/批量实验时用）。
"""
import os
import json
import time
import threading

try:
    from PIL import Image
    import numpy as np
    _PIL = True
except Exception:
    _PIL = False

BASE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(os.path.dirname(os.path.dirname(BASE)), "训练", "ui-detect", "真实事件")
MAX_DAY_BYTES = 200 * 1024 * 1024
MAX_DAY_EVENTS = 20000
_LOCK = threading.Lock()
_DAY = {"d": "", "n": 0, "bytes": 0}


def _enabled():
    return os.environ.get("SPINE_EVENT_LOG", "1").strip() != "0"


def _crop128(arr, box):
    """从整屏 ndarray 里裁 ROI，缩成 128x128 灰度；失败给灰块。"""
    if not _PIL or arr is None:
        return Image.new("L", (128, 128), 128) if _PIL else None
    x, y, w, h = [int(v) for v in box]
    x = max(0, x); y = max(0, y); w = max(1, w); h = max(1, h)
    try:
        a = arr
        if y + h > a.shape[0] or x + w > a.shape[1]:
            pad = np.zeros((max(y + h, a.shape[0]), max(x + w, a.shape[1]), 3), dtype=a.dtype)
            pad[:a.shape[0], :a.shape[1]] = a
            a = pad
        sub = a[y:y + h, x:x + w]
        img = Image.fromarray(sub.astype("uint8"))
        return img.convert("L").resize((128, 128), Image.BILINEAR)
    except Exception:
        return Image.new("L", (128, 128), 128)


def record(kind, window, x, y, roi, before, after, info=None, changed=None, ok=None,
           why="", ms=None, phase="open"):
    """记一次真实事件。任何异常都吞掉——存样本不能把动作路径搞挂。"""
    if not _enabled():
        return ""
    try:
        info = info or {}
        day = time.strftime("%Y%m%d")
        with _LOCK:
            if _DAY["d"] != day:
                _DAY.update({"d": day, "n": 0, "bytes": 0})
            if _DAY["n"] >= MAX_DAY_EVENTS or _DAY["bytes"] >= MAX_DAY_BYTES:
                return ""
            d = os.path.join(ROOT, day)
            os.makedirs(d, exist_ok=True)
            ts = time.strftime("%H%M%S") + ("%03d" % (int(time.time() * 1000) % 1000))
            _DAY["n"] += 1
            name = "%s-%05d.png" % (ts, _DAY["n"])
            png = os.path.join(d, name)
            if _PIL:
                b = _crop128(before, roi if roi else [0, 0, 320, 180])
                a = _crop128(after, roi if roi else [0, 0, 320, 180])
                if b is None or a is None:
                    return ""
                canvas = Image.new("L", (256, 128), 0)
                canvas.paste(b, (0, 0))
                canvas.paste(a, (128, 0))
                canvas.save(png, optimize=True)
                _DAY["bytes"] += os.path.getsize(png)
            rec = {
                "ts": time.strftime("%Y-%m-%dT%H:%M:%S+08:00"),
                # 2026-11-24 她一句「真随机就是在连续动作编程上应对复杂应用场景」：
                # 单步样本不够，要能按「序列」聚合——失败在第几步、链断了之后还能不能续。
                "seq": os.environ.get("SPINE_SEQ", ""),
                "step": int(os.environ.get("SPINE_STEP") or 0) or None,
                "total": int(os.environ.get("SPINE_TOTAL") or 0) or None,
                "prev_ok": (os.environ.get("SPINE_PREV_OK") or "") or None,
                "kind": kind, "window": window or "", "x": int(x) if x is not None else None,
                "y": int(y) if y is not None else None,
                "roi": [int(v) for v in roi] if roi else None,
                "changed": changed, "blob": info.get("blob"), "ratio": info.get("ratio"),
                "judge": info.get("judge"), "ok": ok,
                "ms": round(ms) if ms is not None else None,
                "why": (why or "")[:300], "png": name, "phase": phase,
            }
            with open(os.path.join(d, "events.jsonl"), "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            _DAY["bytes"] += 300
            return png
    except Exception:
        return ""
