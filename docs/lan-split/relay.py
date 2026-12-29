#!/usr/bin/env python3
"""Tiny TCP relay: listen on LISTEN_HOST:LISTEN_PORT, forward to TARGET_HOST:TARGET_PORT."""
import socket
import threading
import sys


def pipe(src, dst, tag, log):
    try:
        while True:
            data = src.recv(65536)
            if not data:
                break
            dst.sendall(data)
    except OSError:
        pass
    finally:
        for s in (src, dst):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        log.write(f"closed {tag}\n")
        log.flush()


def handle(client, target, log):
    try:
        upstream = socket.create_connection(target, timeout=5)
    except OSError as exc:
        log.write(f"connect failed {target}: {exc}\n")
        log.flush()
        client.close()
        return
    log.write(f"accepted {client.getpeername()} -> {target}\n")
    log.flush()
    t1 = threading.Thread(target=pipe, args=(client, upstream, "c2u", log), daemon=True)
    t2 = threading.Thread(target=pipe, args=(upstream, client, "u2c", log), daemon=True)
    t1.start()
    t2.start()
    t1.join()
    t2.join()
    client.close()
    upstream.close()


def main():
    listen_host, listen_port = sys.argv[1], int(sys.argv[2])
    target_host, target_port = sys.argv[3], int(sys.argv[4])
    log_path = sys.argv[5] if len(sys.argv) > 5 else None
    log = open(log_path, "a", buffering=1) if log_path else None

    def log_write(msg):
        if log:
            log.write(msg + "\n")
            log.flush()
        else:
            print(msg, flush=True)

    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("0.0.0.0", listen_port))
    server.listen(64)
    log_write(f"listening {listen_host}:{listen_port} -> {target_host}:{target_port}")
    while True:
        client, _ = server.accept()
        threading.Thread(target=handle, args=(client, (target_host, target_port), log), daemon=True).start()


if __name__ == "__main__":
    main()