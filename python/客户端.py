"""客户端.py —— 8814 长连接客户端（Python）。常驻连接、逐行 JSON、断线重连、token 自动读文件。

为什么：以前每次操控脊髓都要起一个 python 进程（约 250ms 固定成本）。8814 是反射服务新增的
长连接通道，连上就保持，每个动词只花「一次调用」的时间，不再重复付进程启动费。

用法（当模块）：
    from 客户端 import Client
    c = Client(owner="daemon")                    # owner 默认 client
    c.ping()                                       # -> {"ok":true,"pong":1,...}
    c.call("click", ["--handle","H1.xxx","--dry"]) # args 可为 list / str / dict
    c.ops([{"do":"status"},{"do":"click","window":"计算器","name":"7","dry":True}])

CLI 演示（python 客户端.py <命令>）：
    python 客户端.py ping
    python 客户端.py click -- --handle H1.xxx --dry
    python 客户端.py ops '[{"do":"status"},{"do":"click","window":"计算器","name":"7","dry":true}]'
    python 客户端.py status                  # 任意动词：动词后所有参数原样传

环境变量：SPINE_OWNER（owner）、SPINE_JSONLINE_HOST / SPINE_JSONLINE_PORT（默认 127.0.0.1:8814）。
"""
import json
import os
import socket
import sys
import threading
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
_TOKEN_FILES = (os.path.join(_HERE, "spine-token.txt"), os.path.join(_HERE, "服务token.txt"))
HOST = os.environ.get("SPINE_JSONLINE_HOST", "127.0.0.1")
PORT = int(os.environ.get("SPINE_JSONLINE_PORT", "8814"))
_BUF_MAX = 8 * 1024 * 1024


def read_token():
    """读 spine-token.txt（服务每次重启会换，这里每次都现读，保证拿到最新）"""
    for p in _TOKEN_FILES:
        try:
            with open(p, "r", encoding="utf-8") as f:
                t = f.read().strip()
            if t:
                return t
        except OSError:
            pass
    return ""


class Client:
    def __init__(self, owner="client", host=HOST, port=PORT, token=None):
        self.owner = owner
        self.host = host
        self.port = port
        self._token = token if token is not None else read_token()
        self._sock = None
        self._buf = b""
        self._lock = threading.Lock()
        self._closed = False

    def _connect(self):
        s = socket.create_connection((self.host, self.port), timeout=10)
        s.settimeout(600)
        return s

    def _readline(self):
        while True:
            i = self._buf.find(b"\n")
            if i >= 0:
                line, self._buf = self._buf[:i], self._buf[i + 1:]
                return line
            chunk = self._sock.recv(65536)
            if not chunk:
                return None
            self._buf += chunk
            if len(self._buf) > _BUF_MAX:
                raise ConnectionError("响应行超长（服务端异常）")

    def _close_sock(self):
        try:
            if self._sock:
                self._sock.close()
        except Exception:
            pass
        self._sock = None
        self._buf = b""

    def _send_recv(self, req):
        """发一行、收一行。断线自动重连（指数退避，上限 8s）。token 每次现读，轮换后自动跟上。"""
        wait = 0.5
        while True:
            try:
                if self._sock is None:
                    self._sock = self._connect()
                req["token"] = read_token() or self._token   # 每次现读：token 轮换后下一条就带上新的
                self._sock.sendall((json.dumps(req, ensure_ascii=False) + "\n").encode("utf-8"))
                line = self._readline()
                if line is None:
                    raise ConnectionError("连接被服务端关闭")
                return json.loads(line.decode("utf-8", "replace"))
            except json.JSONDecodeError:
                self._close_sock()
                if self._closed:
                    raise
            except (OSError, ConnectionError, socket.timeout) as e:
                self._close_sock()
                if self._closed:
                    raise
                time.sleep(wait)
                wait = min(wait * 2, 8.0)

    def _req(self, **kw):
        req = {"owner": self.owner}
        req.update(kw)
        return self._send_recv(req)

    def ping(self):
        return self._req(ping=1)

    def call(self, verb, args=None):
        return self._req(verb=verb, args=[] if args is None else args)

    def ops(self, steps):
        return self._req(ops=steps)

    def close(self):
        self._closed = True
        self._close_sock()


def _main():
    argv = sys.argv[1:]
    if not argv:
        print(__doc__)
        return 2
    cmd = argv[0]
    c = Client(owner=os.environ.get("SPINE_OWNER", "client-cli"))
    try:
        if cmd == "ping":
            r = c.ping()
        elif cmd == "ops":
            spec = argv[1] if len(argv) > 1 else ""
            if spec.lower().endswith(".json") and os.path.exists(spec):
                with open(spec, encoding="utf-8") as f:
                    spec = f.read()
            try:
                steps = json.loads(spec)
            except Exception as e:
                print(json.dumps({"ok": False, "why": "ops JSON 解析失败：%s" % str(e)[:120]}, ensure_ascii=False))
                return 2
            if isinstance(steps, dict):
                steps = steps.get("ops", steps)
            r = c.ops(steps)
        else:
            rest = argv[1:]
            if rest and rest[0] == "--":
                rest = rest[1:]     # 允许 `client.py click -- --handle ...` 与 `client.py click --handle ...` 两种写法
            r = c.call(cmd, rest)
        print(json.dumps(r, ensure_ascii=False))
        return 0 if r.get("ok") else 1
    finally:
        c.close()


if __name__ == "__main__":
    raise SystemExit(_main())
