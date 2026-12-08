"""本地鉴权.py —— 让本机所有访问 127.0.0.1:8811 的调用自动带上 Authorization: Bearer <token>。

为什么：2026-11-24 起反射服务支持 SPINE_AUTH=on（写接口 401），但本地调用方（脊髓统/手眼/序列/探针/筛图/面板）
有十几处自己拼 urllib Request，逐个改容易漏。这里在 import 时给 urllib.request.Request 打一个薄补丁：
URL 里含 :8811 且没显式给 Authorization 时，自动读 spine-token.txt 补上。

用法：入口脚本最前面一行  import 本地鉴权  # noqa（不需要其它改动）。
不开 on 时也完全无害：服务端 auto 不校验，多一个头而已。
"""
import os
import urllib.request as _ur

_DIR = os.path.dirname(os.path.abspath(__file__))
_TOKEN_FILES = (os.path.join(_DIR, "spine-token.txt"), os.path.join(_DIR, "服务token.txt"))


def token():
    for p in _TOKEN_FILES:
        try:
            with open(p, "r", encoding="utf-8") as f:
                t = f.read().strip()
            if t:
                return t
        except OSError:
            pass
    return ""


def _needs(url):
    return isinstance(url, str) and ":8811" in url


if not getattr(_ur.Request, "_token_patched", False):
    _orig_init = _ur.Request.__init__

    def _init(self, url, data=None, headers=None, *a, **kw):
        h = dict(headers or {})
        if _needs(url) and "Authorization" not in h:
            tk = token()
            if tk:
                h["Authorization"] = "Bearer " + tk
        _orig_init(self, url, data=data, headers=h, *a, **kw)

    _ur.Request.__init__ = _init
    _ur.Request._token_patched = True
