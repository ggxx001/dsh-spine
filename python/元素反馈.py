# -*- coding: utf-8 -*-
"""元素反馈.py —— 把「用没用上」回写进元素库（2026-11-20 补断掉的回路）
为什么需要：库里 success/attempts 全是 0 —— 只有 手眼.py 会回写，而主路（脊髓统/反射服务/点到位）不经过它，
于是遗忘没数据、敏化也没输入。

用法（当模块）: import 元素反馈; 元素反馈.record(tpl_path_or_name, ok=True, note="see+click")
用法（当脚本）: python 元素反馈.py --tpl <模板路径> --ok 1 --note "test"
"""
import json, os, sys, time

LIB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "学习到的元素.json")


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%S+08:00")


def _load():
    with open(LIB, encoding="utf-8") as f:
        return json.load(f)


def _norm(p):
    # Windows 路径大小写不敏感——不统一小写会 miss（独立会话 2026-11-20 指出）
    return (p or "").replace("\\", "/").strip().lower()


def _match(items, item, key):
    """匹配规则（2026-11-20 收紧）：① 完整模板路径相同 → 命中；② 元素名相同 → 命中；
       ③ **只有当 basename 在库里唯一时**才按 basename 命中——否则会把结果误记到别的目录同名文件上
       （实测：一条 record 命中 2 条，就是 basename 太宽）。"""
    if not key:
        return False
    k = _norm(str(key))
    if _norm(item.get("template")) and _norm(item.get("template")) == k:
        return True
    if (item.get("name") or "") == str(key):
        return True
    # 2026-11-20：OCR 分支的键是屏幕上的文字，库里存在 ui_text 字段（115 条），必须比它
    if (item.get("ui_text") or "").strip() == str(key).strip():
        return True
    base = os.path.basename(k)
    if base:
        same = [x for x in items if os.path.basename(_norm(x.get("template"))) == base]
        if len(same) == 1 and same[0] is item:
            return True
    return False


def record(key, ok, note="", count=1):
    """回写一次使用结果。返回命中的条目数（0 表示库里没有这条）。"""
    try:
        j = _load()
    except Exception as e:
        return {"ok": False, "err": str(e)[:100]}
    hit = 0
    _all = j.get("items", [])
    for it in _all:
        if not _match(_all, it, key):
            continue
        hit += 1
        # 2026-11-25（t29-1）：三本账分开记——attempts/success 是旧字段（敏化在用），
        # use/hit/miss 是这次加的显式计数，回执里能直接看到「用了没、成了没」。
        it["attempts"] = int(it.get("attempts") or 0) + count
        it["use"] = int(it.get("use") or 0) + count
        if ok:
            it["success"] = int(it.get("success") or 0) + count
            it["hit"] = int(it.get("hit") or 0) + count
            it["miss_streak"] = 0
            it["last_hit"] = _now()
            # 命中过的候选升为 active（用得上就别让它沉底）
            if it.get("status") == "candidate":
                it["status"] = "active"
            it.pop("last_miss", None)
        else:
            it["miss"] = int(it.get("miss") or 0) + count
            it["last_miss"] = _now()
            # 2026-11-25（t29-1）：连续失败 ≥2 次 → 降权（active→candidate），**不删**。
            # 原来只写 last_miss，遗忘元素.py 只按日期判，失败永远换不来降级。
            it["miss_streak"] = int(it.get("miss_streak") or 0) + count
            if it["miss_streak"] >= 2 and it.get("status") == "active":
                it["status"] = "candidate"
                it["demoted_at"] = _now()
                it["demote_why"] = "连续失败 %d 次（t29，降权不删）" % it["miss_streak"]
        if note:
            it["last_note"] = str(note)[:80]
    if hit:
        try:
            tmp = LIB + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(j, f, ensure_ascii=False, indent=1)
            os.replace(tmp, LIB)
        except Exception as e:
            return {"ok": False, "err": "写盘失败：" + str(e)[:80], "hit": hit}
    return {"ok": True, "hit": hit}


def penalty(key, floor=0.5):
    """敏化：这条元素历史上失败越多，权重越低。
       没数据 → 1.0（不惩罚新人）；有数据 → max(floor, 0.5 + 成功率*0.5)。
       2026-11-20：没有它，同一个点错的元素会被反复选中。"""
    try:
        j = _load()
    except Exception:
        return 1.0
    _all = j.get("items", [])
    for it in _all:
        if not _match(_all, it, key):
            continue
        att = int(it.get("attempts") or 0)
        if att <= 0:
            return 1.0
        rate = float(it.get("success") or 0) / att
        return max(floor, 0.5 + rate * 0.5)
    return 1.0


def keys_for(control="", window="", limit=2):
    """按「控件身份 + 窗口」找库里的条目键（2026-11-25 t29-1）。
    坐标点击没有模板名，但 UIA 会告诉我们点了什么（ButtonControl:打开右侧边栏）。
    名字对得上就回写，不要求坐标落在元素 12px 内——否则「按坐标点」这条主路永远不回写。
    """
    try:
        j = _load()
    except Exception:
        return []
    parts = (control or "").split(":", 1)
    ctype = (parts[0] or "").strip().lower()
    cname = (parts[1] if len(parts) > 1 else "").strip().lower()
    if not cname:
        return []
    out = []
    for it in j.get("items", []):
        n = it.get("name") or ""
        nn = n.split(":", 1)
        nm = (nn[1] if len(nn) > 1 else nn[0]).strip().lower()
        if not nm or nm != cname:
            continue
        if ctype and len(nn) > 1 and nn[0].strip() and nn[0].strip().lower() != ctype:
            continue
        w = (it.get("window") or "").strip().lower()
        if window and w and w not in window.lower() and window.lower() not in w:
            continue
        k = it.get("template") or it.get("name")
        if k:
            out.append(k)
        if len(out) >= limit:
            break
    return out


def main():
    a = sys.argv[1:]
    def arg(n, d=""):
        return a[a.index(n) + 1] if n in a else d
    if "--penalty" in a:
        k = arg("--penalty")
        print(json.dumps({"key": k, "penalty": round(penalty(k), 3)}, ensure_ascii=False))
        return 0
    key = arg("--tpl") or arg("--name")
    ok = arg("--ok", "1") in ("1", "true", "True")
    if not key:
        print(json.dumps({"ok": False, "err": "缺 --tpl 或 --name"}, ensure_ascii=False)); return 2
    r = record(key, ok, arg("--note", ""))
    print(json.dumps(r, ensure_ascii=False))
    return 0 if r.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
