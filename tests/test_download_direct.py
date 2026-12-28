"""No public connections. DNS packets are synthetic and relay peers use loopback."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import socket
import struct
import threading
import unittest
from unittest.mock import Mock, call, patch
from urllib.parse import urlsplit

from planetary_workbench import download_direct as direct
from planetary_workbench.download_network import DirectUnavailable
from planetary_workbench.download_tuning import AddressRates


HOST = "pds.shadowcam.im-ldi.com"
REQUEST = f"CONNECT {HOST}:443 HTTP/1.1\r\n\r\n".encode()


def reply(query, address="1.2.3.4"):
    alias = b"\x04node\xc0\x0c"
    return (query[:2] + struct.pack("!5H", 0x8180, 1, 2, 0, 0) + query[12:] +
            b"\xc0\x0c" + struct.pack("!HHIH", 5, 1, 10, len(alias)) + alias +
            alias + struct.pack("!HHIH", 1, 1, 60, 4) + socket.inet_aton(address))


class DirectTests(unittest.TestCase):
    def test_reject_virtual_device_before_dns(self):
        with patch.object(direct.Path, "exists", return_value=False), patch.object(socket, "socket") as create:
            with self.assertRaisesRegex(DirectUnavailable, "物理"):
                direct.resolve("tun0", HOST)
            create.assert_not_called()

    def test_bound_sockets_never_retry_unbound(self):
        with patch.object(direct, "_source", return_value="192.0.2.1"), patch.object(socket, "socket") as create:
            sock = direct.bound_socket("wifi0")
            sock.setsockopt.assert_called_once_with(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, b"wifi0\0")
            sock.bind.assert_called_once_with(("192.0.2.1", 0))
            sock.setsockopt.side_effect = PermissionError
            with self.assertRaises(DirectUnavailable):
                direct.bound_socket("wifi0")
            sock.close.assert_called_once()
            sock.connect.assert_not_called()

    def test_link_dns_before_public_servers_without_resolver_stub(self):
        with patch.object(direct.subprocess, "check_output", return_value="127.0.0.53\n192.168.1.1\n") as run:
            servers = list(direct._servers("wifi0"))
            self.assertEqual(servers[0], "192.168.1.1")
            self.assertNotIn("127.0.0.53", servers)
            self.assertIn("wifi0", run.call_args.args[0])

    def test_direct_dns_cache_and_cname_ttl(self):
        with patch.object(direct, "_CACHE", {}), patch.object(direct, "_source", return_value="192.0.2.1"), \
                patch.object(direct, "_servers", return_value=["192.168.1.1"]), \
                patch.object(direct, "bound_socket") as bind, patch.object(direct.time, "monotonic", return_value=1) as now:
            sock = bind.return_value.__enter__.return_value
            sock.recv.side_effect = lambda n: reply(sock.send.call_args.args[0])
            with ThreadPoolExecutor(2) as pool:
                results = list(pool.map(lambda _: direct.resolve("wifi0", HOST), range(2)))
            self.assertEqual(results, [["1.2.3.4"], ["1.2.3.4"]])
            bind.assert_called_once_with("wifi0", socket.SOCK_DGRAM, source="192.0.2.1")
            sock.connect.assert_called_once_with(("192.168.1.1", 53))
            results[0].clear()
            self.assertEqual(direct.resolve("wifi0", HOST), ["1.2.3.4"])
            now.return_value = 11
            direct.resolve("wifi0", HOST)
            direct.resolve("ethernet0", HOST)
            self.assertEqual(sock.send.call_count, 3)

    def test_bad_dns_never_falls_back_to_system(self):
        with patch.object(direct, "_CACHE", {}), patch.object(direct, "_source", return_value="192.0.2.1"), \
                patch.object(direct, "_servers", return_value=["192.168.1.1"]), \
                patch.object(direct, "bound_socket") as bind, patch.object(socket, "getaddrinfo") as system:
            sock = bind.return_value.__enter__.return_value
            for bad in (lambda q: reply(q, "198.18.0.1"), lambda q: reply(q, "224.0.0.1"),
                        lambda q: bytes([q[0] ^ 1]) + reply(q)[1:],
                        lambda q: reply(q)[:-1], lambda q: reply(q[:2] + q[2:12] + b"X" + q[13:]),
                        lambda q: reply(q).replace(b"\x04node\xc0\x0c", b"\x04node\xc0\xff")):
                sock.recv.side_effect = lambda n: bad(sock.send.call_args.args[0])
                with self.assertRaisesRegex(DirectUnavailable, "DNS"):
                    direct.resolve("wifi0", HOST)
            system.assert_not_called()


class UpstreamTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_bound_connections_to_resolved_addresses(self):
        first, second = Mock(), Mock()
        with patch.object(direct, "bound_socket", side_effect=[first, second]) as bind, \
                patch.object(asyncio.get_running_loop(), "sock_connect", side_effect=[TimeoutError, None]) as connect, \
                patch.object(asyncio, "open_connection") as opened:
            rates = AddressRates()
            await direct._upstream("wifi0", "192.0.2.1", ["192.0.2.2", "192.0.2.3"], rates)
            self.assertEqual(rates.rates, {"192.0.2.2": 0})
            self.assertEqual(bind.call_args_list, [call("wifi0", source="192.0.2.1")] * 2)
            self.assertEqual(connect.await_args_list,
                             [call(first, ("192.0.2.2", 443)), call(second, ("192.0.2.3", 443))])
            first.close.assert_called_once()
            opened.assert_awaited_once_with(sock=second)


@contextmanager
def local_relay(upstream):
    with patch.object(direct, "resolve", return_value=["192.0.2.2"]), \
            patch.object(direct, "_source", return_value="192.0.2.1"), \
            patch.object(direct, "_upstream", upstream), direct.relay("wifi0", HOST) as proxy:
        url = urlsplit(proxy)
        assert url.hostname == "127.0.0.1" and url.scheme == "http"
        yield url.hostname, url.port


class RelayTests(unittest.TestCase):
    def test_only_official_connect(self):
        with self.assertRaises(DirectUnavailable), direct.relay("wifi0", "example.org"):
            self.fail("unexpected listener")
        with patch.object(direct, "_upstream") as upstream, local_relay(upstream) as address:
            for bad in (REQUEST.replace(b"443", b"444"), REQUEST.replace(b"CONNECT", b"GET"),
                        REQUEST.replace(b".com", b".com.example.org")):
                with socket.create_connection(address, 2) as sock:
                    sock.sendall(bad)
                    self.assertTrue(sock.recv(128).startswith(b"HTTP/1.1 403"))
            upstream.assert_not_called()

    def test_opaque_duplex_and_shutdown(self):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            listener.settimeout(2)

            async def local(*args):
                return await asyncio.open_connection(*listener.getsockname())

            with local_relay(local) as address:
                sock = socket.create_connection(address, 2)
                self.addCleanup(sock.close)
                sock.sendall(REQUEST + b"\x16\x03\x01")
                peer, _ = listener.accept()
                self.addCleanup(peer.close)
                peer.settimeout(2)
                self.assertTrue(sock.recv(128).startswith(b"HTTP/1.1 200"))
                self.assertEqual(peer.recv(3), b"\x16\x03\x01")
                peer.sendall(b"\xff\x00")
                self.assertEqual(sock.recv(2), b"\xff\x00")
            self.assertEqual(peer.recv(1), b"")
            self.assertEqual(sock.recv(1), b"")
            with self.assertRaises(OSError):
                socket.create_connection(address, 1)

    def test_limited_connections_and_pending_connect_cancelled(self):
        started, cancelled = threading.Event(), threading.Event()

        async def stalled(*args):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        with patch.object(direct, "_MAX_TUNNELS", 1), local_relay(stalled) as address:
            sock = socket.create_connection(address, 2)
            self.addCleanup(sock.close)
            sock.sendall(REQUEST)
            self.assertTrue(started.wait(1))
            with socket.create_connection(address, 2) as second:
                self.assertEqual(second.recv(1), b"")
        self.assertTrue(cancelled.is_set())
        self.assertEqual(sock.recv(1), b"")
