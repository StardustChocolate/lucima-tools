"""Check local verification using temporary files and generated test values."""
import json
from pathlib import Path
import secrets
import tempfile
import unittest
from unittest.mock import patch

from backend import config, dev_access


class DeveloperAccessTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = root / "dev-access.local.json"
        self.enterContext(patch.object(dev_access, "VERIFIER_FILE", self.path))
        self.enterContext(patch.object(dev_access, "_ITERATIONS", 1000))

    def test_missing_or_invalid_configuration_denies_unlock(self):
        self.assertFalse(config.check_dev_pass("example"))
        for content in (b"{", b"null", b"{}", b'{"version":1,"salt":null}',
                        b'{"version":1,"salt":"","digest":""}', b'{"version":2}'):
            self.path.write_bytes(content)
            self.assertFalse(config.check_dev_pass("example"))

    def test_verifier_never_stores_the_passphrase_and_uses_a_fresh_salt(self):
        phrase = "测试-" + secrets.token_urlsafe(24)
        dev_access.save_verifier(phrase)
        record = json.loads(self.path.read_bytes())
        self.assertEqual(set(record), {"version", "salt", "digest"})
        self.assertNotIn(phrase, str(record))
        self.assertTrue(config.check_dev_pass(f" {phrase}  "))
        for invalid in (None, "", " ", 123, phrase + ".", phrase[:-1]):
            self.assertFalse(config.check_dev_pass(invalid))
        dev_access.save_verifier(phrase)
        self.assertNotEqual(record["salt"], json.loads(self.path.read_bytes())["salt"])

    def test_changing_local_configuration_replaces_only_the_old_verifier(self):
        old, new = secrets.token_urlsafe(), secrets.token_urlsafe()
        dev_access.save_verifier(old)
        with self.assertRaises(ValueError):
            dev_access.save_verifier("  ")
        self.assertTrue(config.check_dev_pass(old))
        dev_access.save_verifier(new)
        self.assertFalse(config.check_dev_pass(old))
        self.assertTrue(config.check_dev_pass(new))
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])


if __name__ == "__main__":
    unittest.main()
