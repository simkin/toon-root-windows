from pathlib import Path
import socket
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from toon_root.network_utils import (
    TOON_SSH_LEGACY_OPTS,
    ToonRootProof,
    VpnEndpointProbeResult,
    check_windows_firewall_rules,
    ensure_toon_ssh_config,
    find_free_port,
    get_default_gateway_ipv4,
    get_local_ipv4_addresses,
    is_ip_in_subnet,
    is_likely_virtual_ipv4,
    is_port_free,
    is_valid_ipv4,
    parse_payload_port,
    parse_port,
    probe_ssh_banner,
    probe_vpn_eneco_endpoints,
    resolve_bind_ip,
    resolve_dns_bind_ip,
    run_toon_ssh_probe,
    suggest_static_ip_in_subnet,
    validate_subnet_cidr,
)


class NetworkUtilsTests(unittest.TestCase):
    def test_is_valid_ipv4(self):
        self.assertTrue(is_valid_ipv4("192.168.99.10"))
        self.assertTrue(is_valid_ipv4(" 1.1.1.1 "))
        self.assertFalse(is_valid_ipv4("999.1.1.1"))
        self.assertFalse(is_valid_ipv4("not-an-ip"))
        self.assertFalse(is_valid_ipv4(""))

    def test_parse_port(self):
        self.assertEqual(parse_port("8081", 1024, 65535), 8081)
        with self.assertRaises(ValueError):
            parse_port("", 1024, 65535)
        with self.assertRaises(ValueError):
            parse_port("abc", 1024, 65535)
        with self.assertRaises(ValueError):
            parse_port("80", 1024, 65535)
        with self.assertRaises(ValueError):
            parse_port("70000", 1024, 65535)
        self.assertEqual(parse_payload_port("80"), 80)
        self.assertEqual(parse_payload_port("31080"), 31080)
        with self.assertRaises(ValueError):
            parse_payload_port("22")
        with self.assertRaises(ValueError):
            parse_payload_port("443")

    def test_validate_subnet_cidr_and_membership(self):
        iface, net = validate_subnet_cidr("192.168.99.1/24")
        self.assertEqual(str(iface.ip), "192.168.99.1")
        self.assertEqual(str(net), "192.168.99.0/24")

        # Network address gets normalized to .1 gateway
        iface2, _ = validate_subnet_cidr("192.168.99.0/24")
        self.assertEqual(str(iface2.ip), "192.168.99.1")

        self.assertTrue(is_ip_in_subnet("192.168.99.42", "192.168.99.1/24"))
        self.assertFalse(is_ip_in_subnet("192.168.1.42", "192.168.99.1/24"))
        self.assertFalse(is_ip_in_subnet("invalid", "192.168.99.1/24"))

        with self.assertRaises(ValueError):
            validate_subnet_cidr("192.168.99.1")
        with self.assertRaises(ValueError):
            validate_subnet_cidr("192.168.99.1/31")

    def test_get_local_ipv4_addresses_filters_loopback_and_closes_socket(self):
        fake_sock = MagicMock()
        fake_sock.getsockname.return_value = ("192.168.99.25", 12345)

        fake_addrinfo = [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 0)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.10.2", 0)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.1.15", 0)),
        ]

        with patch("toon_root.network_utils.socket.gethostname", return_value="laptop"), patch(
            "toon_root.network_utils.socket.getaddrinfo", return_value=fake_addrinfo
        ), patch("toon_root.network_utils.socket.socket", return_value=fake_sock):
            ips = get_local_ipv4_addresses()

        self.assertEqual(ips, ["192.168.1.15", "192.168.99.25", "169.254.10.2"])
        fake_sock.close.assert_called_once()

    def test_get_local_ipv4_addresses_closes_socket_on_error(self):
        fake_sock = MagicMock()
        fake_sock.connect.side_effect = OSError("network unreachable")

        with patch("toon_root.network_utils.socket.gethostname", side_effect=OSError("no host")), patch(
            "toon_root.network_utils.socket.socket", return_value=fake_sock
        ):
            ips = get_local_ipv4_addresses()

        self.assertEqual(ips, [])
        fake_sock.close.assert_called_once()

    def test_is_port_free_detects_bound_port(self):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as occupied:
            occupied.bind(("127.0.0.1", 0))
            occupied.listen(1)
            port = occupied.getsockname()[1]

            free, msg = is_port_free(port, "tcp", host="127.0.0.1")
            self.assertFalse(free)
            self.assertIn(str(port), msg)

        free_after, _ = is_port_free(port, "tcp", host="127.0.0.1")
        self.assertTrue(free_after)

        with self.assertRaises(ValueError):
            is_port_free(8080, "icmp")

    def test_suggest_static_ip_and_virtual_ip_detection(self):
        self.assertEqual(suggest_static_ip_in_subnet("192.168.99.1/24"), "192.168.99.10")
        self.assertIsNone(suggest_static_ip_in_subnet("invalid"))
        self.assertTrue(is_likely_virtual_ipv4("172.18.0.1"))
        self.assertTrue(is_likely_virtual_ipv4("169.254.10.5"))
        self.assertFalse(is_likely_virtual_ipv4("192.168.99.10"))

    def test_preferred_subnet_sorts_first_and_gateway_runs_safely(self):
        fake_sock = MagicMock()
        fake_sock.getsockname.return_value = ("192.168.1.50", 12345)
        fake_addrinfo = [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("172.20.0.1", 0)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.99.10", 0)),
        ]
        with patch("toon_root.network_utils.socket.gethostname", return_value="laptop"), patch(
            "toon_root.network_utils.socket.getaddrinfo", return_value=fake_addrinfo
        ), patch("toon_root.network_utils.socket.socket", return_value=fake_sock):
            ips = get_local_ipv4_addresses(preferred_subnet="192.168.99.1/24")
        self.assertEqual(ips, ["192.168.99.10", "192.168.1.50", "172.20.0.1"])

        gw = get_default_gateway_ipv4()
        if gw is not None:
            self.assertTrue(is_valid_ipv4(gw))

    def test_resolve_dns_bind_ip_falls_back_to_laptop_ip(self):
        with patch(
            "toon_root.network_utils.is_port_free",
            side_effect=[
                (False, "UDP/53 op 0.0.0.0 geblokkeerd"),
                (True, "UDP/53 vrij (192.168.0.159)"),
            ],
        ):
            ok, bind_ip, msg = resolve_dns_bind_ip("192.168.0.159")
        self.assertTrue(ok)
        self.assertEqual(bind_ip, "192.168.0.159")
        self.assertIn("192.168.0.159", msg)

    def test_find_free_port_skips_occupied_ports(self):
        with patch(
            "toon_root.network_utils.resolve_bind_ip",
            side_effect=[
                (False, "0.0.0.0", "busy"),
                (True, "0.0.0.0", "free"),
            ],
        ):
            found = find_free_port(8081, "tcp", preferred_ip="192.168.0.159")
        self.assertEqual(found, (8082, "0.0.0.0"))

    def test_check_windows_firewall_rules_detects_missing_and_mismatched_ports(self):
        fake_ok = [
            MagicMock(returncode=0, stdout="Rule Name: ToonRoot-DNS\nEnabled: Yes\nLocalPort: 53\n"),
            MagicMock(returncode=0, stdout="Rule Name: ToonRoot-ServiceCenter\nEnabled: Yes\nLocalPort: 31080\n"),
            MagicMock(returncode=0, stdout="Rule Name: ToonRoot-Payload\nEnabled: Yes\nLocalPort: 8082\n"),
        ]
        with patch("toon_root.network_utils.os.name", "nt"), patch(
            "toon_root.network_utils.subprocess.run", side_effect=fake_ok
        ):
            ok, issues = check_windows_firewall_rules(8082)
        self.assertTrue(ok)
        self.assertEqual(issues, [])

        fake_bad = [
            MagicMock(returncode=1, stdout=""),
            MagicMock(returncode=0, stdout="Regelnaam: ToonRoot-ServiceCenter\nIngeschakeld: Nee\nLokale poort: 31080\n"),
            MagicMock(returncode=0, stdout="Regelnaam: ToonRoot-Payload\nIngeschakeld: Ja\nLokale poort: 8081\n"),
        ]
        with patch("toon_root.network_utils.os.name", "nt"), patch(
            "toon_root.network_utils.subprocess.run", side_effect=fake_bad
        ):
            ok2, issues2 = check_windows_firewall_rules(8082)
        self.assertFalse(ok2)
        self.assertEqual(len(issues2), 3)
        self.assertIn("8082", issues2[2])

        fake_shared_31080 = [
            MagicMock(returncode=0, stdout="Rule Name: ToonRoot-DNS\nEnabled: Yes\nLocalPort: 53\n"),
            MagicMock(returncode=0, stdout="Rule Name: ToonRoot-ServiceCenter\nEnabled: Yes\nLocalPort: 31080\n"),
        ]
        with patch("toon_root.network_utils.os.name", "nt"), patch(
            "toon_root.network_utils.subprocess.run", side_effect=fake_shared_31080
        ):
            ok3, issues3 = check_windows_firewall_rules(31080)
        self.assertTrue(ok3)
        self.assertEqual(issues3, [])

        # Echte spatie-opgevulde netsh-uitvoer (Engels/Nederlands, uitgeschakeld / verkeerde richting / Block)
        padded_bad = [
            MagicMock(
                returncode=0,
                stdout=(
                    "Rule Name:                            ToonRoot-DNS\n"
                    "Enabled:                              No\n"
                    "Direction:                            In\n"
                    "Action:                               Allow\n"
                ),
            ),
            MagicMock(
                returncode=0,
                stdout=(
                    "Regelnaam:                            ToonRoot-ServiceCenter\n"
                    "Ingeschakeld:                         Ja\n"
                    "Richting:                             Out\n"
                    "Actie:                                Toestaan\n"
                ),
            ),
            MagicMock(
                returncode=0,
                stdout=(
                    "Rule Name:                            ToonRoot-Payload\n"
                    "Enabled:                              Yes\n"
                    "Direction:                            In\n"
                    "LocalPort:                            8082\n"
                    "Action:                               Block\n"
                ),
            ),
        ]
        with patch("toon_root.network_utils.os.name", "nt"), patch(
            "toon_root.network_utils.subprocess.run", side_effect=padded_bad
        ):
            ok4, issues4 = check_windows_firewall_rules(8082)
        self.assertFalse(ok4)
        self.assertEqual(len(issues4), 3)
        self.assertIn("uitgeschakeld", issues4[0])
        self.assertIn("inkomend", issues4[1])
        self.assertIn("blokkeert", issues4[2])

    def test_ensure_toon_ssh_config_writes_and_updates_host_block_safely(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            ssh_dir = Path(tmpdir) / ".ssh"
            ssh_dir.mkdir(parents=True, exist_ok=True)
            existing = (
                "Host nas\n    HostName 192.168.1.5\n\n"
                "# BEGIN TOON-ROOT 192.168.8.171\nHost 192.168.8.171\n    User root\n# END TOON-ROOT 192.168.8.171\n"
            )
            (ssh_dir / "config").write_text(existing, encoding="utf-8")

            cfg_path = ensure_toon_ssh_config(
                hostnames=("toon", "qb-659916001600-1832A06REV"),
                ssh_dir=ssh_dir,
            )
            text1 = cfg_path.read_text(encoding="utf-8")
            self.assertIn("Host nas\n    HostName 192.168.1.5", text1)
            self.assertNotIn("192.168.8.171", text1)
            self.assertIn("# BEGIN TOON-ROOT-HOSTS", text1)
            self.assertIn("Host toon toon.* qb-659916001600-1832A06REV qb-659916001600-1832A06REV.*", text1)
            self.assertIn("MACs +hmac-sha1,hmac-md5", text1)
            self.assertIn("Ciphers +aes128-cbc,3des-cbc", text1)

            # Idempotent bij herhaald opslaan (geen dubbel blok)
            ensure_toon_ssh_config(hostnames=("toon",), ssh_dir=ssh_dir)
            text2 = cfg_path.read_text(encoding="utf-8")
            self.assertEqual(text2.count("# BEGIN TOON-ROOT-HOSTS"), 1)
            self.assertIn("HostKeyAlgorithms=+ssh-rsa", TOON_SSH_LEGACY_OPTS)

            with self.assertRaises(ValueError):
                ensure_toon_ssh_config(hostnames=("bad host!",), ssh_dir=ssh_dir)

    def test_run_toon_ssh_probe_parses_proof_and_handles_failures(self):
        from toon_root.network_utils import _build_toon_fw_tools_probe_script, _build_toon_probe_script

        self.assertLessEqual(len(_build_toon_probe_script(check_internet=False)), 900)
        self.assertLessEqual(len(_build_toon_probe_script(check_internet=True)), 960)
        self.assertLessEqual(len(_build_toon_fw_tools_probe_script()), 400)

        invalid = run_toon_ssh_probe("slecht-ip")
        self.assertFalse(invalid.ssh_reachable)
        self.assertIn("Ongeldig", invalid.error)

        with patch("toon_root.network_utils.probe_ssh_banner", return_value=(False, "Connection refused")):
            unreach = run_toon_ssh_probe("192.168.8.171")
        self.assertFalse(unreach.ssh_reachable)
        self.assertIn("Poort 22", unreach.error)

        ok_proc = MagicMock(
            returncode=0,
            stdout=(
                "UID=0\n"
                "ARCH=nxt\n"
                "VER=4.9.124\n"
                "DROPBEAR=1757 root 1234 S /usr/sbin/dropbear\n"
                "TSC_PROC=1888 root 900 S /usr/bin/tsc\n"
                "TSC_BIN=yes\n"
                "TOONSTORE=yes\n"
                "ACTIVATED=yes\n"
                "IPTABLES_22=yes\n"
                "ROOT_FREE_KB=45120\n"
                "DATA_FREE_KB=32768\n"
                "INET=ok\n"
            ),
            stderr="",
        )
        with patch("toon_root.network_utils.probe_ssh_banner", return_value=(True, "SSH-2.0-dropbear_2014.66")), patch(
            "toon_root.network_utils.resolve_ssh_executable", return_value="ssh"
        ), patch(
            "toon_root.network_utils.subprocess.run",
            side_effect=[
                ok_proc,
                MagicMock(returncode=0, stdout="MISSING_TOOLS=ip unzip\nIP_FALLBACK=route\n", stderr=""),
            ],
        ):
            proof = run_toon_ssh_probe("192.168.8.171", check_internet=True)
        self.assertIsInstance(proof, ToonRootProof)
        self.assertTrue(proof.ssh_reachable)
        self.assertTrue(proof.root_login_ok)
        self.assertEqual(proof.arch, "nxt")
        self.assertEqual(proof.firmware, "4.9.124")
        self.assertTrue(proof.dropbear_running)
        self.assertTrue(proof.tsc_installed and proof.tsc_running)
        self.assertTrue(proof.toonstore_installed)
        self.assertTrue(proof.activated_persisted)
        self.assertTrue(proof.iptables_22_persisted)
        self.assertEqual(proof.root_free_kb, 45120)
        self.assertTrue(proof.internet_ok)
        self.assertTrue(proof.tools_checked)
        self.assertEqual(proof.missing_fw_tools, ("ip", "unzip"))
        self.assertEqual(proof.ip_fallback, "route")

        with patch("toon_root.network_utils.probe_ssh_banner", return_value=(True, "SSH-2.0-dropbear_2014.66")), patch(
            "toon_root.network_utils.resolve_ssh_executable", return_value="ssh"
        ), patch(
            "toon_root.network_utils.subprocess.run",
            side_effect=[ok_proc, MagicMock(returncode=0, stdout="MISSING_TOOLS=\nIP_FALLBACK=none\n", stderr="")],
        ):
            proof_tools_ok = run_toon_ssh_probe("192.168.8.171", check_internet=True)
        self.assertTrue(proof_tools_ok.tools_checked)
        self.assertEqual(proof_tools_ok.missing_fw_tools, ())
        self.assertEqual(proof_tools_ok.ip_fallback, "none")

        bad_sock = MagicMock()
        bad_sock.__enter__.return_value.recv.return_value = b"SSH-2.0-dropbear_2014.66\r\n"
        with patch("toon_root.network_utils.socket.create_connection", return_value=bad_sock):
            b_ok, b_txt = probe_ssh_banner("192.168.8.171")
        self.assertTrue(b_ok)
        self.assertEqual(b_txt, "SSH-2.0-dropbear_2014.66")

    def test_probe_vpn_eneco_endpoints_selects_working_ip_and_handles_dead_ips(self):
        fake_infos = [
            (2, 1, 6, "", ("3.248.0.1", 443)),
            (2, 1, 6, "", ("3.248.171.25", 443)),
            (2, 1, 6, "", ("3.248.0.1", 443)),  # duplicaat
        ]

        def fake_conn(addr, timeout=1.5):
            if addr[0] == "3.248.171.25":
                cm = MagicMock()
                cm.__enter__.return_value = MagicMock()
                return cm
            raise TimeoutError("timed out")

        with patch("toon_root.network_utils.socket.getaddrinfo", return_value=fake_infos), patch(
            "toon_root.network_utils.socket.create_connection", side_effect=fake_conn
        ):
            res = probe_vpn_eneco_endpoints()
        self.assertIsInstance(res, VpnEndpointProbeResult)
        self.assertTrue(res.checked)
        self.assertEqual(res.total_ips, 2)
        self.assertEqual(res.working_ips, ("3.248.171.25",))
        self.assertEqual(res.dead_ips, ("3.248.0.1",))
        self.assertEqual(res.fastest_ip, "3.248.171.25")

        with patch("toon_root.network_utils.socket.getaddrinfo", side_effect=OSError("dns failed")):
            err_res = probe_vpn_eneco_endpoints()
        self.assertTrue(err_res.checked)
        self.assertEqual(err_res.fastest_ip, "")
        self.assertIn("dns failed", err_res.error)

        from toon_root.network_utils import _to_windows_short_path

        with tempfile.TemporaryDirectory(prefix="space dir ") as sp_tmp:
            sample = Path(sp_tmp) / "askpass.bat"
            sample.write_text("@echo off\r\n", encoding="ascii")
            short_p = _to_windows_short_path(sample)
            self.assertTrue(Path(short_p).exists())

        from toon_root.network_utils import resolve_ssh_executable

        with patch("toon_root.network_utils.shutil.which", return_value=None), patch(
            "toon_root.network_utils.os.name", "posix"
        ):
            self.assertIsNone(resolve_ssh_executable())
            with patch("toon_root.network_utils.probe_ssh_banner", return_value=(True, "SSH-2.0-dropbear_2014.66")):
                no_ssh = run_toon_ssh_probe("192.168.8.171")
            self.assertTrue(no_ssh.ssh_reachable)
            self.assertIn("OpenSSH", no_ssh.error)


if __name__ == "__main__":
    unittest.main()
