"""Offline checks for the one configured software update server."""
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import httpx

import backend
from backend import config, updater
from backend.update_endpoint import STABLE_PATH, load_manifest_url, manifest_origin
from backend.update_security import UpdateSignatureError
from tools import publish_update


ORIGIN = "https://download.example"
STABLE = ORIGIN + STABLE_PATH
OTHER = "https://retired.example"


class UpdateEndpointTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {
            "ARK_ASSET_ROOT": str(self.root),
            "LUCIMA_UPDATE_BASE_URL": OTHER,
            "LUCIMA_UPDATE_URL": OTHER + STABLE_PATH,
        }))
        self.enterContext(patch.object(config, "get_update_channel", return_value="stable"))

    def test_frozen_desktop_uses_its_own_assets_even_with_an_inherited_root(self):
        bundle = self.root / "_internal"
        bundle.mkdir()
        (bundle / "update-endpoint.json").write_text(json.dumps({"manifestUrl": STABLE}))
        (self.root / "update-endpoint.json").write_text(json.dumps({"manifestUrl": OTHER + STABLE_PATH}))
        entry = Path(__file__).resolve().parents[1] / "desktop/run.py"
        with patch.object(sys, "frozen", True, create=True), patch.object(sys, "_MEIPASS", str(bundle), create=True), \
                patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules, {"webview": SimpleNamespace()}), \
                patch.object(backend, "server", SimpleNamespace(DEFAULT_PORT=0), create=True):
            runpy.run_path(str(entry))
            self.assertEqual(load_manifest_url(), STABLE)

    def test_source_mode_requires_the_configured_origin(self):
        os.environ.pop("ARK_ASSET_ROOT")
        os.environ.pop("LUCIMA_UPDATE_BASE_URL")
        self.assertEqual(load_manifest_url(), "")
        os.environ["LUCIMA_UPDATE_BASE_URL"] = ORIGIN
        self.assertEqual(load_manifest_url(), "")
        os.environ.pop("LUCIMA_UPDATE_URL")
        self.assertEqual(load_manifest_url(), STABLE)
        os.environ["LUCIMA_UPDATE_URL"] = STABLE
        self.assertEqual(load_manifest_url(), STABLE)

    def test_missing_endpoint_never_starts_a_network_request(self):
        service = updater.UpdateService()
        with patch.object(config, "TEST_SERVER", False), patch.object(updater, "MANIFEST_URL", load_manifest_url()), \
                patch.object(updater, "_http_client") as client, patch.object(updater.log, "warning"):
            for channel in ("stable", "preview"):
                service._channel = channel
                self.assertFalse(service.check_now())
                self.assertIn("未配置", service.status()["lastError"])
            client.assert_not_called()

    def test_packaged_endpoint_is_authoritative_and_never_uses_a_secondary_file(self):
        path = self.root / "update-endpoint.json"
        self.assertEqual(load_manifest_url(), "")
        for old in ("http://127.0.0.1/stable.json", "https://127.0.0.1/releases/stable.json",
                    ORIGIN + "/stable.json", STABLE + "?channel=old", "https://user@download.example" + STABLE_PATH,
                    ORIGIN + ":8443" + STABLE_PATH, ORIGIN + "//releases/stable.json"):
            with self.subTest(url=old):
                path.write_text(json.dumps({"manifestUrl": old}))
                self.assertEqual(load_manifest_url(), "")
        path.write_bytes(b"invalid")
        self.assertEqual(load_manifest_url(), "")
        path.write_text(json.dumps({"manifestUrl": STABLE}))
        self.assertEqual(load_manifest_url(), STABLE)
        self.assertEqual(manifest_origin(STABLE), ORIGIN)

    def test_signed_payload_must_use_one_origin_for_packages_and_deltas(self):
        service = updater.UpdateService()
        name = "release.zip"
        package = {"fileName": name, "format": "windows-portable-zip", "size": 50, "sha256": "a" * 64,
                   "url": f"{ORIGIN}/releases/1.4.0/r3/{name}"}
        delta = {**package, "fileName": "patch.zip", "format": updater.WINDOWS_FORMAT,
                 "fromVersion": "1.3.8", "url": ORIGIN + "/releases/1.4.0/r3/patch.zip"}
        package["deltas"] = [delta]
        payload = {"schema": 1, "channel": "stable", "latestVersion": "1.4.0",
                   "minSupportedVersion": "1.2.1", "platforms": {"windows": package}}
        with patch.object(updater, "MANIFEST_URL", STABLE):
            self.assertEqual(service._validated_payload(payload)["platforms"]["windows"], package)
            for item in (package, delta):
                for origin in (OTHER, ORIGIN + ".invalid", "http://download.example"):
                    with self.subTest(origin=origin, file=item["fileName"]), \
                            patch.dict(item, {"url": origin + "/releases/1.4.0/" + item["fileName"]}), \
                            self.assertRaisesRegex(updater.UpdateError, "当前更新服务器"):
                        service._validated_payload(payload)

    def test_redirect_may_stay_on_server_but_cannot_contact_another_host(self):
        requests = []

        def handler(request):
            requests.append(str(request.url))
            location = "/releases/current.json" if len(requests) == 1 else OTHER + STABLE_PATH
            return httpx.Response(302, headers={"Location": location})

        original = httpx.Client
        with patch.object(updater, "MANIFEST_URL", STABLE), patch.object(config, "get_proxy", return_value=""), \
                patch.object(httpx, "Client", side_effect=lambda **kw: original(
                    transport=httpx.MockTransport(handler), **kw)), updater._http_client() as client:
            with self.assertRaisesRegex(updater.UpdateError, "切换服务器"):
                client.get(STABLE)
        self.assertEqual(requests, [STABLE, ORIGIN + "/releases/current.json"])

    def test_bad_local_signature_cannot_trigger_fallback(self):
        preview = self.root / "preview.json"
        preview.write_bytes(b"bad signature")
        (self.root / "stable.json").write_bytes(b"other manifest")
        with self.assertRaises(UpdateSignatureError):
            publish_update.existing_manifest(preview)

    def test_publishing_rejects_conflicting_servers_before_writing_anything(self):
        for base, url in ((ORIGIN, OTHER + STABLE_PATH), (OTHER, OTHER + STABLE_PATH),
                          ("http://127.0.0.1", "http://127.0.0.1/stable.json")):
            args = ["publish_update", "--base-url", base, "--update-url", url, "--output-dir", str(self.root)]
            with self.subTest(base=base), patch.dict(os.environ, {"LUCIMA_UPDATE_BASE_URL": ORIGIN}), \
                    patch.object(sys, "argv", args), self.assertRaises(SystemExit):
                publish_update.main()
            self.assertEqual(list(self.root.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
