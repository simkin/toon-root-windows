import socket
import struct
import threading
import unittest

from toon_root.dns_server import (
    QTYPE_A,
    QTYPE_AAAA,
    RCODE_NOERROR,
    RCODE_SERVFAIL,
    LocalDNSServer,
    build_a_reply,
    is_self_loop_upstream,
    parse_dns_query,
)


def _encode_qname(domain: str) -> bytes:
    parts = [p.encode("ascii") for p in domain.strip(".").split(".") if p]
    return b"".join(bytes([len(p)]) + p for p in parts) + b"\x00"


def _make_dns_query(domain: str, qtype: int = QTYPE_A, tx_id: int = 0x1234) -> bytes:
    header = struct.pack("!HHHHHH", tx_id, 0x0100, 1, 0, 0, 0)
    question = _encode_qname(domain) + struct.pack("!HH", qtype, 1)
    return header + question


class DnsServerTests(unittest.TestCase):
    def test_parse_dns_query_and_validation(self):
        pkt = _make_dns_query("feed.hae.int", QTYPE_A, tx_id=0xABCD)
        q = parse_dns_query(pkt)
        self.assertEqual(q.tx_id, 0xABCD)
        self.assertEqual(q.qname, "feed.hae.int")
        self.assertEqual(q.qtype, QTYPE_A)

        with self.assertRaises(ValueError):
            parse_dns_query(b"short")

    def test_process_packet_intercepts_blocks_and_forwards(self):
        logs: list[str] = []
        toon_ips: list[str] = []
        aws_hits: list[tuple[str, str]] = []
        other_toon_hits: list[tuple[str, str]] = []

        srv = LocalDNSServer(
            listen_ip="127.0.0.1",
            target_ip="192.168.99.50",
            upstream_dns="1.1.1.1",
            log_fn=logs.append,
            on_toon_ip_fn=toon_ips.append,
            listen_port=0,
            upstream_timeout=0.2,
            on_aws_iot_fn=lambda ip, dom: aws_hits.append((ip, dom)),
            on_toon_other_dns_fn=lambda ip, dom: other_toon_hits.append((ip, dom)),
        )

        # 1. Intercept feed.hae.int A -> target_ip
        resp = srv._process_packet(_make_dns_query("feed.hae.int", QTYPE_A, 0x1111), "192.168.99.77")
        self.assertIsNotNone(resp)
        assert resp is not None
        self.assertEqual(resp[:2], b"\x11\x11")
        self.assertTrue(resp.endswith(socket.inet_aton("192.168.99.50")))
        self.assertEqual(toon_ips, ["192.168.99.77"])

        # Duplicate query from same IP should not re-trigger on_toon_ip
        srv._process_packet(_make_dns_query("feed.hae.int", QTYPE_A, 0x1112), "192.168.99.77")
        self.assertEqual(toon_ips, ["192.168.99.77"])

        # 1b. Korte payload-hostnaam r.t (+ eventuele router search-suffix zoals r.t.lan) -> target_ip
        for idx, short_dom in enumerate(("r.t", "r.t.lan"), start=0x1113):
            resp_rt = srv._process_packet(_make_dns_query(short_dom, QTYPE_A, idx), "192.168.99.77")
            assert resp_rt is not None
            self.assertEqual(resp_rt[:2], struct.pack("!H", idx))
            self.assertTrue(resp_rt.endswith(socket.inet_aton("192.168.99.50")))
        self.assertEqual(toon_ips, ["192.168.99.77"])

        # 2. feed.hae.int AAAA -> empty NOERROR
        resp_aaaa = srv._process_packet(_make_dns_query("feed.hae.int", QTYPE_AAAA, 0x2222), "192.168.99.77")
        assert resp_aaaa is not None
        _, flags, _, ancount, _, _ = struct.unpack("!HHHHHH", resp_aaaa[:12])
        self.assertEqual(flags & 0x0F, RCODE_NOERROR)
        self.assertEqual(ancount, 0)

        # 3. Blocked AWS IoT (exact + subdomeinen) -> 0.0.0.0
        for aws_dom in ("iot.eu-west-1.amazonaws.com", "a1b2c3d4-ats.iot.eu-west-1.amazonaws.com"):
            resp_blk = srv._process_packet(
                _make_dns_query(aws_dom, QTYPE_A, 0x3333),
                "192.168.99.77",
            )
            assert resp_blk is not None
            self.assertTrue(resp_blk.endswith(socket.inet_aton("0.0.0.0")))

        # 4. Upstream failure -> SERVFAIL instead of silent drop
        srv._forward_query = lambda raw: None  # type: ignore[method-assign]
        resp_fail = srv._process_packet(_make_dns_query("example.com", QTYPE_A, 0x4444), "192.168.99.77")
        assert resp_fail is not None
        _, flags_fail, _, _, _, _ = struct.unpack("!HHHHHH", resp_fail[:12])
        self.assertEqual(flags_fail & 0x0F, RCODE_SERVFAIL)

        # 5. Upstream success via mocked forwarder
        def fake_forward(raw: bytes) -> bytes:
            q = parse_dns_query(raw)
            return build_a_reply(raw, q, "93.184.216.34", ttl=60)

        srv._forward_query = fake_forward  # type: ignore[method-assign]
        resp_fwd = srv._process_packet(_make_dns_query("example.com", QTYPE_A, 0x5555), "192.168.99.77")
        assert resp_fwd is not None
        self.assertTrue(resp_fwd.endswith(socket.inet_aton("93.184.216.34")))
        self.assertEqual(other_toon_hits, [])

        # 6. Toon-VPN/cloud-domeinen worden lokaal geïsoleerd naar 0.0.0.0; ping.quby.nl/time.quby.nl blijven normaal forwarden
        fwd_calls: list[str] = []

        def tracked_forward(raw: bytes) -> bytes:
            q = parse_dns_query(raw)
            fwd_calls.append(q.qname)
            return build_a_reply(raw, q, "93.184.216.34", ttl=60)

        srv._forward_query = tracked_forward  # type: ignore[method-assign]
        for idx, iso_dom in enumerate(("vpn.eneco.toon.eu.lan", "eneco.bd.toon.eu"), start=0x5556):
            resp_t = srv._process_packet(_make_dns_query(iso_dom, QTYPE_A, idx), "192.168.99.77")
            assert resp_t is not None
            self.assertTrue(resp_t.endswith(socket.inet_aton("0.0.0.0")))
        self.assertEqual(fwd_calls, [])

        for idx, fwd_dom in enumerate(("ping.quby.nl", "time.quby.nl"), start=0x5558):
            resp_t = srv._process_packet(_make_dns_query(fwd_dom, QTYPE_A, idx), "192.168.99.77")
            assert resp_t is not None
            self.assertTrue(resp_t.endswith(socket.inet_aton("93.184.216.34")))
        self.assertEqual(fwd_calls, ["ping.quby.nl", "time.quby.nl"])
        self.assertEqual(
            other_toon_hits,
            [
                ("192.168.99.77", "vpn.eneco.toon.eu.lan"),
                ("192.168.99.77", "eneco.bd.toon.eu"),
                ("192.168.99.77", "ping.quby.nl"),
                ("192.168.99.77", "time.quby.nl"),
            ],
        )

        # Herhaalde query binnen 30s blijft 0.0.0.0 teruggeven zonder callback/log te spammen
        resp_repeat = srv._process_packet(_make_dns_query("vpn.eneco.toon.eu.lan", QTYPE_A, 0x5560), "192.168.99.77")
        assert resp_repeat is not None
        self.assertTrue(resp_repeat.endswith(socket.inet_aton("0.0.0.0")))
        self.assertEqual(len(other_toon_hits), 4)

        stats = srv.get_stats()
        self.assertEqual(stats["feed"], 5)
        self.assertEqual(stats["blocked"], 5)
        self.assertEqual(stats["forwarded"], 3)
        self.assertEqual(stats["errors"], 1)
        self.assertEqual(len(aws_hits), 2)
        self.assertTrue(any("doorgestuurd naar 1.1.1.1" in ln for ln in logs))
        self.assertTrue(any("Toon-cloud/VPN geïsoleerd" in ln for ln in logs))

        # 7. Met isolate_toon_cloud=False wordt vpn.eneco.toon.eu wel geforward
        srv_fwd = LocalDNSServer(
            listen_ip="127.0.0.1",
            target_ip="192.168.99.50",
            upstream_dns="1.1.1.1",
            log_fn=lambda _: None,
            on_toon_ip_fn=lambda _: None,
            isolate_toon_cloud=False,
        )
        srv_fwd._forward_query = fake_forward  # type: ignore[method-assign]
        resp_vpn_fwd = srv_fwd._process_packet(_make_dns_query("vpn.eneco.toon.eu", QTYPE_A, 0x5561), "192.168.99.77")
        assert resp_vpn_fwd is not None
        self.assertTrue(resp_vpn_fwd.endswith(socket.inet_aton("93.184.216.34")))

    def test_start_and_stop_lifecycle_binds_and_joins_cleanly(self):
        srv = LocalDNSServer(
            listen_ip="127.0.0.1",
            target_ip="192.168.99.50",
            upstream_dns="1.1.1.1",
            log_fn=lambda _: None,
            on_toon_ip_fn=lambda _: None,
            listen_port=0,
        )
        srv.start()
        try:
            self.assertTrue(srv.is_running)
            self.assertIsNotNone(srv.bound_port)
        finally:
            srv.stop()

        self.assertFalse(srv.is_running)
        self.assertIsNone(srv.bound_port)

    def test_dns_server_survives_windows_connection_reset_on_recvfrom(self):
        srv = LocalDNSServer(
            listen_ip="127.0.0.1",
            target_ip="192.168.99.50",
            upstream_dns="1.1.1.1",
            log_fn=lambda _: None,
            on_toon_ip_fn=lambda _: None,
            listen_port=0,
        )
        calls = {"n": 0}
        done_evt = threading.Event()

        class FakeSock:
            def recvfrom(self, size):
                calls["n"] += 1
                if calls["n"] == 1:
                    raise ConnectionResetError("WSAECONNRESET")
                done_evt.set()
                srv._stop_event.set()
                raise socket.timeout()

            def close(self):
                pass

        srv._sock = FakeSock()  # type: ignore[assignment]
        srv._serve()
        self.assertTrue(done_evt.is_set())
        self.assertGreaterEqual(calls["n"], 2)

    def test_self_loop_upstream_is_blocked(self):
        self.assertTrue(is_self_loop_upstream("0.0.0.0", "127.0.0.1", "192.168.99.10"))
        self.assertTrue(is_self_loop_upstream("0.0.0.0", "192.168.99.10", "192.168.99.10"))
        self.assertTrue(is_self_loop_upstream("192.168.99.10", "192.168.99.10", "192.168.99.10"))
        self.assertFalse(is_self_loop_upstream("0.0.0.0", "1.1.1.1", "192.168.99.10"))

        logs: list[str] = []
        srv = LocalDNSServer(
            listen_ip="0.0.0.0",
            target_ip="192.168.99.10",
            upstream_dns="127.0.0.1",
            log_fn=logs.append,
            on_toon_ip_fn=lambda _: None,
        )
        self.assertIsNone(srv._forward_query(_make_dns_query("example.com", QTYPE_A, 0x7777)))
        self.assertTrue(any("DNS-lus" in ln or "doorsturen" in ln for ln in logs))


if __name__ == "__main__":
    unittest.main()
