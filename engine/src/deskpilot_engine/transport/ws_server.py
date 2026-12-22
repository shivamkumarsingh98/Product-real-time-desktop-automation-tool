"""Zero-dependency RFC 6455 loopback WebSocket server for DeskPilot IPC."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import os
import struct
from collections.abc import Awaitable, Callable
from typing import Final

_WS_GUID: Final[str] = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_MAX_WS_FRAME: Final[int] = 16 * 1024 * 1024 + 64
_OP_TEXT: Final[int] = 0x1
_OP_BIN: Final[int] = 0x2
_OP_CLOSE: Final[int] = 0x8
_OP_PING: Final[int] = 0x9
_OP_PONG: Final[int] = 0xA


def _accept_key(client_key: str) -> str:
    digest = hashlib.sha1((client_key.strip() + _WS_GUID).encode("ascii")).digest()
    return base64.b64encode(digest).decode("ascii")


def _xor_mask(data: bytes, mask: bytes) -> bytes:
    if not data:
        return data
    buf = bytearray(len(data))
    for i, b in enumerate(data):
        buf[i] = b ^ mask[i & 3]
    return bytes(buf)


def _encode_frame(opcode: int, payload: bytes, *, mask_client: bool = False) -> bytes:
    fin_op = 0x80 | opcode
    length = len(payload)
    mask_bit = 0x80 if mask_client else 0x00
    if length < 126:
        header = struct.pack("!BB", fin_op, mask_bit | length)
    elif length <= 0xFFFF:
        header = struct.pack("!BBH", fin_op, mask_bit | 126, length)
    else:
        header = struct.pack("!BBQ", fin_op, mask_bit | 127, length)
    if mask_client:
        key = os.urandom(4)
        return header + key + _xor_mask(payload, key)
    return header + payload


async def _read_frame(reader: asyncio.StreamReader) -> tuple[int, bytes] | None:
    try:
        head = await reader.readexactly(2)
    except asyncio.IncompleteReadError:
        return None
    b0, b1 = head[0], head[1]
    opcode = b0 & 0x0F
    masked = bool(b1 & 0x80)
    length = b1 & 0x7F
    if length == 126:
        ext = await reader.readexactly(2)
        (length,) = struct.unpack("!H", ext)
    elif length == 127:
        ext = await reader.readexactly(8)
        (length,) = struct.unpack("!Q", ext)
    if length > _MAX_WS_FRAME:
        raise ValueError("WebSocket frame exceeds maximum allowed size")
    mask = await reader.readexactly(4) if masked else b""
    payload = await reader.readexactly(length) if length else b""
    if masked:
        payload = _xor_mask(payload, mask)
    return opcode, payload


class WebSocketPeer:
    """Thin bidirectional frame wrapper over an accepted or connected TCP stream."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, *, is_client: bool = False) -> None:
        self._reader = reader
        self._writer = writer
        self._is_client = is_client
        self._write_lock = asyncio.Lock()
        self.closed = False

    async def send_text(self, text: str) -> None:
        async with self._write_lock:
            self._writer.write(_encode_frame(_OP_TEXT, text.encode("utf-8"), mask_client=self._is_client))
            await self._writer.drain()

    async def send_bytes(self, data: bytes) -> None:
        async with self._write_lock:
            self._writer.write(_encode_frame(_OP_BIN, data, mask_client=self._is_client))
            await self._writer.drain()

    async def recv(self) -> tuple[str, str | bytes] | None:
        while True:
            frame = await _read_frame(self._reader)
            if frame is None:
                self.closed = True
                return None
            opcode, payload = frame
            if opcode == _OP_PING:
                async with self._write_lock:
                    self._writer.write(_encode_frame(_OP_PONG, payload, mask_client=self._is_client))
                    await self._writer.drain()
                continue
            if opcode == _OP_PONG:
                continue
            if opcode == _OP_CLOSE:
                self.closed = True
                return None
            if opcode == _OP_TEXT:
                return ("text", payload.decode("utf-8"))
            if opcode == _OP_BIN:
                return ("bytes", payload)

    async def close(self) -> None:
        if not self.closed:
            self.closed = True
            try:
                async with self._write_lock:
                    self._writer.write(_encode_frame(_OP_CLOSE, b"", mask_client=self._is_client))
                    await self._writer.drain()
            except Exception:
                pass
        if not self._writer.is_closing():
            self._writer.close()
        try:
            await self._writer.wait_closed()
        except Exception:
            pass


ConnectionHandler = Callable[[WebSocketPeer], Awaitable[None]]


async def start_ws_server(
    host: str,
    port: int,
    handler: ConnectionHandler,
    *,
    path: str = "/ws/session",
) -> tuple[asyncio.AbstractServer, int]:
    """Start a loopback-only RFC 6455 WebSocket server and return (server, bound_port)."""
    if host not in {"127.0.0.1", "::1", "localhost"}:
        raise ValueError("loopback-only server refuses non-loopback bind addresses")

    async def _close_writer(writer: asyncio.StreamWriter) -> None:
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass

    async def _on_tcp(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            raw_req = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=5.0)
        except Exception:
            await _close_writer(writer)
            return
        lines = raw_req.decode("latin-1").split("\r\n")
        if not lines:
            await _close_writer(writer)
            return
        req_parts = lines[0].split()
        if len(req_parts) < 2 or req_parts[0] != "GET" or req_parts[1] != path:
            writer.write(b"HTTP/1.1 404 Not Found\r\nConnection: close\r\n\r\n")
            await writer.drain()
            await _close_writer(writer)
            return
        headers: dict[str, str] = {}
        for line in lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip().lower()] = v.strip()
        key = headers.get("sec-websocket-key")
        if headers.get("upgrade", "").lower() != "websocket" or not key:
            writer.write(b"HTTP/1.1 400 Bad Request\r\nConnection: close\r\n\r\n")
            await writer.drain()
            await _close_writer(writer)
            return
        # Reject cross-site browser Origins to prevent Cross-Site WebSocket Hijacking (CSWSH).
        origin = headers.get("origin")
        if origin is not None and not origin.startswith(("http://127.0.0.1", "http://localhost", "https://127.0.0.1")):
            writer.write(b"HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\n")
            await writer.drain()
            await _close_writer(writer)
            return
        accept = _accept_key(key)
        resp = (
            "HTTP/1.1 101 Switching Protocols\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
        )
        writer.write(resp.encode("ascii"))
        await writer.drain()
        peer = WebSocketPeer(reader, writer, is_client=False)
        try:
            await handler(peer)
        finally:
            await peer.close()

    server = await asyncio.start_server(_on_tcp, host=host, port=port)
    bound_port = int(server.sockets[0].getsockname()[1])
    return server, bound_port


async def connect_ws_client(host: str, port: int, *, path: str = "/ws/session") -> WebSocketPeer:
    """Minimal loopback RFC 6455 client for integration tests and Python runtime."""
    reader, writer = await asyncio.open_connection(host, port)
    key = base64.b64encode(os.urandom(16)).decode("ascii")
    req = (
        f"GET {path} HTTP/1.1\r\n"
        f"Host: {host}:{port}\r\n"
        "Upgrade: websocket\r\n"
        "Connection: Upgrade\r\n"
        f"Sec-WebSocket-Key: {key}\r\n"
        "Sec-WebSocket-Version: 13\r\n\r\n"
    )
    writer.write(req.encode("ascii"))
    await writer.drain()
    raw_resp = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=5.0)
    header_text = raw_resp.decode("latin-1")
    if "101 Switching Protocols" not in header_text:
        writer.close()
        raise ConnectionError(f"WebSocket handshake rejected: {header_text.splitlines()[0]}")
    expected = _accept_key(key)
    if expected not in header_text:
        writer.close()
        raise ConnectionError("WebSocket Sec-WebSocket-Accept mismatch")
    return WebSocketPeer(reader, writer, is_client=True)
