import hashlib
import json
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from toon_root.http_servers import (
    BUNDLED_ASSETS,
    MAX_REQUEST_BODY_BYTES,
    PAYLOAD_BASE_URL_TOKEN,
    ToonRootRuntime,
)


class HttpServersTests(unittest.TestCase):
    def test_service_center_and_payload_dispatch(self):
        logs: list[str] = []
        statuses: list[str] = []
        events: list[tuple[str, str]] = []

        runtime = ToonRootRuntime(
            laptop_ip="192.168.99.10",
            payload_port=8081,
            payload_cmd="killall -9 qt-gui",
            log_fn=logs.append,
            status_fn=statuses.append,
            on_event_fn=lambda ev, det: events.append((ev, det)),
            listen_ip="127.0.0.1",
            service_center_port=0,
        )

        # 1. SelfTest does not mutate Toon progress state or events
        code, _, data = runtime.dispatch_service_center(
            "GET", "/device-token-service/token", "", "127.0.0.1", is_selftest=True
        )
        self.assertEqual(code, 200)
        self.assertIn("access_token", json.loads(data.decode("utf-8")))
        self.assertEqual(events, [])

        # 2. Token endpoint (real)
        code, _, data = runtime.dispatch_service_center(
            "POST", "/device-token-service/token", "", "192.168.99.77"
        )
        self.assertEqual(code, 200)
        self.assertIn("access_token", json.loads(data.decode("utf-8")))

        # 3. Activation info + RegisterQuby
        act_xml = (
            '<action class="request" commonname="eneco-001-999" requestid="12">'
            "<u:getInformationForActivationCode/></action>"
        )
        code, _, data = runtime.dispatch_service_center("POST", "/hcb_config", act_xml, "192.168.99.77")
        self.assertEqual(code, 200)
        self.assertIn("<Success>true</Success>", data.decode("utf-8"))
        self.assertEqual(runtime.commonname, "eneco-001-999")

        reg_xml = '<action class="request" commonname="eneco-001-999" requestid="13"><u:RegisterQuby/></action>'
        code, _, data = runtime.dispatch_service_center("POST", "/hcb_config", reg_xml, "192.168.99.77")
        self.assertEqual(code, 200)
        self.assertIn("<Status>IN_SUPPLY</Status>", data.decode("utf-8"))

        # 4. GetUpgrade injection
        upg_xml = '<action class="request" commonname="eneco-001-999" requestid="14"><u:GetUpgrade/></action>'
        code, _, data = runtime.dispatch_service_center("POST", "/hcb_config", upg_xml, "192.168.99.77")
        self.assertEqual(code, 200)
        self.assertIn("http://192.168.99.10:8081/payload.sh", data.decode("utf-8"))
        self.assertTrue(runtime.upgrade_sent)

        # 5. Generic Boxtalk action -> CheckFirmwareUpdate
        bt_xml = '<action class="request" commonname="eneco-001-999" requestid="15"><u:Ping/></action>'
        code, _, data = runtime.dispatch_service_center("POST", "/hcb_config", bt_xml, "192.168.99.77")
        self.assertEqual(code, 200)
        self.assertIn("<Version>99.99.99</Version>", data.decode("utf-8"))

        # 6. Payload endpoint (CRLF -> LF en __PAYLOAD_BASE_URL__ substitutie)
        runtime.payload_cmd = f"#!/bin/sh\r\ncurl {PAYLOAD_BASE_URL_TOKEN}/assets/toon_apply_root.sh\r\n"
        code, ctype, data = runtime.dispatch_payload("/payload.sh", "192.168.99.77")
        self.assertEqual(code, 200)
        self.assertIn("text/x-shellscript", ctype)
        rendered = data.decode("utf-8")
        self.assertNotIn("\r", rendered)
        self.assertIn("http://192.168.99.10:8081/assets/toon_apply_root.sh", rendered)
        self.assertTrue(runtime.payload_delivered)

        # 7. Gebundelde assets (dropbear, toon_apply_root.sh, tsc_helper.sh, toonstore, cacert) en path-traversal blokkade
        asset_bytes: dict[str, bytes] = {}
        for asset_name in BUNDLED_ASSETS:
            acode, actype, adata = runtime.dispatch_payload(f"/assets/{asset_name}", "192.168.99.77")
            self.assertEqual(acode, 200, msg=f"Asset ontbreekt: {asset_name}")
            self.assertGreater(len(adata), 2, msg=f"Asset te klein: {asset_name}")
            asset_bytes[asset_name] = adata
            if asset_name.endswith(".sh"):
                self.assertIn("text/x-shellscript", actype)
                self.assertNotIn(b"\r", adata)
                text_sh = adata.decode("utf-8")
                self.assertTrue(text_sh.startswith("#!/bin/sh\n"))
                self.assertNotIn("[[", text_sh)

        self.assertIn("tsc_helper.sh", asset_bytes["toon_apply_root.sh"].decode("utf-8"))
        self.assertIn("install_extra_ui_app", asset_bytes["toon_apply_root.sh"].decode("utf-8"))
        self.assertIn("trigger_extra_ui_switch", asset_bytes["toon_apply_root.sh"].decode("utf-8"))
        self.assertIn("update_nxt_sensors", asset_bytes["tsc_helper.sh"].decode("utf-8"))
        self.assertIn(b"BEGIN CERTIFICATE", asset_bytes["cacert.pem"])
        self.assertEqual(asset_bytes["freetoon-version.txt"].decode("utf-8").strip(), "1.0.9")
        self.assertEqual(asset_bytes["retoon-version.txt"].decode("utf-8").strip(), "1.0.18")

        # Firmware resources-<arch>-<ver>.zip cache/proxy test + ongeldige bestandsnamen blokkeren
        with tempfile.TemporaryDirectory() as tmpdir, patch(
            "toon_root.http_servers.CACHE_DIR", Path(tmpdir)
        ), patch("toon_root.http_servers.requests.get") as mock_get:
            fake_zip = MagicMock(status_code=200, content=b"PK\x03\x04dummyzip")
            mock_get.return_value = fake_zip
            zcode, ztype, zdata = runtime.dispatch_payload("/assets/resources-nxt-5.49.16.zip", "192.168.99.77")
            self.assertEqual(zcode, 200)
            self.assertEqual(ztype, "application/zip")
            self.assertEqual(zdata, b"PK\x03\x04dummyzip")
            self.assertTrue((Path(tmpdir) / "resources-nxt-5.49.16.zip").is_file())
            # Tweede aanvraag komt uit lokale cache zonder nieuw netwerkverzoek
            zcode2, _, zdata2 = runtime.dispatch_payload("/assets/resources-nxt-5.49.16.zip", "192.168.99.77")
            self.assertEqual(zcode2, 200)
            self.assertEqual(zdata2, b"PK\x03\x04dummyzip")
            mock_get.assert_called_once()

        bad_code, _, _ = runtime.dispatch_payload("/assets/../gui.py", "192.168.99.77")
        self.assertEqual(bad_code, 404)

    def test_validate_content_length(self):
        self.assertEqual(ToonRootRuntime.validate_content_length(None)[:2], (True, 0))
        self.assertEqual(ToonRootRuntime.validate_content_length("256")[:2], (True, 256))
        self.assertEqual(ToonRootRuntime.validate_content_length("abc")[0:3], (False, 0, 400))
        self.assertEqual(ToonRootRuntime.validate_content_length("-5")[0:3], (False, 0, 400))
        self.assertEqual(
            ToonRootRuntime.validate_content_length(str(MAX_REQUEST_BODY_BYTES + 1))[0:3],
            (False, 0, 413),
        )

    def test_start_and_stop_lifecycle_and_rollback(self):
        runtime = ToonRootRuntime(
            laptop_ip="127.0.0.1",
            payload_port=0,
            payload_cmd="echo hi",
            log_fn=lambda _: None,
            status_fn=lambda _: None,
            listen_ip="127.0.0.1",
            service_center_port=0,
        )
        runtime.start()
        try:
            self.assertTrue(runtime.is_running)
            self.assertIsNotNone(runtime.bound_sc_port)
            self.assertIsNotNone(runtime.bound_payload_port)
            runtime.update_payload_cmd("echo live-update")
            self.assertIn("echo live-update", runtime.render_payload_script())
        finally:
            runtime.stop()

        self.assertFalse(runtime.is_running)

        self.assertIsNone(runtime.bound_sc_port)
        self.assertIsNone(runtime.bound_payload_port)

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as blocker:
            blocker.bind(("127.0.0.1", 0))
            blocker.listen(1)
            busy_port = blocker.getsockname()[1]

            runtime_conflict = ToonRootRuntime(
                laptop_ip="127.0.0.1",
                payload_port=busy_port,
                payload_cmd="echo hi",
                log_fn=lambda _: None,
                status_fn=lambda _: None,
                listen_ip="127.0.0.1",
                service_center_port=0,
            )
            with self.assertRaises(OSError):
                runtime_conflict.start()

            self.assertIsNone(runtime_conflict.bound_sc_port)
            self.assertIsNone(runtime_conflict.bound_payload_port)


if __name__ == "__main__":
    unittest.main()
