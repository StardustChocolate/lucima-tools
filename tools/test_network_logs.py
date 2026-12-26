"""Offline checks for user-facing network failures and server replies."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import httpx
from websockets.exceptions import ConnectionClosedError
from websockets.frames import Close

from backend import appcore, portal, server, tasks
from backend.game_client import GameError, GameMessage
from backend.logutil import failure_message, network_error_message


class NetworkLogTests(unittest.TestCase):
    def test_connection_errors_keep_the_original_text(self):
        for error in (
            httpx.ConnectError("[Errno 11001] getaddrinfo failed"),
            httpx.ConnectTimeout("[WinError 10060] 连接尝试失败。"),
            httpx.ConnectTimeout("_ssl.c:983: The handshake operation timed out"),
            httpx.RemoteProtocolError("Server disconnected without sending a response."),
            httpx.WriteError("write interrupted"),
            ConnectionResetError("connection reset"),
            ConnectionClosedError(None, None),
        ):
            with self.subTest(error=error):
                self.assertEqual(failure_message("查询失败", error), f"查询失败，网络连接异常：{error}")

    def test_empty_errors_and_credentials(self):
        self.assertEqual(network_error_message(httpx.ReadTimeout("")), "网络连接异常：ReadTimeout")
        error = httpx.ProxyError("http://user:private@host.invalid Token=private; reset")
        self.assertEqual(network_error_message(error),
                         "网络连接异常：http://[REDACTED]@host.invalid Token=[REDACTED]; reset")

    def test_server_replies_and_local_errors_keep_their_original_labels(self):
        request = httpx.Request("PUT", "https://example.invalid")
        for error in (
            GameMessage("Too many requests"),
            GameError("getaddrinfo failed"),
            httpx.HTTPStatusError("503", request=request, response=httpx.Response(503)),
            httpx.DecodingError("invalid gzip"),
            httpx.PoolTimeout("pool busy"),
            httpx.LocalProtocolError("invalid header"),
            ConnectionClosedError(Close(1008, "session expired"), None),
            FileNotFoundError("missing file"),
        ):
            with self.subTest(error=error):
                self.assertIsNone(network_error_message(error))
                self.assertEqual(failure_message("查询失败", error), f"查询失败：{error}")

    def test_shop_refresh_only_reports_a_single_failure(self):
        raw = "[WinError 10060] 连接尝试失败。"
        client = SimpleNamespace(account_state={}, call=Mock(side_effect=httpx.ConnectTimeout(raw)),
                                 _auth_data=lambda data: data)
        result, = tasks.run_toggle_tasks(client, ["shop_free"])
        self.assertFalse(result["ok"])
        self.assertEqual(result["detail"], f"执行失败，网络连接异常：{raw}")
        client.call.assert_called_once()

    def test_portal_keeps_its_existing_retry_limit(self):
        for error, count in ((httpx.ReadError("reset"), 1), (httpx.ConnectTimeout("timeout"), 2)):
            client = Mock()
            client.post.side_effect = error
            with self.subTest(error=error), self.assertRaises(portal.PortalError) as raised:
                portal._post_json(client, "https://example.invalid", None, {}, 2, "门户登录")
            self.assertEqual(str(raised.exception), f"门户登录失败，网络连接异常：{error}")
            self.assertEqual(client.post.call_count, count)

    def test_manual_relogin_keeps_http_status_and_network_marker(self):
        error = httpx.ConnectError("getaddrinfo failed")
        failure = appcore.ApiError(400, "刷新失败", request_error=error)
        self.assertEqual(failure.status, 400)
        self.assertTrue(failure.network_error)
        self.assertEqual(failure.message, "网络连接异常：getaddrinfo failed")

    def test_activity_failure_is_classified_before_serialization(self):
        handler = server.Handler.__new__(server.Handler)
        handler.path = "/api/activity/run"
        handler._read_body = Mock(return_value={})
        raw = "Server disconnected without sending a response."
        for error, expected in (
            (httpx.RemoteProtocolError(raw), {"networkError": True, "detail": f"网络连接异常：{raw}"}),
            (RuntimeError(raw), {"detail": f"服务器错误：{raw}"}),
        ):
            with self.subTest(error=error), patch.object(server, "_route_api", side_effect=error), \
                    patch.object(server, "log") as logger:
                handler._send_json = Mock()
                handler._dispatch("POST")
                handler._send_json.assert_called_once_with(expected, 500)
                logger.exception.assert_called_once()


if __name__ == "__main__":
    unittest.main()
