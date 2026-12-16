"""The game hand's messages between the harness and the policy process, over a Unix socket (stdlib only).

A message is a 4-byte big-endian length, a JSON header of that length, then `header["bytes"]` bytes of payload.
Requests (the harness -> the policy process), each answered by one message:
    {"op":"hello"}                              -> {"ok":true, "model", "device", "dtype", "hz", "instruction", "pid"}
    {"op":"reset","instruction":null}           -> {"ok":true}            a new episode (the KV cache is cleared)
    {"op":"step","bytes":110592} + 192x192x3 RGB -> {"ok":true, "keys", "buttons", "dx", "dy", "indices", "ms"}
    {"op":"bench","steps":300}                  -> {"ok":true, "steps", "median_ms", "p95_ms", "p99_ms", "max_ms"}
Errors come back as {"ok":false,"error":"..."}.
"""

from __future__ import annotations

import json
import socket
import struct

LENGTH = struct.Struct(">I")
MAX_HEADER = 1 << 20
MAX_PAYLOAD = 1 << 24


class ProtocolError(RuntimeError):
    pass


def send(sock: socket.socket, header: dict, payload: bytes | memoryview = b"") -> None:
    body = dict(header)
    if payload:
        body["bytes"] = len(payload)
    raw = json.dumps(body, separators=(",", ":")).encode()
    sock.sendall(LENGTH.pack(len(raw)) + raw)
    if payload:
        sock.sendall(payload)


def _exact(sock: socket.socket, size: int) -> bytes:
    buffer = bytearray(size)
    view = memoryview(buffer)
    got = 0
    while got < size:
        n = sock.recv_into(view[got:], size - got)
        if n == 0:
            raise EOFError("the other side closed the connection")
        got += n
    return bytes(buffer)


def recv(sock: socket.socket) -> tuple[dict, bytes]:
    (length,) = LENGTH.unpack(_exact(sock, LENGTH.size))
    if length > MAX_HEADER:
        raise ProtocolError(f"a header of {length} bytes")
    header = json.loads(_exact(sock, length))
    if not isinstance(header, dict):
        raise ProtocolError("the header is not a JSON object")
    size = int(header.get("bytes", 0) or 0)
    if size < 0 or size > MAX_PAYLOAD:
        raise ProtocolError(f"a payload of {size} bytes")
    return header, _exact(sock, size) if size else b""


def request(sock: socket.socket, header: dict, payload: bytes | memoryview = b"") -> dict:
    """Send one request and return its answer's header; raises on {"ok": false}."""
    send(sock, header, payload)
    answer, _ = recv(sock)
    if not answer.get("ok", False):
        raise ProtocolError(str(answer.get("error") or answer))
    return answer
