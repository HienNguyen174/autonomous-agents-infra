#!/usr/bin/env python3
"""Local CONNECT proxy bridging Docker's network to the WSL host."""

from __future__ import annotations

import argparse
import ipaddress
import os
import select
import socket
import socketserver
import threading
from urllib.parse import urlsplit


UNIX_PATH = "/tmp/autonomous-agents-egress.sock"
TCP_HOST = "172.20.0.1"
TCP_PORT = 8899


def relay(left: socket.socket, right: socket.socket) -> None:
    sockets = [left, right]
    while True:
        readable, _, exceptional = select.select(sockets, [], sockets, 60)
        if exceptional or not readable:
            return
        for source in readable:
            target = right if source is left else left
            data = source.recv(65536)
            if not data:
                return
            target.sendall(data)


def read_request(client: socket.socket) -> bytes:
    data = bytearray()
    while b"\r\n\r\n" not in data and len(data) < 65536:
        chunk = client.recv(4096)
        if not chunk:
            break
        data.extend(chunk)
    return bytes(data)


def connect_public(host: str, port: int) -> socket.socket:
    if not 1 <= port <= 65535:
        raise ValueError("Invalid destination port")
    addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    for family, socktype, proto, _, address in addresses:
        ip = ipaddress.ip_address(address[0])
        if not ip.is_global:
            continue
        try:
            upstream = socket.socket(family, socktype, proto)
            upstream.settimeout(30)
            upstream.connect(address)
            return upstream
        except OSError:
            continue
    raise OSError("Destination has no reachable public address")


class UnixConnectProxy(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        request = read_request(self.request)
        if not request:
            return
        first_line = request.split(b"\r\n", 1)[0].decode("ascii", errors="replace")
        method, target, _ = (first_line.split(" ", 2) + ["", "", ""])[:3]
        try:
            if method == "CONNECT":
                host, port_text = target.rsplit(":", 1)
                port = int(port_text)
                upstream = connect_public(host, port)
                self.request.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            else:
                parsed = urlsplit(target)
                if not parsed.hostname:
                    raise ValueError("HTTP proxy target has no host")
                port = parsed.port or (443 if parsed.scheme == "https" else 80)
                upstream = connect_public(parsed.hostname, port)
                path = parsed.path or "/"
                if parsed.query:
                    path += f"?{parsed.query}"
                lines = request.split(b"\r\n")
                lines[0] = f"{method} {path} HTTP/1.1".encode()
                self.request.sendall(b"\r\n".join(lines))
            upstream.settimeout(None)
            relay(self.request, upstream)
        except Exception:
            try:
                self.request.sendall(
                    b"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\n\r\n"
                )
            except OSError:
                pass
        finally:
            if "upstream" in locals():
                upstream.close()


class ThreadingUnixServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


class BridgeHandler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        upstream = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            upstream.settimeout(10)
            upstream.connect(UNIX_PATH)
            upstream.settimeout(None)
            relay(self.request, upstream)
        finally:
            upstream.close()


class ThreadingTCPServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = True
    daemon_threads = True


def run_public() -> None:
    try:
        os.unlink(UNIX_PATH)
    except FileNotFoundError:
        pass
    with ThreadingUnixServer(UNIX_PATH, UnixConnectProxy) as server:
        os.chmod(UNIX_PATH, 0o600)
        server.serve_forever()


def run_bridge() -> None:
    with ThreadingTCPServer((TCP_HOST, TCP_PORT), BridgeHandler) as server:
        server.serve_forever()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("public", "bridge"))
    run_public() if parser.parse_args().mode == "public" else run_bridge()
