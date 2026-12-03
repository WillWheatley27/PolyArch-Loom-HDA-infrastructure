#!/usr/bin/env python3
"""Submit a design to the Critic.  submit.py <block> <top module> <rtl.sv> [more.sv ...]

Sends the files to the Critic service named by HDA_CRITIC_SOCKET and prints its JSON answer.
"""
import json
import os
import socket
import sys
from pathlib import Path


def main() -> None:
    if len(sys.argv) < 4:
        sys.exit(__doc__)
    block, top, *rtl = sys.argv[1:]
    req = {"block": block, "top": top, "files": {Path(p).name: Path(p).read_text() for p in rtl}}
    try:
        with socket.socket(socket.AF_UNIX) as s:
            s.connect(os.environ["HDA_CRITIC_SOCKET"])
            s.sendall(json.dumps(req).encode() + b"\n")
            print(s.makefile().readline(), end="")
    except (KeyError, OSError) as e:
        sys.exit(f"submit: cannot reach the Critic service ({e!r})")


if __name__ == "__main__":
    main()
