import unittest
from unittest.mock import MagicMock

import requests

from toon_root.unifi_client import (
    CLOUD_API_BASE_URL,
    UniFiAPIError,
    UniFiClient,
    extract_resource_id,
    format_console_label,
)


def _mock_response(status_code: int = 200, json_data=None, text: str = "") -> MagicMock:
    resp = MagicMock(spec=requests.Response)
    resp.status_code = status_code
    resp.ok = 200 <= status_code < 300
    resp.text = text
    if json_data is None:
        resp.json.side_effect = ValueError("No JSON")
    else:
        resp.json.return_value = json_data
    return resp


class UniFiClientTests(unittest.TestCase):
    def test_extract_resource_id_variants(self):
        self.assertEqual(extract_resource_id({"id": "abc"}), "abc")
        self.assertEqual(extract_resource_id({"_id": "xyz"}), "xyz")
        self.assertEqual(extract_resource_id({"data": {"id": "nested"}}), "nested")
        self.assertEqual(extract_resource_id({"data": [{"_id": "list-id"}]}), "list-id")
        self.assertIsNone(extract_resource_id(None))

    def test_list_sites_handles_pagination(self):
        session = MagicMock(spec=requests.Session)
        session.request.side_effect = [
            _mock_response(
                200,
                {
                    "offset": 0,
                    "limit": 100,
                    "totalCount": 2,
                    "data": [{"id": "site-1", "name": "Default"}],
                },
            ),
            _mock_response(
                200,
                {
                    "offset": 1,
                    "limit": 100,
                    "totalCount": 2,
                    "data": [{"id": "site-2", "name": "Lab"}],
                },
            ),
        ]
        client = UniFiClient("192.168.1.1", "secret-key", verify_ssl=False, session=session)
        sites = client.list_sites()
        self.assertEqual([s["id"] for s in sites], ["site-1", "site-2"])
        self.assertEqual(
            session.request.call_args_list[0].kwargs["url"],
            "https://192.168.1.1/proxy/network/integration/v1/sites",
        )

    def test_create_vlan_network_uses_ucg_ultra_schema_and_falls_back_on_400(self):
        session = MagicMock(spec=requests.Session)
        session.request.side_effect = [
            _mock_response(400, {"message": "Unknown field dnsServerIpAddresses"}),
            _mock_response(201, {"id": "net-99", "name": "ToonRoot"}),
        ]
        client = UniFiClient("https://192.168.1.1", "key", session=session)
        res = client.create_vlan_network("site-1", "ToonRoot", 99, "192.168.99.1/24", "192.168.99.10")
        self.assertEqual(res["id"], "net-99")
        self.assertEqual(session.request.call_count, 2)

        first_payload = session.request.call_args_list[0].kwargs["json"]
        self.assertEqual(first_payload["vlanId"], 99)
        self.assertEqual(
            first_payload["ipv4Configuration"]["dhcpConfiguration"]["startIp"],
            "192.168.99.20",
        )
        self.assertEqual(
            first_payload["ipv4Configuration"]["dhcpConfiguration"]["dnsServerIpAddresses"],
            ["192.168.99.10"],
        )

    def test_create_wifi_broadcast_uses_ucg_ultra_schema_and_falls_back_on_422(self):
        session = MagicMock(spec=requests.Session)
        session.request.side_effect = [
            _mock_response(422, {"message": "Validation failed"}),
            _mock_response(200, {"id": "wifi-1", "name": "Toon-Root-Lab"}),
        ]
        client = UniFiClient("https://192.168.1.1", "key", session=session)
        res = client.create_wifi_broadcast(
            "site-1", "Toon-Root-Lab", "ToonRoot2026!", network_id="net-99", frequencies_ghz=(2.4,)
        )
        self.assertEqual(res["id"], "wifi-1")

        first_payload = session.request.call_args_list[0].kwargs["json"]
        self.assertEqual(first_payload["network"], {"type": "SPECIFIC", "networkId": "net-99"})
        self.assertEqual(first_payload["broadcastingFrequenciesGHz"], [2.4])
        self.assertEqual(first_payload["securityConfiguration"]["type"], "WPA2_PERSONAL")

    def test_api_errors_include_status_and_ucg_details(self):
        session = MagicMock(spec=requests.Session)
        session.request.return_value = _mock_response(401, {"message": "Invalid API Key"})
        client = UniFiClient("https://192.168.1.1", "bad-key", session=session)
        with self.assertRaises(UniFiAPIError) as ctx:
            client.list_sites()
        self.assertEqual(ctx.exception.status_code, 401)
        self.assertIn("Invalid API Key", str(ctx.exception))
        self.assertIn("X-API-Key", str(ctx.exception))

    def test_cleanup_test_resources_fallback_by_name_deletes_wifi_first(self):
        session = MagicMock(spec=requests.Session)
        call_order: list[tuple[str, str]] = []

        def fake_request(method, url, **kwargs):
            call_order.append((method, url))
            if method == "GET" and url.endswith("/wifi/broadcasts"):
                return _mock_response(200, {"data": [{"id": "w-1", "name": "Toon-Root-Lab"}], "totalCount": 1})
            if method == "GET" and url.endswith("/networks"):
                return _mock_response(200, {"data": [{"id": "n-1", "name": "ToonRoot"}], "totalCount": 1})
            return _mock_response(204, {})

        session.request.side_effect = fake_request
        client = UniFiClient("https://192.168.1.1", "key", session=session)
        removed = client.cleanup_test_resources(
            "site-1", ssid_name="Toon-Root-Lab", vlan_name="ToonRoot"
        )
        self.assertEqual(
            removed,
            {
                "wifi_ids": ["w-1"],
                "restored_wifi_ids": [],
                "network_ids": ["n-1"],
                "errors": [],
                "remaining_wifi": False,
                "remaining_network": False,
            },
        )

        delete_urls = [url for m, url in call_order if m == "DELETE"]
        self.assertEqual(
            delete_urls,
            [
                "https://192.168.1.1/proxy/network/integration/v1/sites/site-1/wifi/broadcasts/w-1",
                "https://192.168.1.1/proxy/network/integration/v1/sites/site-1/networks/n-1",
            ],
        )

    def test_find_conflicts_detects_existing_vlan_name_and_ssid(self):
        session = MagicMock(spec=requests.Session)
        session.request.side_effect = [
            _mock_response(200, {"data": [{"id": "n-1", "name": "ToonRoot", "vlanId": 99}], "totalCount": 1}),
            _mock_response(200, {"data": [{"id": "w-1", "name": "Toon-Root-Lab"}], "totalCount": 1}),
        ]
        client = UniFiClient("https://192.168.1.1", "key", session=session)
        conflicts = client.find_conflicts("site-1", vlan_id=99, vlan_name="ToonRoot", ssid_name="Toon-Root-Lab")
        self.assertEqual(len(conflicts), 2)
        self.assertIn("VLAN ID 99", conflicts[0])
        self.assertIn("Toon-Root-Lab", conflicts[1])

    def test_update_existing_wifi_and_restore_on_cleanup(self):
        session = MagicMock(spec=requests.Session)
        calls: list[tuple[str, str, dict | None]] = []

        def fake_request(method, url, **kwargs):
            calls.append((method, url, kwargs.get("json")))
            if method == "GET":
                return _mock_response(
                    200,
                    {
                        "id": "w-existing",
                        "type": "STANDARD",
                        "name": "IoT-Net",
                        "enabled": True,
                        "broadcastingFrequenciesGHz": [2.4, 5.0],
                        "network": {"type": "SPECIFIC", "networkId": "net-orig"},
                        "securityConfiguration": {"type": "WPA2_PERSONAL", "passphrase": "[REDACTED]"},
                        "metadata": {"origin": "USER"},
                    },
                )
            return _mock_response(200, {"id": "w-existing", "name": "IoT-Net"})

        session.request.side_effect = fake_request
        client = UniFiClient("https://192.168.1.1", "key", session=session)

        snap = client.get_wifi_broadcast("site-1", "w-existing")
        client.update_wifi_broadcast(
            "site-1",
            "w-existing",
            "IoT-Net",
            passphrase="TempPassword123",
            network_id="net-99",
            frequencies_ghz=(2.4,),
            base_config=snap,
        )
        put_payload = calls[1][2]
        assert put_payload is not None
        self.assertEqual(put_payload["network"], {"type": "SPECIFIC", "networkId": "net-99"})
        self.assertEqual(put_payload["securityConfiguration"]["passphrase"], "TempPassword123")
        self.assertNotIn("metadata", put_payload)

        # Cleanup must restore original Wi-Fi via PUT before deleting temporary VLAN (and NEVER delete w-existing!)
        calls.clear()
        res = client.cleanup_test_resources(
            "site-1",
            network_id="net-99",
            restore_wifi=("w-existing", snap),
        )
        self.assertEqual(
            res,
            {
                "wifi_ids": [],
                "restored_wifi_ids": ["w-existing"],
                "network_ids": ["net-99"],
                "errors": [],
                "remaining_wifi": False,
                "remaining_network": False,
            },
        )
        self.assertEqual([(m, u.split("/sites/site-1")[1]) for m, u, _ in calls], [
            ("PUT", "/wifi/broadcasts/w-existing"),
            ("DELETE", "/networks/net-99"),
        ])
        restore_payload = calls[0][2]
        assert restore_payload is not None
        self.assertEqual(restore_payload["network"], {"type": "SPECIFIC", "networkId": "net-orig"})
        self.assertNotIn("passphrase", restore_payload.get("securityConfiguration", {}))

    def test_cloud_connector_list_consoles_and_routing(self):
        session = MagicMock(spec=requests.Session)
        session.request.side_effect = [
            _mock_response(
                200,
                {
                    "data": [
                        {
                            "id": "console-1",
                            "ipAddress": "192.168.0.1",
                            "reportedState": {"hostname": "UCG-Ultra-Thuis", "state": "connected"},
                        }
                    ],
                    "nextToken": "page-2",
                },
            ),
            _mock_response(
                200,
                {
                    "data": [
                        {
                            "id": "console-2",
                            "ipAddress": "10.0.0.1",
                            "reportedState": {"hostname": "UDM-Kantoor", "state": "connected"},
                        }
                    ],
                    "nextToken": None,
                },
            ),
            _mock_response(200, {"data": [{"id": "site-xyz", "name": "Default"}], "totalCount": 1}),
        ]

        client = UniFiClient(CLOUD_API_BASE_URL, "cloud-key", verify_ssl=False, session=session)
        self.assertTrue(client.verify_ssl)
        consoles = client.list_consoles()
        self.assertEqual([c["id"] for c in consoles], ["console-1", "console-2"])
        cid, lbl = format_console_label(consoles[0])
        self.assertEqual(cid, "console-1")
        self.assertIn("UCG-Ultra-Thuis", lbl)

        client.console_id = "console-1"
        sites = client.list_sites()
        self.assertEqual(sites[0]["id"], "site-xyz")
        self.assertEqual(
            session.request.call_args_list[2].kwargs["url"],
            "https://api.ui.com/v1/connector/consoles/console-1/proxy/network/integration/v1/sites",
        )

    def test_update_wifi_broadcast_without_passphrase_gives_clear_hint_on_422(self):
        session = MagicMock(spec=requests.Session)
        session.request.return_value = _mock_response(422, {"message": "passphrase required"})
        client = UniFiClient("https://192.168.1.1", "key", session=session)
        with self.assertRaises(UniFiAPIError) as ctx:
            client.update_wifi_broadcast(
                "site-1",
                "w-1",
                "ExistingSSID",
                passphrase=None,
                network_id="net-99",
                base_config={"id": "w-1", "type": "STANDARD", "name": "ExistingSSID"},
            )
        self.assertIn("Wi-Fi wachtwoord", str(ctx.exception))

    def test_update_vlan_dhcp_dns_updates_and_falls_back_on_400(self):
        session = MagicMock(spec=requests.Session)
        session.request.side_effect = [
            _mock_response(
                200,
                {
                    "id": "net-99",
                    "name": "ToonRoot",
                    "vlanId": 99,
                    "ipv4Configuration": {
                        "subnet": "192.168.99.1/24",
                        "dhcpConfiguration": {
                            "enabled": True,
                            "startIp": "192.168.99.20",
                            "stopIp": "192.168.99.250",
                            "dnsServerIpAddresses": ["192.168.99.10"],
                        },
                    },
                },
            ),
            _mock_response(400, {"message": "unknown field dnsServerIpAddresses"}),
            _mock_response(200, {"id": "net-99"}, text='{"id": "net-99"}'),
        ]
        client = UniFiClient("https://192.168.1.1", "key", session=session)
        res = client.update_vlan_dhcp_dns("site-1", "net-99", "192.168.99.20")
        self.assertEqual(res["id"], "net-99")
        put_payload = session.request.call_args_list[2].kwargs["json"]
        self.assertEqual(
            put_payload["ipv4Configuration"]["dhcpConfiguration"]["dnsServerIps"],
            ["192.168.99.20"],
        )

    def test_cleanup_handles_404_idempotently_and_continues_on_partial_failure(self):
        session = MagicMock(spec=requests.Session)
        session.request.side_effect = [
            _mock_response(500, {"message": "wifi delete temp error"}),
            _mock_response(404, {"message": "not found"}),
        ]
        client = UniFiClient("https://192.168.1.1", "key", session=session)
        res = client.cleanup_test_resources("site-1", wifi_id="w-1", network_id="net-99")
        self.assertTrue(res["remaining_wifi"])
        self.assertFalse(res["remaining_network"])
        self.assertEqual(res["network_ids"], ["net-99"])
        self.assertEqual(len(res["errors"]), 1)

    def test_invalid_json_response_raises_clean_unifi_api_error(self):
        session = MagicMock(spec=requests.Session)
        bad_resp = _mock_response(200, text="<html>Bad Gateway</html>")
        bad_resp.json.side_effect = ValueError("Expecting value")
        session.request.return_value = bad_resp
        client = UniFiClient("https://192.168.1.1", "key", session=session)
        with self.assertRaises(UniFiAPIError) as ctx:
            client.list_sites()
        self.assertIn("Ongeldig JSON-antwoord", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
