"""No external network or changes to host routes."""
import os
import socket
import unittest
from unittest.mock import patch

from planetary_workbench import download_direct as direct, download_network as net, transfer_worker
from planetary_workbench.domain import ValidationError
from test_transfers import TransferFixture


URL = "https://pds.shadowcam.im-ldi.com/observation/example.cub"


class NetworkTests(unittest.TestCase):
    def test_system_is_unchanged_and_direct_rejects_tunnel(self):
        with net.aria_options(URL) as options:
            self.assertEqual(options, ([], None))
        with net.connection_mode({"network": "direct"}), patch.object(net, "_route",
                return_value=[{"dev": "tun0"}]), patch.object(net.Path, "exists", return_value=False):
            self.assertEqual(net.handlers()[0].proxies, {})
            with self.assertRaises(net.DirectUnavailable), net.aria_options(URL):
                self.fail("must not fall back to a tunnel")
        self.assertEqual(net.handlers(), ())

    def test_aria_clean_child_environment(self):
        with net.connection_mode({"network":"direct"}), patch.object(net, "physical_interface", return_value="wifi0"), \
                patch.object(direct, "relay") as relay, \
                patch.dict(os.environ, https_proxy="local", ALL_PROXY="local", NO_PROXY="*"):
            relay.return_value.__enter__.return_value = "http://127.0.0.1:12345"
            with net.aria_options(URL) as (opts, env):
                relay.assert_called_once_with("wifi0", "pds.shadowcam.im-ldi.com")
                self.assertIn("--all-proxy=http://127.0.0.1:12345", opts)
                self.assertFalse(any(k.lower().endswith("_proxy") for k in env))
                self.assertEqual(os.environ["https_proxy"], "local")
            relay.return_value.__exit__.assert_called_once()

    def test_physical_binding_and_no_unbound_fallback(self):
        with patch.object(net, "_device",return_value="wifi0"), patch.object(direct, "resolve",return_value=["1.1.1.1"]), \
                patch.object(direct, "_source",return_value="192.0.2.1"), patch.object(socket, "socket") as create:
            sock = create.return_value
            sock.setsockopt.side_effect = PermissionError()
            with self.assertRaises(net.DirectUnavailable):
                net._connect(("example.org",443),5)
            sock.setsockopt.assert_called_once_with(socket.SOL_SOCKET,socket.SO_BINDTODEVICE,b"wifi0\0")
            sock.connect.assert_not_called()
            sock.close.assert_called_once()


class NetworkJobTests(TransferFixture):
    def test_network_whitelist_and_no_custom_proxy(self):
        self.plan()
        for value in ("vpn","wlan0",None,{"proxy":"test"}):
            with self.assertRaises(ValidationError):
                self.manager.start(self.tid, self.payload | {"network":value})

    def test_missing_direct_interface_stops_without_unbound_connect(self):
        self.plan()
        with patch.object(net, "physical_interface",side_effect=net.DirectUnavailable("直连不可用")), \
                patch.object(socket, "getaddrinfo") as lookup, patch.object(self.manager,"_spawn",
                side_effect=lambda job, lock: transfer_worker.execute(self.manager.store,job)):
            job = self.manager.start(self.tid,self.payload | {"network":"direct"})
            self.assertEqual(job["status"],"failed")
            self.assertIn("直连不可用",job["error"])
            lookup.assert_not_called()
