"""Inside the box: forward.py <agent command...>

Joins 127.0.0.1:3128 in the box's own network (which has nothing else) to the egress proxy's socket at
/run/egress.sock, in a background process, then becomes the agent command. The harness points
HTTP_PROXY and HTTPS_PROXY at 127.0.0.1:3128, so the agent's requests reach egress.py, which allows
only the run's endpoints. Runs on the box's /usr/bin/python3 (3.9).
"""
import os
import socket
import sys
import threading

PORT, SOCK = 3128, "/run/egress.sock"


def pipe(a, b):
    def one_way(src, dst):
        try:
            while True:
                data = src.recv(65536)
                if not data:
                    break
                dst.sendall(data)
        except OSError:
            pass
        for s in (src, dst):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
    threading.Thread(target=one_way, args=(b, a), daemon=True).start()
    one_way(a, b)


def serve(listener):
    while True:
        conn, _ = listener.accept()
        up = socket.socket(socket.AF_UNIX)
        try:
            up.connect(SOCK)
        except OSError:
            conn.close()
            continue
        threading.Thread(target=pipe, args=(conn, up), daemon=True).start()


def main():
    listener = socket.create_server(("127.0.0.1", PORT))
    if os.fork() == 0:          # the forwarder; it ends with the box
        os.setsid()
        serve(listener)
    listener.close()
    os.execvp(sys.argv[1], sys.argv[1:])


if __name__ == "__main__":
    main()
