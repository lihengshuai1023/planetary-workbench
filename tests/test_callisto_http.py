"""本地模拟木卫四同一批次内的 HTTPS 连接复用，不访问归档。"""

import http.client
import io
import unittest
import urllib.error
from unittest.mock import patch

from planetary_workbench import callisto_catalog as catalog, callisto_http, download_manifest as source, download_network
from planetary_workbench.domain import ValidationError


class Wire:
    def __init__(self, status):
        self.raw = f"HTTP/1.1 {status} Test\r\nContent-Length: 3\r\n\r\nabc".encode()

    def makefile(self, *_):
        return io.BytesIO(self.raw)


class Connection:
    def __init__(self, host, timeout):
        self.host, self.sock = host, None
        self.opens = 0
        self.status = 200
        self.drop = False

    def request(self, method, path, headers):
        self.last = method, path, headers
        if self.sock is None:
            self.sock = object()
            self.opens += 1

    def getresponse(self):
        if self.drop:
            self.drop = False
            raise http.client.RemoteDisconnected()
        r = http.client.HTTPResponse(Wire(self.status))
        r.begin()
        return r

    def close(self):
        self.sock = None


class CallistoConnectionTests(unittest.TestCase):
    def setUp(self):
        self.files = catalog.files_for(["30C0013", "usgs"])
        self.url = self.files[0]["url"]
        self.client = Connection("planetarydata.jpl.nasa.gov", 12)
        self.https = http.client.HTTPSConnection
        self.factory = self.enterContext(patch.object(http.client, "HTTPSConnection", return_value=self.client))
        self.proxy = self.enterContext(patch("urllib.request.getproxies", return_value={}))
        self.opener = self.enterContext(patch("urllib.request.build_opener"))

    def fetch(self):
        return source.request(self.url, asset_url=self.url, headers={"Range": "bytes=10-"}, timeout=12)

    def test_reuse_only_read_to_end_and_reopen_stale_connection(self):
        with callisto_http.batch(self.files):
            with self.fetch() as response:
                self.assertEqual(response.geturl(), self.url)
                self.assertEqual(response.read(), b"abc")
                self.assertEqual(self.client.last[2]["Range"], "bytes=10-")
            self.url = self.files[1]["url"]
            with self.fetch() as response:
                self.assertEqual(response.read(1), b"a")
                self.assertEqual(self.client.opens, 1)
            with self.fetch() as response:
                self.assertEqual(response.read(), b"abc")
                self.assertEqual(self.client.opens, 2)
            self.client.drop = True
            with self.fetch() as response:
                self.assertEqual(response.read(), b"abc")
                self.assertEqual(self.client.opens, 3)
        self.assertIsNone(self.client.sock)
        self.opener.assert_not_called()
        self.fetch()
        self.opener.assert_called_once()

    def test_proxy_unlisted_url_and_original_usgs_go_through_normal_handler(self):
        self.proxy.return_value = {"https": "http://proxy.invalid"}
        with callisto_http.batch(self.files):
            self.fetch()
        self.proxy.return_value = {}
        with callisto_http.batch(self.files):
            for url in (catalog.PDS+"not-listed.img", catalog.USGS):
                source.request(url, asset_url=url)
        self.factory.assert_not_called()
        self.assertEqual(self.opener.call_count, 3)

    def test_direct_pool_ignores_system_proxy_and_preserves_device_across_files(self):
        direct = Connection(self.client.host, 12)
        self.proxy.return_value = {"https": "http://proxy.invalid"}
        first = {"network": "direct", "network_device": "wifi0"}
        second = {"network": "direct"}
        with callisto_http.batch(self.files), patch.object(download_network, "bound_https", return_value=direct):
            for state in (first, second):
                with download_network.connection_mode(state), self.fetch() as response:
                    response.read()
            self.assertEqual(second["network_device"], "wifi0")
            self.assertEqual(direct.opens, 1)
            self.factory.assert_not_called()
            self.opener.assert_not_called()
        self.assertIsNone(direct.sock)

    def test_direct_cannot_reuse_system_socket_or_fall_back(self):
        with callisto_http.batch(self.files):
            with self.fetch() as response:
                response.read()
            with download_network.connection_mode({"network": "direct"}), \
                    patch.object(http.client, "HTTPSConnection", self.https), \
                    patch.object(download_network, "physical_interface", side_effect=download_network.DirectUnavailable("无物理网卡")), \
                    patch("socket.getaddrinfo", side_effect=AssertionError("系统 DNS")) as lookup:
                with self.assertRaises(download_network.DirectUnavailable):
                    self.fetch()
                lookup.assert_not_called()
            self.assertIsNone(self.client.sock)
            self.assertEqual(self.factory.call_count, 1)
            self.opener.assert_not_called()

    def test_no_redirects_or_automatic_replays_for_http_errors(self):
        with callisto_http.batch(self.files):
            self.client.status = 302
            with self.assertRaises(ValidationError):
                self.fetch()
            for status in (416, 429, 503):
                self.client.status = status
                with self.assertRaises(urllib.error.HTTPError) as error:
                    self.fetch()
                self.assertEqual(error.exception.code, status)
                error.exception.close()
            self.assertEqual(self.client.opens, 4)
