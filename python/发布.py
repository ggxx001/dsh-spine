# -*- coding: utf-8 -*-
"""脊髓版本状态块：一处改，三处自动同步。

起因（她 2026-11-23 23:4x）：「脊髓可以自动记录更新吗，不用手动再告诉其他会话」。
DSH 的会话开工时只有两个地方一定会被读到：工作区 AGENTS.md（系统提示注入）
和 skill 目录的 description（只读描述、改它会让所有会话缓存失效，故不动）。
所以：VERSION + 变更日志最新一条 → 生成一个 3 行状态块 → 写进
  AGENTS.md（所有会话开工可见）
  .agents/skills/spine/SKILL.md（读我时第一眼）
  交接/脊髓-一句话上手.md
另外 --check 供看门巡检：块里的版本与 VERSION 不一致就报警，
这样即使我忘了发布，也不会出现「文档说旧版本、代码是新版本」。

用法：
  python 发布.py --check        # 一致 exit 0，缺块/过期 exit 1（看门用这个）
  python 发布.py --apply        # 重写三处状态块（每个文件每天备份一次）
  python 发布.py --bump 说明    # 升 VERSION（末位+1）+ 追加变更日志小节 + apply
"""
import os
import re
import sys
import json
import time
import shutil

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
VERSION_FILE = os.path.join(HERE, "VERSION")
CHANGELOG = os.path.join(ROOT, "交接", "脊髓-变更日志.md")
MODEL = os.path.join(HERE, "动作模型.json")   # 2026-11-23.7：动作模型里的 version 必须跟 VERSION 走，否则验收 A2 红
TARGETS = [
    os.path.join(ROOT, "AGENTS.md"),
    os.path.join(ROOT, ".agents", "skills", "spine", "SKILL.md"),
    os.path.join(ROOT, "交接", "脊髓-一句话上手.md"),
]
START = "<!-- spine-status:start -->"
END = "<!-- spine-status:end -->"


def _read(p):
    with open(p, "r", encoding="utf-8") as f:
        return f.read()


def _write(p, s):
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(s)
    os.replace(tmp, p)


def version():
    return _read(VERSION_FILE).strip()


def latest_entry():
    """变更日志里最后一个小节标题 + 日期，取不到就返回空。"""
    try:
        txt = _read(CHANGELOG)
    except Exception:
        return "", ""
    heads = re.findall(r"^##\s+(.+)$", txt, re.M)
    if not heads:
        return "", ""
    h = heads[-1].strip()
    m = re.match(r"^(\d{4}-\d{2}-\d{2})", h)
    return h, (m.group(1) if m else "")


def block():
    v = version()
    head, date = latest_entry()
    # 标题里「2026-11-23.5（2026-11-23 22:3x–23:3x）动作模型…」→ 只留版本号后的说明部分
    short = re.sub(r"^\S+\s*（[^）]*）\s*", "", head) or head
    short = short[:60]
    line2 = "最近：%s%s" % (short, ("（%s）" % date) if date else "")
    return "\n".join([
        START,
        "脊髓 v%s ｜ %s" % (v, line2),
        "速查：交接\\脊髓-一句话上手.md ｜ 动作模型：交接\\脊髓-动作模型-20261123.md ｜ 变更：交接\\脊髓-变更日志.md",
        END,
    ])


def apply_block(path):
    blk = block()
    txt = _read(path)
    if START in txt and END in txt:
        new = re.sub(re.escape(START) + r".*?" + re.escape(END), blk, txt, flags=re.S)
    else:
        sep = "" if txt.endswith("\n\n") else ("\n" if txt.endswith("\n") else "\n\n")
        new = txt + sep + blk + "\n"
    changed = new != txt
    if changed:
        bak = "%s.bak-before-spine-status-%s" % (path, time.strftime("%Y%m%d"))
        if not os.path.exists(bak):
            shutil.copy2(path, bak)
        _write(path, new)
    return changed


def sync_model():
    """只改 动作模型.json 的第一处 "version" 行，不重排整个文件。"""
    if not os.path.exists(MODEL):
        return False
    txt = _read(MODEL)
    new, n = re.subn(r'("version"\s*:\s*")[^"]*(")', lambda m: m.group(1) + version() + m.group(2), txt, count=1)
    if not n or new == txt:
        return False
    bak = "%s.bak-before-spine-status-%s" % (MODEL, time.strftime("%Y%m%d"))
    if not os.path.exists(bak):
        shutil.copy2(MODEL, bak)
    _write(MODEL, new)
    return True


def check():
    bad = []
    if os.path.exists(MODEL):
        m = re.search(r'"version"\s*:\s*"([^"]*)"', _read(MODEL))
        if not m or m.group(1) != version():
            bad.append("动作模型.json 的 version 不是 v%s" % version())
    blk = block()
    v = version()
    for p in TARGETS:
        if not os.path.exists(p):
            bad.append("%s 不存在" % os.path.relpath(p, ROOT))
            continue
        txt = _read(p)
        m = re.search(re.escape(START) + r".*?" + re.escape(END), txt, flags=re.S)
        if not m:
            bad.append("%s 缺状态块" % os.path.relpath(p, ROOT))
        elif ("v" + v) not in m.group(0):
            bad.append("%s 状态块是旧版本" % os.path.relpath(p, ROOT))
        elif m.group(0).strip() != blk.strip():
            bad.append("%s 状态块内容过期（说明没重新发布）" % os.path.relpath(p, ROOT))
    return bad


def bump(note):
    v = version()
    parts = v.split(".")
    try:
        parts[-1] = str(int(parts[-1]) + 1)
    except Exception:
        parts.append("1")
    nv = ".".join(parts)
    _write(VERSION_FILE, nv)
    head = "## %s（%s）%s" % (nv, time.strftime("%Y-%m-%d %H:%M"), note.strip())
    body = "\n\n" + head + "\n\n- %s\n" % (note.strip() or "（未写说明）")
    with open(CHANGELOG, "a", encoding="utf-8", newline="\n") as f:
        f.write(body)
    return nv


def main():
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    if args[0] == "--check":
        bad = check()
        if bad:
            print("脊髓状态块过期：\n  " + "\n  ".join(bad))
            print("修：python 工具\\界面反射\\发布.py --apply")
            return 1
        print("脊髓状态块一致：v%s → %d 处" % (version(), len(TARGETS)))
        return 0
    if args[0] == "--apply":
        print(("已同步 " if sync_model() else "无变化 ") + os.path.relpath(MODEL, ROOT))
        for p in TARGETS:
            print(("已更新 " if apply_block(p) else "无变化 ") + os.path.relpath(p, ROOT))
        print(block().splitlines()[1])
        return 0
    if args[0] == "--bump":
        note = " ".join(args[1:])
        nv = bump(note)
        sync_model()          # 升版也要同步动作模型 version，不然验收 A2 立刻红（11-23 栽过一次）
        for p in TARGETS:
            apply_block(p)
        print("VERSION → %s；三处状态块已同步" % nv)
        return 0
    print("未知参数：%s（用 --check / --apply / --bump 说明）" % args[0])
    return 2


if __name__ == "__main__":
    sys.exit(main())
