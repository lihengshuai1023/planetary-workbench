"""复用同批次、同一归档主机的 HTTPS 连接。每个下载线程独占一条。"""

from contextlib import contextmanager
from contextvars import ContextVar
import http.client
import threading
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from . import download_network
from .callisto_catalog import PDS, USGS, USGS_OBJECT
from .domain import ValidationError


_active = ContextVar("callisto_connections", default=None)


@contextmanager
def batch(files):
    # 原始 USGS 地址仍需走通用下载器的单次跳转验证。只有确认过的对象可复用。
    urls = {f["url"] for f in files if f["url"].startswith(PDS)}
    if any(f["url"] == USGS for f in files):
        urls.add(USGS_OBJECT)
    if not urls:
        yield
        return
    connections = []
    token = _active.set((urls, threading.local(), connections, bool(urllib.request.getproxies().get("https"))))
    try:
        yield
    finally:
        _active.reset(token)
        # 线程池已退出，所有响应均已结束。
        for client in connections:
            client.close()


def open_if_available(url, headers, timeout):
    batch = _active.get()
    if batch is None or url not in batch[0]:
        return None
    _, lane, connections, proxy = batch
    state = download_network.direct_state()
    direct = state is not None
    if proxy and not direct:
        return None  # 跟随系统的代理设置，交给原有 urllib 处理器。
    target = urlsplit(url)
    client = getattr(lane, "client", None)
    if client is None or client.host != target.hostname or lane.direct != direct:
        if client is not None:
            client.close()
        lane.client = None
        client = lane.client = (download_network.bound_https(target.hostname, timeout) if direct
                                else http.client.HTTPSConnection(target.hostname, timeout=timeout))
        lane.direct, lane.response, lane.device = direct, None, None
        connections.append(client)
    previous = getattr(lane, "response", None)
    # HTTPResponse.close() 在消费者提前退出时也会执行，不能据此假设已读完。
    if previous and (not previous.isclosed() or previous.length != 0 or previous.will_close):
        client.close()
    lane.response = None
    reuse = client.sock is not None
    if reuse and direct and lane.device:
        # 复用时不会再次调用 _connect，新文件也要标出实际使用的网卡。
        state["network_device"] = lane.device
    for attempt in range(2):
        try:
            client.request("GET", target.path, headers=headers)
            response = client.getresponse()
            break
        except (ConnectionResetError, BrokenPipeError):
            client.close()
            if not reuse or attempt:
                raise
            # 服务器已关闭空闲连接。仅在尚未收到响应时用新连接重发 GET。
        except Exception:
            client.close()
            raise
    if response.status not in (200, 206):
        response.close()
        client.close()
        if 300 <= response.status < 400:
            raise ValidationError("归档重定向与所选文件不一致")
        raise urllib.error.HTTPError(url, response.status, response.reason, response.headers, None)
    response.url = url
    if direct:
        lane.device = state.get("network_device")
    lane.response = response
    return response
