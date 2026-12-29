"""Per-transfer network choices. Never change the desktop's proxy or route table."""
import contextlib
import contextvars
import http.client
import json
import os
from pathlib import Path
import subprocess
import urllib.request
from urllib.parse import urlsplit

from .domain import ValidationError


class DirectUnavailable(ValidationError):
    pass


_active = contextvars.ContextVar("archive_direct", default=None)
_HINT = "直连不可用，请检查 Wi-Fi 或有线网络，或选择「跟随系统」后重试。"


def _route(*args):
    try:
        return json.loads(subprocess.check_output(
            ["ip", "-j", "-4", "route", *args], timeout=3, stderr=subprocess.DEVNULL))
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        raise DirectUnavailable(_HINT) from exc


def physical_interface():
    routes = _route("show", "table", "main", "default")
    for route in sorted(routes, key=lambda r: r.get("metric", 0)):
        device = route.get("dev")
        if device and "linkdown" not in route.get("flags", ()) and (Path("/sys/class/net") / device / "device").exists():
            return device
    raise DirectUnavailable(_HINT)


@contextlib.contextmanager
def connection_mode(state):
    mode = state.get("network", "system")
    if mode not in ("system", "direct"):
        raise ValidationError("未知下载线路")
    token = _active.set(state if mode == "direct" else None)
    try:
        yield
    finally:
        _active.reset(token)


def _device():
    state = _active.get()
    device = physical_interface()
    state["network_device"] = device
    return device


def _connect(address, timeout, source_address=None):
    from .download_direct import bound_socket, resolve

    host, port = address
    device = _device()
    for ip in resolve(device, host):
        sock = bound_socket(device)
        try:
            sock.settimeout(timeout)
            sock.connect((ip, port))
            return sock
        except OSError as exc:
            sock.close()
            last = exc
    raise last


class _BoundHTTPS(http.client.HTTPSConnection):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._create_connection = _connect


def direct_state():
    """The current file when using the physical link, otherwise None."""
    return _active.get()


def bound_https(host, timeout):
    """Use the same physical DNS and socket binding as the urllib handler."""
    if direct_state() is None:
        raise DirectUnavailable(_HINT)
    return _BoundHTTPS(host, timeout=timeout)


class _DirectHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_BoundHTTPS, req, context=self._context)


def handlers():
    if _active.get() is None:
        return ()
    return urllib.request.ProxyHandler({}), _DirectHandler()


@contextlib.contextmanager
def aria_options(url, *, rates=None):
    if _active.get() is None:
        yield [], None
        return
    from .download_direct import relay

    # aria2 alone can bind a source address but not force the physical device.
    # Keep HTTPS end-to-end and let the local CONNECT relay bind both.
    env = {key: value for key, value in os.environ.items() if not key.lower().endswith("_proxy")}
    options = {"rates": rates} if rates is not None else {}
    with relay(_device(), urlsplit(url).hostname, **options) as proxy:
        yield [f"--all-proxy={proxy}", "--disable-ipv6=true"], env
