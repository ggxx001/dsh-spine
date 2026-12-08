# -*- coding: utf-8 -*-
"""桌面项.py —— 直接问桌面 ListView 要「有哪些图标、名字叫什么、格子在哪」。

为什么要它：桌面图标挂在 UIA 的桌面根下（clientside provider），FromHandle(Progman) 看不到；
走桌面根 BFS 每节点约 7s（实测 60s 才扫 8 个）。而桌面 ListView 自己就有全部 item：
LVM_GETITEMCOUNT / LVM_GETITEMTEXTW / LVM_GETITEMRECT，毫秒级，且不要求桌面可见、不用 UIA。

实测（2026-11-27，Medium IL）：137 项、133 项有名字、读全部名字+矩形约 40ms。
坐标系：返回的是屏幕物理像素（ListView 原点在 (0,0)，与 脊髓统.py 的 per-monitor 感知一致）。
注意：rect 是**格子**（114×85），不是图标字形本身（约 44×44）；单点落在格子里 Explorer 就认为点到该项。

用法：
  python 桌面项.py list [--limit 200]
  python 桌面项.py find --name 此电脑
  python 桌面项.py count
"""
import ctypes
import ctypes.wintypes as w
import json
import struct
import sys

LVM_GETITEMCOUNT = 0x1004
LVM_GETITEMRECT = 0x100E      # LVIR_ICON = 0
LVM_GETITEMPOSITION = 0x1010
LVM_GETITEMTEXTW = 0x1073

PROC = 0x0008 | 0x0010 | 0x0020 | 0x0400      # VM_OPERATION | VM_READ | VM_WRITE | QUERY_INFORMATION
MEM_COMMIT_RESERVE = 0x3000
PAGE_READWRITE = 0x04
MEM_RELEASE = 0x8000

u = ctypes.windll.user32
k = ctypes.windll.kernel32
u.SendMessageW.restype = ctypes.c_ssize_t


class LVITEMW(ctypes.Structure):
    _fields_ = [("mask", w.UINT), ("iItem", ctypes.c_int), ("iSubItem", ctypes.c_int),
                ("state", w.UINT), ("stateMask", w.UINT), ("pszText", ctypes.c_void_p),
                ("cchTextMax", ctypes.c_int), ("iImage", ctypes.c_int)]


def _lv():
    prog = u.FindWindowW("Progman", None)
    if not prog:
        return 0
    defv = u.FindWindowExW(prog, 0, "SHELLDLL_DefView", None)
    if not defv:
        return 0
    return u.FindWindowExW(defv, 0, "SysListView32", "FolderView") or 0


def count():
    lv = _lv()
    return int(u.SendMessageW(lv, LVM_GETITEMCOUNT, 0, 0)) if lv else 0


def enumerate(limit=400, with_names=True):
    """返回 [{i, name, rect:[l,t,w,h], icon:[x,y]}]；rect 是格子，icon 是 LVM 给的图标锚点（listview 坐标=屏幕）"""
    lv = _lv()
    if not lv:
        return [], {"ok": False, "why": "找不到桌面 ListView（Progman/DefView/SysListView32）"}
    pid = w.DWORD()
    u.GetWindowThreadProcessId(lv, ctypes.byref(pid))
    hp = k.OpenProcess(PROC, False, pid.value)
    if not hp:
        return [], {"ok": False, "why": "OpenProcess 失败 err=%d（完整性级别/权限）" % k.GetLastError()}
    mem = k.VirtualAllocEx(hp, None, 8192, MEM_COMMIT_RESERVE, PAGE_READWRITE)
    if not mem:
        k.CloseHandle(hp)
        return [], {"ok": False, "why": "VirtualAllocEx 失败 err=%d" % k.GetLastError()}

    def rd(addr, size):
        buf = ctypes.create_string_buffer(size)
        got = ctypes.c_size_t()
        k.ReadProcessMemory(hp, ctypes.c_void_p(addr), buf, size, ctypes.byref(got))
        return buf.raw[:got.value]

    def wr(addr, data):
        got = ctypes.c_size_t()
        k.WriteProcessMemory(hp, ctypes.c_void_p(addr), data, len(data), ctypes.byref(got))
        return got.value

    n = int(u.SendMessageW(lv, LVM_GETITEMCOUNT, 0, 0))
    out = []
    try:
        for i in range(min(n, limit)):
            name = ""
            if with_names:
                li = LVITEMW()
                li.mask = 1                 # LVIF_TEXT
                li.iItem = i
                li.pszText = mem + 1024
                li.cchTextMax = 120
                wr(mem, bytes(li))
                u.SendMessageW(lv, LVM_GETITEMTEXTW, i, mem)
                name = rd(mem + 1024, 240).decode("utf-16-le", "ignore").split("\x00")[0]
            wr(mem + 2048, struct.pack("<iiii", 0, 0, 0, 0))
            if not u.SendMessageW(lv, LVM_GETITEMRECT, i, mem + 2048):
                continue
            l, t, r, b = struct.unpack("<iiii", rd(mem + 2048, 16))
            wr(mem + 2048, struct.pack("<ii", 0, 0))
            u.SendMessageW(lv, LVM_GETITEMPOSITION, i, mem + 2048)
            ix, iy = struct.unpack("<ii", rd(mem + 2048, 8))
            out.append({"i": i, "name": name, "rect": [l, t, r - l, b - t], "icon": [ix, iy]})
    finally:
        k.VirtualFreeEx(hp, mem, 0, MEM_RELEASE)
        k.CloseHandle(hp)
    return out, {"ok": True, "count": n, "named": sum(1 for x in out if x["name"])}


def find(name, exact=True):
    """按名字找图标；返 {ok, name, rect, icon, i, how}。rect 是格子（屏幕物理像素）。"""
    its, diag = enumerate(limit=400)
    if not diag.get("ok"):
        return {"ok": False, "why": diag.get("why")}
    hits = [x for x in its if (x["name"] == name if exact else name.lower() in x["name"].lower())]
    if not hits:
        near = [x["name"] for x in its if name.lower()[:2] in x["name"].lower()][:5]
        return {"ok": False, "why": "桌面没有叫「%s」的图标" % name, "near": near, "n": len(its)}
    if len(hits) > 1 and exact:
        return {"ok": False, "why": "桌面有 %d 个同名「%s」" % (len(hits), name),
                "rects": [x["rect"] for x in hits]}
    h = hits[0]
    l, t, ww, hh = h["rect"]
    return {"ok": True, "name": h["name"], "i": h["i"], "rect": h["rect"],
            "center": [l + ww // 2, t + hh // 2], "icon": h["icon"], "how": "desktop-lvm"}



LVM_HITTEST = 0x1012


def hit_test(x, y):
    """这个屏幕点落在哪个桌面图标上？返回 {ok, name, i} 或 {ok: False}。
    用的是 LVM_HITTEST（shell 自己的命中判定），比自己拿格子矩形算更权威。"""
    lv = _lv()
    if not lv:
        return {"ok": False, "why": "找不到桌面 ListView"}
    pid = w.DWORD()
    u.GetWindowThreadProcessId(lv, ctypes.byref(pid))
    hp = k.OpenProcess(PROC, False, pid.value)
    if not hp:
        return {"ok": False, "why": "OpenProcess 失败 err=%d" % k.GetLastError()}
    mem = k.VirtualAllocEx(hp, None, 32, MEM_COMMIT_RESERVE, PAGE_READWRITE)
    try:
        pt = struct.pack("<ii", int(x), int(y))
        got = ctypes.c_size_t()
        k.WriteProcessMemory(hp, ctypes.c_void_p(mem), pt, len(pt), ctypes.byref(got))
        r = int(u.SendMessageW(lv, LVM_HITTEST, -1, mem))
        if r < 0:
            return {"ok": False, "why": "这一点不在任何图标上"}
        its, _ = enumerate(limit=400)
        for it in its:
            if it["i"] == r:
                return {"ok": True, "i": r, "name": it["name"], "rect": it["rect"]}
        return {"ok": True, "i": r, "name": "", "why": "命中索引 %d 但没读到名字" % r}
    finally:
        k.VirtualFreeEx(hp, mem, 0, MEM_RELEASE)
        k.CloseHandle(hp)

def main():
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    cmd = args[0]
    if cmd == "count":
        print(json.dumps({"count": count()}, ensure_ascii=False))
        return 0
    if cmd == "list":
        limit = 200
        if "--limit" in args:
            limit = int(args[args.index("--limit") + 1])
        its, diag = enumerate(limit=limit)
        print(json.dumps({"ok": diag.get("ok"), "count": diag.get("count"), "named": diag.get("named"),
                          "items": its}, ensure_ascii=False))
        return 0 if diag.get("ok") else 1
    if cmd == "find":
        if "--name" not in args:
            print(json.dumps({"ok": False, "why": "缺 --name"}, ensure_ascii=False))
            return 2
        nm = args[args.index("--name") + 1]
        r = find(nm, exact=("--contains" not in args))
        print(json.dumps(r, ensure_ascii=False))
        return 0 if r.get("ok") else 1
    print(json.dumps({"ok": False, "why": "未知子命令 " + cmd}, ensure_ascii=False))
    return 2


if __name__ == "__main__":
    sys.exit(main())