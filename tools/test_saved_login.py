"""Offline saved-account profiles and concurrent login requests."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import httpx

from backend import appcore, config, portal
from backend.appcore import ApiError


class SavedLoginTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(config, "_DATA_DIR", Path(folder)))
        self.enterContext(patch.object(config, "_SETTINGS_FILE", Path(folder) / "settings.json"))

    def test_saved_profile_survives_restart_and_a_changed_portrait_on_saved_login(self):
        email = "profile@example.com"
        stored = {"user_id": "id", "device_id": "device", "access_token": "private"}
        info = {"Name": "First", "LeaderSID": "H001"}
        acc = SimpleNamespace(email=email, client=SimpleNamespace(account_state={"Info": info}))
        with (patch.object(appcore, "portal_login_v2", return_value=stored),
              patch.object(appcore, "_bootstrap_and_register", return_value=acc),
              patch.object(appcore, "_account_payload", return_value={}),
              patch.object(appcore.accounts, "all_accounts", return_value=[]),
              patch.object(appcore, "_avatar_index", return_value={"H001": "H001.png", "H002": "H002.png"}),
              patch.object(config, "_protect_auth", return_value="sealed"),
              patch.object(config, "_unprotect_auth", return_value=stored),
              patch.object(config, "get_device_id", return_value="device")):
            config.save_account("old@example.com", name="Old")
            appcore.login(email, "password")
            old, first = appcore.list_accounts()["accounts"]
            self.assertEqual((old["name"], old["avatar"]), ("Old", None))
            self.assertEqual((first["name"], first["avatar"]), ("First", "/assets/avatars/H001.png"))
            info.update(Name="Updated", LeaderSID="H002")
            appcore.login_saved(email)
            _, updated = appcore.list_accounts()["accounts"]
            self.assertEqual(updated, {"account": email, "name": "Updated", "avatar": "/assets/avatars/H002.png",
                                       "online": False, "hasToken": True, "tokenError": False})
            self.assertNotIn("private", config._SETTINGS_FILE.read_text(encoding="utf-8"))

    def test_loading_one_account_only_unlocks_its_own_credential(self):
        with (patch.object(config, "_protect_auth", return_value="sealed"),
              patch.object(config, "_unprotect_auth", return_value={}) as unprotect):
            for email in ("one", "two", "three"):
                config.save_account(email, auth={"user_id": email})
            self.assertEqual(set(config.load_accounts("two")), {"two"})
            unprotect.assert_called_once_with("two", "sealed")

    def test_only_confirmed_rejection_requires_password_until_password_login(self):
        email = "saved@example.com"
        auth = {"user_id": "id", "device_id": "device", "access_token": "access", "refresh_token": "refresh"}
        with (patch.object(config, "_protect_auth", return_value="sealed"),
              patch.object(config, "_unprotect_auth", return_value=auth),
              patch.object(appcore.accounts, "all_accounts", return_value=[]),
              patch.object(appcore, "GameClient") as game,
              patch.object(portal.httpx, "Client") as http):
            config.save_account(email, auth=auth, name="Saved", toggles={"mail": True})
            game.return_value.bootstrap.side_effect = lambda: game.call_args.kwargs["auth_refresher"](True)
            post = http.return_value.__enter__.return_value.post
            for response in (httpx.ConnectError("test offline"), httpx.ReadError("test disconnect"),
                             httpx.Response(429, json={}), httpx.Response(403, text="gateway"),
                             httpx.Response(503, json={}), httpx.Response(200, json={"data": {}})):
                with self.subTest(response=response):
                    post.side_effect = [response]
                    with self.assertRaisesRegex(ApiError, "稍后重试") as temporary:
                        appcore.login_saved(email)
                    self.assertEqual(temporary.exception.status, 503)
                    self.assertTrue(appcore.list_accounts()["accounts"][0]["hasToken"])

            post.side_effect = [httpx.Response(401)]
            with self.assertRaisesRegex(ApiError, "重新输入密码") as rejected:
                appcore.login_saved(email)
            self.assertEqual(rejected.exception.status, 401)
            post.reset_mock()
            with self.assertRaisesRegex(ApiError, "重新输入密码"):
                appcore.login_saved(email)
            post.assert_not_called()
            item = appcore.list_accounts()["accounts"][0]
            self.assertEqual((item["hasToken"], item["tokenError"], item["name"]), (False, True, "Saved"))
            saved = config.load_accounts()[email]
            self.assertEqual((saved["auth_blob"], saved["toggles"]), ("sealed", {"mail": True}))

            acc = SimpleNamespace(client=SimpleNamespace(account_state={}))
            with (patch.object(appcore, "portal_login_v2", return_value=auth),
                  patch.object(appcore, "_bootstrap_and_register", return_value=acc),
                  patch.object(appcore, "_account_payload", return_value={})):
                appcore.login(email, "password")
            item = appcore.list_accounts()["accounts"][0]
            self.assertEqual((item["hasToken"], item["tokenError"]), (True, False))

    def test_rejected_refresh_does_not_invalidate_a_newer_saved_credential(self):
        email = "changed@example.com"
        old = {"user_id": "id", "device_id": "device", "access_token": "first", "refresh_token": "first-r"}
        new = {**old, "access_token": "second", "refresh_token": "second-r"}

        def replace_during_refresh(auth):
            config.save_account(email, auth=new)
            raise portal.PortalCredentialError("rejected")

        with (patch.object(config, "_protect_auth", side_effect=["old-blob", "new-blob"]),
              patch.object(config, "_unprotect_auth", side_effect=lambda _, blob: old if blob == "old-blob" else new),
              patch.object(appcore, "portal_refresh_v2", side_effect=replace_during_refresh)):
            config.save_account(email, auth=old)
            with self.assertRaisesRegex(portal.PortalError, "凭证已变更") as changed:
                appcore._refresh_account_auth(email, old.copy(), force=True)
            self.assertNotIsInstance(changed.exception, portal.PortalCredentialError)
            self.assertEqual(config.load_accounts(email)[email]["auth"], new)

    def test_known_expired_access_token_without_refresh_requires_password_in_account_list(self):
        saved = {"user_id": "id", "access_token": "e30.eyJleHAiOjF9.test", "device_id": "device"}
        with (patch.object(config, "_protect_auth", return_value="sealed"),
              patch.object(config, "_unprotect_auth", return_value=saved),
              patch.object(appcore.accounts, "all_accounts", return_value=[])):
            config.save_account("expired@example.com", auth=saved)
            item = appcore.list_accounts()["accounts"][0]
            self.assertEqual((item["hasToken"], item["tokenError"]), (False, True))

    def test_parallel_accounts_complete_independently_and_same_account_cannot_start_twice(self):
        started, finish = threading.Event(), threading.Event()
        slow, fast = "slow@example.com", "fast@example.com"
        def connect(email, auth):
            if email == slow:
                started.set()
                if not finish.wait(5):
                    raise AssertionError("timed out waiting to finish the slow login")
            return SimpleNamespace(email=email, client=SimpleNamespace(account_state={}))

        with (patch.object(config, "load_accounts", return_value={slow: {"auth": {"user_id": "slow"}}}),
              patch.object(config, "save_account"),
              patch.object(config, "get_device_id", return_value="device"),
              patch.object(appcore, "portal_login_v2", return_value={}) as portal_login,
              patch.object(appcore, "_bootstrap_and_register", side_effect=connect) as bootstrap,
              patch.object(appcore, "_account_payload", side_effect=lambda acc: {"account": acc.email}),
              ThreadPoolExecutor(max_workers=2) as pool):
            pending = pool.submit(appcore.login_saved, slow)
            try:
                self.assertTrue(started.wait(3))
                self.assertEqual(pool.submit(appcore.login, fast, "test").result(timeout=3), {"account": fast})
                self.assertFalse(pending.done())
                for duplicate in (lambda: appcore.login(slow.upper(), "test"), lambda: appcore.login_saved(slow),
                                  lambda: appcore.refresh_status(slow),
                                  lambda: appcore.delete_account(slow), lambda: appcore.logout(slow)):
                    with self.assertRaisesRegex(ApiError, "正在登录") as busy:
                        duplicate()
                    self.assertEqual(busy.exception.status, 409)
            finally:
                finish.set()
            self.assertEqual(pending.result(timeout=3), {"account": slow})
            portal_login.assert_called_once_with(fast, "test", "device")
            self.assertEqual(bootstrap.call_count, 2)
            bootstrap.side_effect = ApiError(401, "expired")
            with self.assertRaisesRegex(ApiError, "expired"):
                appcore.login_saved(slow)
            bootstrap.side_effect = connect
            self.assertEqual(appcore.login_saved(slow), {"account": slow})
