"""IPv4 DNS and a short-lived ShadowCam CONNECT relay for the direct route."""
import asyncio
from concurrent.futures import Future
from contextlib import contextmanager
import ipaddress
import json
import os
from pathlib import Path
import secrets
import socket
import struct
import subprocess
import threading
import time

from .download_network import DirectUnavailable


_HOST = "pds.shadowcam.im-ldi.com"
_CONNECT = {f"CONNECT {_HOST}:443 HTTP/{v}".encode() for v in ("1.0", "1.1")}
_MAX_TUNNELS = 8  # Six aria2 segments plus room for connections being replaced.
_CACHE = {}
_LOCK = threading.Lock()


def _source(device):
    if not device or "/" in device or not (Path("/sys/class/net") / device / "device").exists():
        raise DirectUnavailable("直连需要可用的物理 Wi-Fi 或有线网卡。")
    try:
        rows = json.loads(subprocess.check_output(
            ["ip", "-j", "-4", "addr", "show", "dev", device, "scope", "global"],
            stderr=subprocess.DEVNULL, timeout=2))
        return next(str(ipaddress.IPv4Address(a["local"])) for row in rows
                    for a in row["addr_info"] if a["family"] == "inet")
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, StopIteration) as exc:
        raise DirectUnavailable("直连网卡没有可用的 IPv4 地址，请检查 Wi-Fi 或有线网络。") from exc


def bound_socket(device, kind=socket.SOCK_STREAM, *, source=None):
    source = source or _source(device)
    sock = None
    try:
        sock = socket.socket(socket.AF_INET, kind)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, os.fsencode(device) + b"\0")
        sock.bind((source, 0))
        return sock
    except OSError as exc:
        if sock is not None:
            sock.close()
        raise DirectUnavailable("无法绑定直连网卡，请检查网络权限或选择「跟随系统」。") from exc


def _servers(device):
    # Query NetworkManager for this link only, never the system/VPN DNS stub.
    try:
        lines = subprocess.check_output(
            ["nmcli", "-g", "IP4.DNS", "device", "show", device], text=True,
            stderr=subprocess.DEVNULL, timeout=2).splitlines()
    except (OSError, subprocess.SubprocessError):
        lines = []
    servers = []
    for line in lines:
        try:
            ip = ipaddress.IPv4Address(line.strip())
        except ValueError:
            continue
        if not (ip.is_unspecified or ip.is_loopback or ip.is_multicast or ip.is_reserved):
            servers.append(str(ip))
    return dict.fromkeys([*servers[:2], "223.5.5.5", "1.1.1.1"])


def _name(data, pos):
    """Read one possibly compressed DNS name. Pointers must go backwards."""
    labels, end = [], None
    limit = pos
    while data[pos]:
        n = data[pos]
        if n >= 192:
            pointer = (n & 63) * 256 + data[pos + 1]
            if pointer >= limit:
                raise ValueError
            end = end or pos + 2
            pos = limit = pointer
        elif n > 63:
            raise ValueError
        else:
            labels.append(data[pos + 1:pos + 1 + n].lower())
            pos += 1 + n
    return tuple(labels), end or pos + 1


def _answers(packet, query, labels):
    ident, flags, questions, count, _, _ = struct.unpack_from("!6H", packet)
    # Require an untruncated standard response with NOERROR and the original question.
    if (ident != int.from_bytes(query[:2], "big") or flags & 0xFA0F != 0x8000 or
            questions != 1 or packet[12:len(query)] != query[12:]):
        raise ValueError
    pos = len(query)
    aliases, records = {}, {}
    ttl = 300
    for _ in range(count):
        owner, pos = _name(packet, pos)
        kind, cls, lifetime, size = struct.unpack_from("!HHIH", packet, pos)
        pos += 10
        if pos + size > len(packet):
            raise ValueError
        if cls == 1 and kind == 5:  # CNAME
            target, end = _name(packet, pos)
            if end != pos + size:
                raise ValueError
            aliases[owner] = target
        elif cls == 1 and kind == 1:  # A
            ip = ipaddress.IPv4Address(packet[pos:pos + size])
            if not ip.is_global or ip.is_multicast:
                raise ValueError
            records.setdefault(owner, []).append(str(ip))
        ttl = min(ttl, lifetime)
        pos += size
    while labels in aliases:
        if labels in records:
            raise ValueError
        labels = aliases.pop(labels)
    if labels not in records:
        raise ValueError
    return tuple(dict.fromkeys(records[labels])), ttl


def resolve(device: str, host: str) -> list[str]:
    """Use only device-bound DNS. Share the address order for concurrent files."""
    try:
        labels = tuple(host.lower().removesuffix(".").encode("idna").split(b"."))
        if not all(labels) or sum(map(len, labels)) + len(labels) > 254:
            raise ValueError
    except (ValueError, AttributeError) as exc:
        raise DirectUnavailable("直连归档域名无效。") from exc
    source = _source(device)
    key = (device, source, labels)
    with _LOCK:
        now = time.monotonic()
        for k in list(_CACHE):
            if _CACHE[k][0] <= now:
                del _CACHE[k]
        if key in _CACHE:
            return list(_CACHE[key][1])
        question = b"".join(bytes([len(s)]) + s for s in labels) + struct.pack("!BHH", 0, 1, 1)
        for server in _servers(device):
            query = struct.pack("!6H", secrets.randbelow(65536), 256, 1, 0, 0, 0) + question
            with bound_socket(device, socket.SOCK_DGRAM, source=source) as sock:
                try:
                    sock.settimeout(2)
                    sock.connect((server, 53))
                    sock.send(query)
                    addresses, ttl = _answers(sock.recv(4096), query, labels)
                except (OSError, ValueError, IndexError, struct.error):
                    continue
            _CACHE[key] = (time.monotonic() + ttl, addresses)
            return list(addresses)
    raise DirectUnavailable("直连 DNS 未解析到可信的公网地址，请检查网络或选择「跟随系统」。")


async def _upstream(device, source, addresses, rates=None):
    for address in addresses:
        sock = bound_socket(device, source=source)
        try:
            sock.setblocking(False)
            await asyncio.wait_for(asyncio.get_running_loop().sock_connect(sock, (address, 443)), 5)
            return await asyncio.open_connection(sock=sock)
        except OSError:
            sock.close()
            if rates is not None:
                rates.unavailable(address)
        except BaseException:
            sock.close()
            raise
    raise ConnectionError


async def _copy(reader, writer, rates=None, address=None):
    start = time.monotonic()
    received = 0
    try:
        while data := await reader.read(128 * 1024):
            writer.write(data)
            await writer.drain()
            if rates is not None:
                received += len(data)
                stamp = time.monotonic()
                if stamp - start >= 6:
                    rates.report(address, received, stamp - start)
                    start, received = stamp, 0
    finally:
        if rates is not None:
            rates.report(address, received, time.monotonic() - start)


async def _serve(device, source, addresses, ready, stop, rates=None):
    active = set()

    async def tunnel(reader, writer):
        if len(active) >= _MAX_TUNNELS:
            writer.close()
            return
        active.add(asyncio.current_task())
        remote = None
        copies = []
        try:
            header = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 4)
            if header.partition(b"\r\n")[0] not in _CONNECT:
                writer.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
                await writer.drain()
                return
            order = rates.order(addresses) if rates is not None else addresses
            upstream, remote = await _upstream(device, source, order, rates)
            peer = remote.get_extra_info("peername")[0] if rates is not None else None
            writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
            await writer.drain()
            copies = [asyncio.create_task(_copy(reader, remote)),
                      asyncio.create_task(_copy(upstream, writer, rates, peer))]
            await asyncio.wait(copies, return_when=asyncio.FIRST_COMPLETED)
        except (OSError, EOFError, asyncio.LimitOverrunError, DirectUnavailable):
            pass  # A failed tunnel is a failed aria2 connection, never a route fallback.
        finally:
            active.discard(asyncio.current_task())
            for task in copies:
                task.cancel()
            writer.close()
            if remote:
                remote.close()
            await asyncio.gather(*copies, return_exceptions=True)

    server = await asyncio.start_server(tunnel, "127.0.0.1", 0, limit=8192)
    try:
        ready.set_result(server.sockets[0].getsockname()[1])
        await asyncio.wrap_future(stop)
    finally:
        # Server.wait_closed() may wait indefinitely on open CONNECT tunnels.
        server.close()
        for task in active:
            task.cancel()
        await asyncio.gather(*active, return_exceptions=True)


@contextmanager
def relay(device, host, *, rates=None):
    """Pass TLS through unchanged. Closing the context cancels pending connects and copies."""
    if host != _HOST:
        raise DirectUnavailable("直连转发仅支持 ShadowCam 官方归档。")
    addresses = resolve(device, host)
    source = _source(device)
    ready, stop = Future(), Future()

    def run():
        try:
            asyncio.run(_serve(device, source, addresses, ready, stop, rates))
        except Exception as exc:
            if not ready.done():
                ready.set_exception(exc)
            else:
                raise

    thread = threading.Thread(target=run, name="shadowcam-relay", daemon=True)
    thread.start()
    try:
        try:
            port = ready.result()
        except OSError as exc:
            raise DirectUnavailable("无法在本机启动直连转发，请检查网络权限。") from exc
        yield f"http://127.0.0.1:{port}"
    finally:
        stop.set_result(None)
        thread.join()
