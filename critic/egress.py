"""The box's only way out: an HTTP proxy on a Unix socket, outside the box, that lets through only the
run's allowed endpoints ("host:port", e.g. the model's API) and logs every attempt.

It speaks the two forms a client sends to an HTTP proxy: CONNECT host:port (HTTPS, then the bytes are
passed through unread) and a plain request with an absolute URL (HTTP, e.g. a model server on this
machine), which goes on with `Connection: close` so that every request is checked. Anything else, or
an endpoint not allowed, gets 403. Inside the box, forward.py joins a local port to this socket.

egress.jsonl, one line per attempt: {"utc", "target": "host:port", "allowed"}.
"""
from __future__ import annotations

import json
import re
import socket
import socketserver
import threading
from datetime import datetime, timezone
from pathlib import Path


def pipe(a: socket.socket, b: socket.socket) -> None:
    """Copy both ways until either side closes."""
    def one_way(src, dst):
        try:
            while data := src.recv(65536):
                dst.sendall(data)
        except OSError:
            pass
        for s in (src, dst):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
    t = threading.Thread(target=one_way, args=(b, a), daemon=True)
    t.start()
    one_way(a, b)
    t.join()


def serve(path: Path, allow: list[str], log: Path) -> socketserver.ThreadingUnixStreamServer:
    lock = threading.Lock()

    def record(target: str, allowed: bool) -> None:
        with lock, log.open("a") as f:
            f.write(json.dumps({"utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                                "target": target, "allowed": allowed}) + "\n")

    class Handler(socketserver.BaseRequestHandler):
        def handle(self):
            head = b""
            while b"\r\n\r\n" not in head and len(head) < 65536:
                data = self.request.recv(65536)
                if not data:
                    return
                head += data
            head, _, rest = head.partition(b"\r\n\r\n")
            first, *headers = head.decode("latin-1").split("\r\n")
            m = (re.fullmatch(r"CONNECT (\S+):(\d+) HTTP/1\.[01]", first)
                 or re.fullmatch(r"[A-Z]+ http://([^/:\s]+)(?::(\d+))?(/\S*)? HTTP/1\.[01]", first))
            if not m:
                record(first[:200], False)
                return self.refuse()
            target = f"{m.group(1)}:{m.group(2) or 80}"
            ok = target in allow
            record(target, ok)
            if not ok:
                return self.refuse()
            try:
                up = socket.create_connection((m.group(1), int(m.group(2) or 80)), timeout=30)
            except OSError:
                self.request.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
                return
            up.settimeout(None)
            with up:
                if first.startswith("CONNECT "):
                    self.request.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
                    up.sendall(rest)
                else:
                    method = first.split(" ")[0]
                    kept = [h for h in headers if not h.lower().startswith(("connection:", "proxy-connection:"))]
                    up.sendall("\r\n".join([f"{method} {m.group(3) or '/'} HTTP/1.1", *kept, "Connection: close"])
                               .encode("latin-1") + b"\r\n\r\n" + rest)
                pipe(self.request, up)

        def refuse(self):
            self.request.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")

    server = socketserver.ThreadingUnixStreamServer(str(path), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
