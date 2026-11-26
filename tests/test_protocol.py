import base64
import json
import unittest
import xml.etree.ElementTree as ET

from toon_root.protocol import (
    make_activation_info_response,
    make_check_firmware,
    make_fake_jwt,
    make_register_response,
    make_token_body,
    make_upgrade_response,
    parse_boxtalk_xml,
)


class ProtocolTests(unittest.TestCase):
    def test_make_fake_jwt_and_token_body(self):
        token = make_fake_jwt(now=1700000000)
        parts = token.split(".")
        self.assertEqual(len(parts), 3)
        padded = parts[1] + "=" * (-len(parts[1]) % 4)
        claims = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))
        self.assertEqual(claims["iat"], 1700000000)
        self.assertEqual(claims["exp"], 1700000060)
        self.assertEqual(claims["agreements"], ["SoftwareUpdates"])

        body = json.loads(make_token_body(now=1700000000))
        self.assertEqual(body["token_type"], "Bearer")
        self.assertIn("access_token", body)

    def test_parse_boxtalk_xml_valid_and_malformed(self):
        xml = (
            '<action xmlns:u="http://schema.homeautomationeurope.com/quby" '
            'class="request" commonname="eneco-001-123456" requestid="REQ-42">'
            "<u:GetUpgrade/></action>"
        )
        cn, rid, action = parse_boxtalk_xml(xml)
        self.assertEqual(cn, "eneco-001-123456")
        self.assertEqual(rid, "REQ-42")
        self.assertEqual(action, "GetUpgrade")

        malformed = '<action commonname="toon99" requestid="7"><u:RegisterQuby>'
        cn2, rid2, action2 = parse_boxtalk_xml(malformed)
        self.assertEqual(cn2, "toon99")
        self.assertEqual(rid2, "7")
        self.assertEqual(action2, "RegisterQuby")

    def test_xml_builders_produce_valid_escaped_xml(self):
        tricky_cn = 'eneco-"test"&<1>'
        tricky_rid = 'rid"9'

        for xml_str in (
            make_check_firmware(tricky_cn),
            make_upgrade_response(tricky_cn, tricky_rid, "192.168.99.10", 8081),
            make_activation_info_response(tricky_cn, tricky_rid),
            make_register_response(tricky_cn, tricky_rid),
        ):
            root = ET.fromstring(xml_str)
            self.assertEqual(root.attrib["destcommonname"], tricky_cn)

        upg_xml = make_upgrade_response("toon1", "55", "192.168.99.10", 8081)
        self.assertIn("http://192.168.99.10:8081/payload.sh", upg_xml)
        self.assertIn("<DoUpgrade>true</DoUpgrade>", upg_xml)


if __name__ == "__main__":
    unittest.main()
