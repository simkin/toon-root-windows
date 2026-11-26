import json
import os
import tempfile
import unittest
from pathlib import Path

from toon_root.profile_store import SiteProfile, SiteProfileStore, dpapi_decrypt, dpapi_encrypt


class ProfileStoreTests(unittest.TestCase):
    def test_windows_dpapi_roundtrip(self):
        if os.name != "nt":
            self.skipTest("DPAPI alleen op Windows")
        secret = "unifi-secret-api-key-abc123"
        enc = dpapi_encrypt(secret)
        self.assertTrue(enc)
        self.assertNotIn(secret, enc)
        self.assertEqual(dpapi_decrypt(enc), secret)
        self.assertEqual(dpapi_encrypt(""), "")
        self.assertEqual(dpapi_decrypt(""), "")

    def test_store_upsert_autosave_delete_key_and_delete_profile(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store_path = str(Path(tmpdir) / "profiles.json")
            store = SiteProfileStore(path=store_path)

            prof = SiteProfile(
                name="Klant Jansen",
                connection_mode="cloud",
                unifi_url="https://api.ui.com",
                console_id="console-999",
                site_id="site-uuid-1",
                vlan_id="99",
                subnet="192.168.99.1/24",
                ssid="Toon-Jansen",
            )
            saved = store.upsert_profile(prof, api_key="secret-jansen-key")
            self.assertTrue(saved.has_saved_key)
            self.assertEqual(store.last_profile, "Klant Jansen")

            # Raw JSON on disk must NOT contain plaintext API key
            raw_text = Path(store_path).read_text(encoding="utf-8")
            self.assertNotIn("secret-jansen-key", raw_text)

            # Reload from disk
            store2 = SiteProfileStore(path=store_path)
            self.assertEqual(store2.list_profile_names(), ["Klant Jansen"])
            self.assertEqual(store2.get_api_key("Klant Jansen"), "secret-jansen-key")
            loaded = store2.get_profile("Klant Jansen")
            assert loaded is not None
            self.assertEqual(loaded.connection_mode, "cloud")
            self.assertEqual(loaded.console_id, "console-999")
            self.assertEqual(loaded.site_id, "site-uuid-1")

            # Delete only the API key (profile metadata remains)
            self.assertTrue(store2.delete_api_key("Klant Jansen"))
            self.assertFalse(store2.delete_api_key("Klant Jansen"))
            store3 = SiteProfileStore(path=store_path)
            self.assertEqual(store3.get_api_key("Klant Jansen"), "")
            self.assertIsNotNone(store3.get_profile("Klant Jansen"))

            # Delete entire profile
            self.assertTrue(store3.delete_profile("Klant Jansen"))
            self.assertEqual(store3.list_profile_names(), [])
            self.assertFalse(store3.delete_profile("Onbekend"))

            # Verify JSON file remains valid
            data = json.loads(Path(store_path).read_text(encoding="utf-8"))
            self.assertEqual(data["profiles"], {})


if __name__ == "__main__":
    unittest.main()
