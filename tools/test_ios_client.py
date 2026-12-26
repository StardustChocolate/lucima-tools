"""Offline iOS account, update and export checks. Requires no Apple services."""
import hashlib
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

import httpx

from backend import appcore, config, logutil, token_vault, updater
from ios.client_package import info


class IOSClientTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.documents = self.root / "Documents"
        self.data = self.root / "Library"
        self.enterContext(patch.dict(os.environ, ARK_IOS_DOCUMENTS=str(self.documents)))
        self.enterContext(patch.multiple(config, PLATFORM="ios", _DATA_DIR=self.data,
                                         _SETTINGS_FILE=self.data / "settings.json"))
        self.items = {}
        self.native = SimpleNamespace(
            store=lambda acct, ref, token: self.items.__setitem__((acct, ref), token),
            read=lambda acct, ref: self.items[acct, ref],
            remove=lambda acct, ref: self.items.pop((acct, ref)),
            sample=lambda: "",
        )
        self.enterContext(patch.dict(sys.modules, {"_lucima_ios": self.native}))
        self.account = "test@example.invalid"
        self.auth = {"user_id": "user", "device_id": "device", "access_token": "test-access",
                     "refresh_token": "test-refresh"}

    def test_account_lifecycle(self):
        config.save_account(self.account, auth=self.auth)
        first = config.load_accounts()[self.account]
        self.assertEqual(first["auth"]["access_token"], "test-access")
        self.assertTrue(first["auth_blob"].startswith("keychain-v1:"))
        data = config._SETTINGS_FILE.read_text(encoding="utf-8")
        self.assertNotIn("test-access", data)
        self.assertNotIn("test-refresh", data)
        self.assertFalse(self.documents.exists())
        with self.assertRaises(token_vault.TokenVaultError):
            token_vault.unprotect("ios", first["auth_blob"], "other@example.invalid")
        config.save_account(self.account, name="Saved")
        self.assertIn((self.account, first["auth_blob"]), self.items)
        config.save_account(self.account, auth={**self.auth, "access_token": "new"})
        self.assertNotIn((self.account, first["auth_blob"]), self.items)
        self.assertEqual(config.load_accounts()[self.account]["auth"]["access_token"], "new")
        self.assertEqual(len(self.items), 1)
        config.delete_account(self.account)
        self.assertFalse(self.items)
        self.assertFalse(config.load_accounts())

    def test_save_failure_preserves_previous_keychain_entry(self):
        config.save_account(self.account, auth=self.auth)
        original = dict(self.items)
        with patch.object(config, "_save_settings", return_value=False):
            with self.assertRaises(RuntimeError):
                config.save_account(self.account, auth={**self.auth, "access_token": "new"})
            with self.assertRaises(RuntimeError):
                config.delete_account(self.account)
        self.assertEqual(self.items, original)
        with patch.object(self.native, "store", side_effect=OSError):
            with self.assertRaises(token_vault.TokenVaultError):
                config.save_account(self.account, auth=self.auth)
        self.assertEqual(config.load_accounts()[self.account]["auth"]["access_token"], "test-access")
        config.save_account(self.account, auth=None)
        self.assertFalse(self.items)

    def test_webview_restart_restores_only_in_memory_accounts(self):
        live = SimpleNamespace(email=self.account)
        with (patch.object(config, "TEST_SERVER", False),
              patch.object(appcore.accounts, "all_accounts", return_value=[]),
              patch.object(appcore.accounts, "get", return_value=None) as in_memory,
              patch.object(appcore, "_account_payload", return_value={"account": self.account}) as payload,
              patch.object(appcore, "_bootstrap_and_register", side_effect=AssertionError)):
            config.save_account(self.account, auth=self.auth)
            listing = appcore.list_accounts()
            self.assertTrue(listing["autoRestore"])
            self.assertFalse(listing["accounts"][0]["online"])
            with self.assertRaises(appcore.ApiError) as error:
                appcore.restore_account(self.account)
            self.assertEqual(error.exception.status, 401)
            in_memory.return_value = live
            self.assertEqual(appcore.restore_account(self.account), {"account": self.account})
            payload.assert_called_once_with(live)
            for platform in ("windows", "android"):
                with patch.object(config, "PLATFORM", platform), self.assertRaises(appcore.ApiError) as denied:
                    appcore.restore_account(self.account)
                self.assertEqual(denied.exception.status, 404)

    def test_unavailable_keychain_does_not_remove_saved_profile(self):
        config.save_account(self.account, auth=self.auth, name="Saved")
        original = dict(self.items)
        with patch.object(self.native, "read", side_effect=OSError):
            saved = config.load_accounts(self.account)[self.account]
            self.assertEqual(saved["name"], "Saved")
            self.assertTrue(saved["auth_error"])
            self.assertIsNone(saved["auth"])
        self.assertEqual(self.items, original)
        self.assertFalse(config.load_accounts(self.account)[self.account]["auth_error"])

    def test_export_collects_pending_native_events(self):
        self.data.mkdir()
        pending = "返回前台 background=178.1s audio=0 ticks/maxGap native=2/177.00s"
        with (patch.object(self.native, "sample", return_value=pending),
              patch.object(logutil, "log") as log,
              patch.object(logutil, "LOG_FILE", self.data / "app.log"),
              patch.object(logutil, "_game_data_version", return_value="test")):
            path = logutil.save_developer_logs()
        log.info.assert_called_once_with("[iOS] %s", pending)
        self.assertTrue(zipfile.is_zipfile(path))
        self.assertEqual(path.parent, self.documents)
        with self.assertRaises(ValueError):
            config.set_download_directory(str(self.data))

    def test_full_ipa_only(self):
        for change in ({"format": "android-apk"}, {"fileName": "test.apk"}, {"deltas": [{}]}):
            with self.subTest(change=change), self.assertRaises(updater.UpdateError):
                updater._validate_artifact({**self.artifact(), **change}, "iOS")

    @staticmethod
    def artifact():
        return {"format": "ios-ipa", "fileName": "test.ipa", "url": "https://example.invalid/test.ipa",
                "size": 3, "sha256": hashlib.sha256(b"ipa").hexdigest()}

    def service(self, artifact):
        service = updater.UpdateService()
        platforms = {"windows": {**self.artifact(), "format": "windows-portable-zip", "fileName": "test.zip"}}
        if artifact:
            platforms["ios"] = artifact
        service._payload = service._validated_payload({
            "schema": 1, "channel": "stable", "latestVersion": "99.0.0", "minSupportedVersion": "0.0.0",
            "platforms": platforms,
        })
        return service

    def test_old_manifest_never_offers_windows_installer(self):
        service = self.service(None)
        self.assertFalse(service.status()["artifactAvailable"])
        with self.assertRaisesRegex(updater.UpdateError, "当前平台"):
            service.install()

    def test_checked_download_is_exported_without_stopping_accounts(self):
        service = self.service(self.artifact())
        self.assertFalse(service.status()["installSupported"])
        self.assertTrue(service.status()["manualDownload"])
        self.documents.mkdir()
        (self.documents / "test.ipa").write_bytes(b"existing")

        def download(request):
            self.assertEqual(str(request.url), self.artifact()["url"])
            self.assertTrue(service.status()["installing"])
            self.assertFalse(service.is_installing())
            with self.assertRaises(updater.UpdateError):
                service.install()
            return httpx.Response(200, content=b"ipa")

        with (patch.object(updater, "_http_client", return_value=httpx.Client(transport=httpx.MockTransport(download))),
              patch.object(service, "_wait_for_account_safe_point", side_effect=AssertionError),
              patch.object(service, "_prepare_update", side_effect=AssertionError)):
            result = service.install()
        self.assertEqual(result["platform"], "ios")
        self.assertEqual((self.documents / "test.ipa").read_bytes(), b"existing")
        self.assertEqual((self.documents / result["fileName"]).read_bytes(), b"ipa")
        self.assertFalse(service.status()["installing"])

    def test_bad_download_is_not_exported(self):
        service = self.service(self.artifact())
        transport = httpx.MockTransport(lambda request: httpx.Response(200, content=b"bad"))
        with (patch.object(updater, "_http_client", return_value=httpx.Client(transport=transport)),
              self.assertRaisesRegex(updater.UpdateError, "校验失败")):
            service.install()
        self.assertFalse(self.documents.exists())
        self.assertFalse(list(self.data.rglob("*.part")))
        self.assertFalse(service.status()["installing"])

    def test_separate_identity_shared_version(self):
        release, debug = info(False), info(True)
        self.assertNotEqual(release["CFBundleIdentifier"], debug["CFBundleIdentifier"])
        for target in (release, debug):
            self.assertEqual(target["CFBundleShortVersionString"], config.APP_VERSION)
            self.assertEqual(target["CFBundleVersion"], config.APP_VERSION)
            self.assertEqual(target["UIBackgroundModes"], ["audio"])
