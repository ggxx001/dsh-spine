# 查规则.py —— 把教训变成「动手前自动查」的条件反射（不是靠我想起来）
# 用法: python 查规则.py --action click [--window 剪映] [--interface B站] [--no-target] [--new-window]
import os, sys, json, argparse
HERE = os.path.dirname(os.path.abspath(__file__))
BOOK = os.path.join(HERE, "反射规则.json")

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--action", required=True)
    ap.add_argument("--window", default="")
    ap.add_argument("--interface", default="")
    ap.add_argument("--no-target", action="store_true")
    ap.add_argument("--new-window", action="store_true")
    # 2026-11-24（t14）：三个硬边界开关。默认 False —— 不传就完全不影响现有规则，
    # 传了才让「安全桌面 / 截图失败 / 后台框」三条规则参与判断。
    ap.add_argument("--secured-desktop", action="store_true")
    ap.add_argument("--grab-failed", action="store_true")
    ap.add_argument("--bg-dialog", action="store_true")
    a = ap.parse_args()
    rules = json.load(open(BOOK, encoding="utf-8"))["rules"]
    hits = []
    for r in rules:
        w = r.get("when", {})
        if w.get("action") != a.action: continue
        if w.get("no_target") and not a.no_target: continue
        if w.get("new_window") and not a.new_window: continue
        if w.get("interface_in") and a.interface not in w["interface_in"]: continue
        if w.get("secured_desktop") and not a.secured_desktop: continue
        if w.get("grab_failed") and not a.grab_failed: continue
        if w.get("bg_dialog") and not a.bg_dialog: continue
        hits.append({"id": r["id"], "require": r.get("require", []), "why": r.get("why", ""),
                     "block": bool(r.get("block"))})
    out = {"action": a.action, "window": a.window, "count": len(hits), "rules": hits,
           "blocked": any(h["block"] for h in hits)}
    print(json.dumps(out, ensure_ascii=False))
    return 1 if out["blocked"] else 0

if __name__ == "__main__": sys.exit(main())