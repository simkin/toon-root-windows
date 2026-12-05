import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch
import zipfile

import requests

from toon_root.updater import (
    check_for_app_update,
    is_newer_version,
    parse_version_tuple,
    perform_app_upgrade,
)


class UpdaterTests(unittest.TestCase):
    def test_version_parsing_and_comparison(self):
        self.assertEqual(parse_version_tuple("v1.0.4"), (1, 0, 4))
        self.assertEqual(parse_version_tuple("1.2.10"), (1, 2, 10))
        self.assertEqual(parse_version_tuple("bad"), ())
        self.assertTrue(is_newer_version("v1.0.10", "1.0.4"))
        self.assertTrue(is_newer_version("1.1", "1.0.9"))
        self.assertFalse(is_newer_version("v1.0.4", "1.0.4"))
        self.assertFalse(is_newer_version("1.0.3", "1.0.4"))
        self.assertFalse(is_newer_version("invalid", "1.0.4"))

    def test_check_for_app_update_handles_newer_current_and_errors(self):
        resp_new = MagicMock()
        resp_new.raise_for_status = lambda: None
        resp_new.json.return_value = {
            "tag_name": "v1.0.5",
            "html_url": "https://github.com/simkin/toon-root-windows/releases/tag/v1.0.5",
            "zipball_url": "https://api.github.com/repos/simkin/toon-root-windows/zipball/v1.0.5",
            "published_at": "2026-12-02T10:00:00Z",
            "body": "Nieuwe fixes",
        }
        with patch("toon_root.updater.requests.get", return_value=resp_new):
            res = check_for_app_update("1.0.4")
        self.assertTrue(res.ok)
        self.assertTrue(res.update_available)
        self.assertEqual(res.latest_version, "1.0.5")
        self.assertEqual(res.published_at, "2026-12-02")

        with patch("toon_root.updater.requests.get", return_value=resp_new):
            same = check_for_app_update("1.0.5")
        self.assertTrue(same.ok)
        self.assertFalse(same.update_available)

        err_resp = MagicMock(status_code=429)
        http_err = MagicMock()
        http_err.raise_for_status.side_effect = requests.HTTPError("429", response=err_resp)
        with patch("toon_root.updater.requests.get", return_value=http_err):
            rl = check_for_app_update("1.0.4")
        self.assertFalse(rl.ok)
        self.assertIn("rate-limit", rl.message)

    def test_perform_app_upgrade_zip_and_security_guards(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root_dir = Path(tmpdir)
            (root_dir / "toon_root").mkdir()
            (root_dir / "toon_root_windows.py").write_text("# old", encoding="utf-8")
            (root_dir / "toon_root" / "__init__.py").write_text('__version__ = "1.0.3"\n', encoding="utf-8")

            # Onveilige niet-GitHub URL geweigerd
            bad_url_ok, bad_url_msg = perform_app_upgrade(root_dir, "http://evil.invalid/bad.zip")
            self.assertFalse(bad_url_ok)
            self.assertIn("Ongeldige download-URL", bad_url_msg)

            # ZipSlip (../evil.txt) wordt geblokkeerd
            evil_buf = io.BytesIO()
            with zipfile.ZipFile(evil_buf, "w") as zf:
                zf.writestr("../evil.txt", "boom")
            evil_resp = MagicMock(content=evil_buf.getvalue())
            evil_resp.raise_for_status = lambda: None
            with patch("toon_root.updater.requests.get", return_value=evil_resp):
                slip_ok, slip_msg = perform_app_upgrade(
                    root_dir, "https://api.github.com/repos/simkin/toon-root-windows/zipball/v1.0.5"
                )
            self.assertFalse(slip_ok)
            self.assertIn("Onveilig pad", slip_msg)

            # Geldige release-ZIP werkt bestanden schoon bij
            good_buf = io.BytesIO()
            prefix = "simkin-toon-root-windows-abc123"
            with zipfile.ZipFile(good_buf, "w") as zf:
                zf.writestr(f"{prefix}/toon_root_windows.py", "# new")
                zf.writestr(f"{prefix}/toon_root/__init__.py", '__version__ = "1.0.5"\n')
            good_resp = MagicMock(content=good_buf.getvalue())
            good_resp.raise_for_status = lambda: None
            with patch("toon_root.updater.requests.get", return_value=good_resp):
                ok, msg = perform_app_upgrade(
                    root_dir,
                    "https://api.github.com/repos/simkin/toon-root-windows/zipball/v1.0.5",
                    expected_tag="1.0.5",
                )
            self.assertTrue(ok, msg)
            self.assertEqual((root_dir / "toon_root_windows.py").read_text(encoding="utf-8"), "# new")
            self.assertIn("1.0.5", (root_dir / "toon_root" / "__init__.py").read_text(encoding="utf-8"))

            # Git-map zonder 'git' in PATH valt schoon terug op standalone ZIP-upgrade
            (root_dir / ".git").mkdir()
            zip_fb_buf = io.BytesIO()
            with zipfile.ZipFile(zip_fb_buf, "w") as zf:
                zf.writestr(f"{prefix}/toon_root_windows.py", "# standalone-zip")
                zf.writestr(f"{prefix}/toon_root/__init__.py", '__version__ = "1.0.6"\n')
            zip_fb_resp = MagicMock(content=zip_fb_buf.getvalue())
            zip_fb_resp.raise_for_status = lambda: None
            with patch("toon_root.updater.shutil.which", return_value=None), patch(
                "toon_root.updater.requests.get", return_value=zip_fb_resp
            ):
                fb_ok, fb_msg = perform_app_upgrade(
                    root_dir,
                    "https://api.github.com/repos/simkin/toon-root-windows/zipball/v1.0.6",
                    expected_tag="1.0.6",
                )
            self.assertTrue(fb_ok, fb_msg)
            self.assertEqual((root_dir / "toon_root_windows.py").read_text(encoding="utf-8"), "# standalone-zip")

            # Git-installatie met 'git' én lokale wijzigingen wordt geweigerd (niet overschrijven)
            dirty_proc = MagicMock(returncode=0, stdout=" M toon_root/gui.py\n", stderr="")
            with patch("toon_root.updater.shutil.which", return_value="git"), patch(
                "toon_root.updater.subprocess.run", return_value=dirty_proc
            ):
                git_ok, git_msg = perform_app_upgrade(root_dir, "")
            self.assertFalse(git_ok)
            self.assertIn("lokale wijzigingen", git_msg)


if __name__ == "__main__":
    unittest.main()
