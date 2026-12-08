# -*- coding: utf-8 -*-
"""脊髓卫生检查（可每月跑一次）。

只做三件事：
1) 静态体检：py_compile 全模块、重复顶层函数、非 UTF-8 文件、pycache 大小、备份/临时文件占用
2) --apply 清理：把一次性的 _probe/_tmp/_steps 之类挪进 `_回收站/<日期>/`（不删）、`.bak-*` 挪进 `交接/_备份/<日期>/`
3) 从不动 `_测试_*`、`_测_*`、`_诊断_*`、`_验文档_*`：它们是回归和证据链的一部分

用法：python 卫生.py [--apply] [--json]
"""
import ast
import io
import json
import os
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
KEEP_PREFIX = ("_测试_", "_测_", "_诊断_", "_验文档_", "_验收_", "_测试_", "_tmp_e2e")
BAK_DIR = os.path.join(HERE, "..", "..", "交接", "_备份")


def _py_files():
    return sorted(f for f in os.listdir(HERE) if f.endswith(".py") and not f.startswith("_归档"))


def check_compile(mods):
    bad = []
    for f in mods:
        r = subprocess.run([sys.executable, "-m", "py_compile", os.path.join(HERE, f)],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        if r.returncode != 0:
            bad.append({"file": f, "err": (r.stderr or "").strip().splitlines()[-1:]})
    return bad


def check_dup_defs(mods):
    dups = []
    for f in mods:
        try:
            tree = ast.parse(io.open(os.path.join(HERE, f), encoding="utf-8").read())
        except Exception as e:
            dups.append({"file": f, "err": str(e)})
            continue
        seen = {}
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                seen.setdefault(node.name, []).append(node.lineno)
        for name, lines in seen.items():
            if len(lines) > 1:
                dups.append({"file": f, "name": name, "lines": lines})
    return dups


def check_encoding(mods):
    bad = []
    for f in mods:
        try:
            io.open(os.path.join(HERE, f), encoding="utf-8").read()
        except UnicodeDecodeError:
            bad.append(f)
    return bad


def _imported_mods():
    """被别的模块 import 的下划线文件是库，不是临时文件（2026-11-29 踩过：_cdp.py 被挪走，网页层全挂）。"""
    import glob
    import re
    names = set()
    for p in glob.glob(os.path.join(HERE, "*.py")):
        try:
            t = io.open(p, encoding="utf-8").read()
        except Exception:
            continue
        for m in re.finditer(r"(?m)^\s*(?:import|from)\s+(_[A-Za-z][A-Za-z0-9_]*)", t):
            names.add(m.group(1))
    return names


def scan_temp():
    keep, junk = [], []
    imported = _imported_mods()
    for f in os.listdir(HERE):
        if not f.startswith("_") or f.endswith(".py") is False and not f.endswith((".json", ".png")):
            continue
        if f.startswith(KEEP_PREFIX) or f[:-3] in imported:
            keep.append(f)
        else:
            junk.append(f)
    return keep, junk


def scan_bak():
    return sorted(f for f in os.listdir(HERE) if ".bak-" in f)


def apply_cleanup(junk, baks):
    day = time.strftime("%Y%m%d")
    recycle = os.path.join(HERE, "_回收站", day)
    bakdst = os.path.join(BAK_DIR, day)
    os.makedirs(recycle, exist_ok=True)
    os.makedirs(bakdst, exist_ok=True)
    moved = {"junk": [], "bak": []}
    for f in junk:
        shutil.move(os.path.join(HERE, f), os.path.join(recycle, f))
        moved["junk"].append(f)
    for f in baks:
        shutil.move(os.path.join(HERE, f), os.path.join(bakdst, f))
        moved["bak"].append(f)
    manifest = os.path.join(recycle, "_清理清单.txt")
    io.open(manifest, "w", encoding="utf-8").write(
        "日期 %s\n\n临时文件 → %s\n%s\n\n备份 → %s\n%s\n" % (
            day, recycle, "\n".join(moved["junk"]), bakdst, "\n".join(moved["bak"])))
    return moved, recycle, bakdst


def main():
    apply = "--apply" in sys.argv
    as_json = "--json" in sys.argv
    mods = _py_files()
    keep, junk = scan_temp()
    baks = scan_bak()
    pycache = 0
    pc = os.path.join(HERE, "__pycache__")
    if os.path.isdir(pc):
        for f in os.listdir(pc):
            try:
                pycache += os.path.getsize(os.path.join(pc, f))
            except OSError:
                pass
    bak_bytes = sum(os.path.getsize(os.path.join(HERE, f)) for f in baks)
    rep = {
        "modules": len(mods),
        "compile_bad": check_compile(mods),
        "dup_defs": check_dup_defs(mods),
        "non_utf8": check_encoding(mods),
        "temp_junk": len(junk),
        "temp_keep": len(keep),
        "bak_count": len(baks),
        "bak_mb": round(bak_bytes / 1048576.0, 1),
        "pycache_mb": round(pycache / 1048576.0, 1),
    }
    if apply:
        moved, recycle, bakdst = apply_cleanup(junk, baks)
        rep["moved_temp"] = len(moved["junk"])
        rep["moved_bak"] = len(moved["bak"])
        rep["to"] = {"temp": recycle, "bak": bakdst}
    if as_json:
        print(json.dumps(rep, ensure_ascii=False, indent=1))
        return 0 if not rep["compile_bad"] and not rep["dup_defs"] and not rep["non_utf8"] else 1
    print("模块 %d 个" % rep["modules"])
    print("编译失败：%s" % (rep["compile_bad"] or "无"))
    print("重复顶层函数：%s" % (rep["dup_defs"] or "无"))
    print("非 UTF-8：%s" % (rep["non_utf8"] or "无"))
    print("一次性临时文件 %d 个（保留回归/证据类 %d 个）" % (rep["temp_junk"], rep["temp_keep"]))
    print("备份 %d 个 / %.1f MB；pycache %.1f MB" % (rep["bak_count"], rep["bak_mb"], rep["pycache_mb"]))
    if apply:
        print("已挪走：临时 %d → %s；备份 %d → %s" % (rep["moved_temp"], rep["to"]["temp"], rep["moved_bak"], rep["to"]["bak"]))
    return 0 if not rep["compile_bad"] and not rep["dup_defs"] and not rep["non_utf8"] else 1


if __name__ == "__main__":
    sys.exit(main())
