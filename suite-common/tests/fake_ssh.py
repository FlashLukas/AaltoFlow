"""A stand-in for `ssh -D` in tests: a SOCKS 5 proxy on 127.0.0.1.

    python fake_ssh.py PORT [LOGFILE]        # every target asked for -> LOGFILE
    python fake_ssh.py --fail "Permission denied (publickey)."

Like the real one it answers "connected" BEFORE it has tried the target, and
just ends the connection when the target does not accept (probe_through
depends on that).
"""
import socket
import sys
import threading


def _pipe(a, b):
    try:
        while True:
            d = a.recv(65536)
            if not d:
                break
            b.sendall(d)
    except OSError:
        pass
    for s in (a, b):
        try:
            s.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass


def _handle(c, log):
    try:
        head = c.recv(2)
        if len(head) < 2:                        # somebody only looked (listening())
            c.close()
            return
        c.recv(head[1])
        c.sendall(b"\x05\x00")
        kind = c.recv(4)[3]
        host = (socket.inet_ntoa(c.recv(4)) if kind == 1 else
                c.recv(c.recv(1)[0]).decode("ascii"))
        port = int.from_bytes(c.recv(2), "big")
        if log:
            with open(log, "a", encoding="utf-8") as f:
                f.write(f"{host}:{port}\n")
        c.sendall(b"\x05\x00\x00\x01" + bytes(6))
        up = socket.create_connection((host, port), timeout=5)
        up.settimeout(None)
        threading.Thread(target=_pipe, args=(c, up), daemon=True).start()
        _pipe(up, c)
    except OSError:
        c.close()


def main():
    if sys.argv[1] == "--fail":
        print(sys.argv[2], file=sys.stderr)
        raise SystemExit(255)
    log = sys.argv[2] if len(sys.argv) > 2 else ""
    s = socket.socket()
    s.bind(("127.0.0.1", int(sys.argv[1])))
    s.listen()
    while True:
        c, _ = s.accept()
        threading.Thread(target=_handle, args=(c, log), daemon=True).start()


if __name__ == "__main__":
    main()
