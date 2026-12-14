import tempfile
import time
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from toon_root.dns_server import LocalDNSServer
from toon_root.gui import (
    CREDITS_REPOS,
    SELF_CONTAINED_ROOT_PAYLOAD,
    ToonRootGUI,
    build_payload_timeout_guidance,
    run_local_self_test,
)
from toon_root.http_servers import PAYLOAD_BASE_URL_TOKEN, ToonRootRuntime


class GuiAndSelfTestTests(unittest.TestCase):
    def test_run_local_self_test_in_process_routing(self):
        dns = LocalDNSServer(
            listen_ip="127.0.0.1",
            target_ip="192.168.99.10",
            upstream_dns="1.1.1.1",
            log_fn=lambda _: None,
            on_toon_ip_fn=lambda _: None,
            listen_port=0,
        )
        runtime = ToonRootRuntime(
            laptop_ip="192.168.99.10",
            payload_port=8081,
            payload_cmd="killall -9 qt-gui",
            log_fn=lambda _: None,
            status_fn=lambda _: None,
            listen_ip="127.0.0.1",
            service_center_port=0,
        )

        sent_packets: list[bytes] = []

        class FakeUdpSocket:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def settimeout(self, t):
                pass

            def sendto(self, data, addr):
                sent_packets.append(data)

            def recvfrom(self, bufsize):
                reply = dns._process_packet(sent_packets[-1], "127.0.0.1")
                return reply, ("127.0.0.1", 53)

        def fake_get(url, headers=None, timeout=2.0):
            resp = MagicMock()
            is_st = (headers or {}).get("X-Toon-SelfTest") == "1"
            if ":31080/" in url:
                code, _, body = runtime.dispatch_service_center(
                    "GET", "/device-token-service/token", "", "127.0.0.1", is_selftest=is_st
                )
            else:
                code, _, body = runtime.dispatch_payload("/payload.sh", "127.0.0.1", is_selftest=is_st)
            resp.status_code = code
            resp.text = body.decode("utf-8")
            resp.json.return_value = __import__("json").loads(resp.text) if resp.text.startswith("{") else {}
            return resp

        def fake_post(url, data=None, headers=None, timeout=2.0):
            resp = MagicMock()
            is_st = (headers or {}).get("X-Toon-SelfTest") == "1"
            body_str = data.decode("utf-8") if isinstance(data, bytes) else (data or "")
            code, _, body = runtime.dispatch_service_center(
                "POST", "/hcb_config", body_str, "127.0.0.1", is_selftest=is_st
            )
            resp.status_code = code
            resp.text = body.decode("utf-8")
            return resp

        with patch("toon_root.gui.socket.socket", return_value=FakeUdpSocket()), patch(
            "toon_root.gui.requests.get", side_effect=fake_get
        ), patch("toon_root.gui.requests.post", side_effect=fake_post):
            results = run_local_self_test("192.168.99.10", 53, 31080, 8081)
            runtime.inject_host = "1.1"
            results_11 = run_local_self_test("192.168.99.10", 53, 31080, 8081, inject_host="1.1")

        self.assertEqual(len(results), 5)
        self.assertTrue(all(ok for ok, _ in results), msg=str(results))
        self.assertEqual(len(results_11), 4)
        self.assertTrue(all(ok for ok, _ in results_11), msg=str(results_11))
        self.assertFalse(runtime.upgrade_sent)
        self.assertFalse(runtime.payload_delivered)

    def test_gui_initializes_locks_step2b_and_closes_cleanly(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch("toon_root.gui.os.path.expanduser", return_value=tmpdir), patch(
                "toon_root.profile_store.os.path.expanduser", return_value=tmpdir
            ), patch("toon_root.network_utils.os.path.expanduser", return_value=tmpdir):
                root = tk.Tk()
                root.withdraw()
                gui = ToonRootGUI(root)
                try:
                    # Stap 2B moet initieel vergrendeld zijn tot Stap 2A geverifieerd is; geavanceerde panelen starten compact
                    self.assertFalse(gui._unifi_verified)
                    self.assertEqual(str(gui.btn_unifi_provision.cget("state")), "disabled")
                    self.assertEqual(str(gui.btn_unifi_cleanup.cget("state")), "disabled")
                    self.assertFalse(gui._adv_net_visible)
                    self.assertFalse(gui._prof_visible)
                    self.assertFalse(gui._adv_payload_visible)

                    # Vooraf profiel + API-key voorbereiden zonder netwerkverbinding
                    gui.profile_var.set("Klant A")
                    gui.unifi_url_var.set("https://192.168.50.1")
                    gui.unifi_key_var.set("voorbereide-key-123")
                    self.assertTrue(gui._save_current_profile(silent=True))
                    self.assertEqual(gui.profile_store.get_api_key("Klant A"), "voorbereide-key-123")

                    # Verwijderen van alleen de API-key laat profiel intact
                    with patch("toon_root.gui.messagebox.askyesno", return_value=True):
                        gui._delete_saved_api_key()
                    self.assertEqual(gui.profile_store.get_api_key("Klant A"), "")
                    self.assertEqual(gui.unifi_key_var.get(), "")
                    self.assertIsNotNone(gui.profile_store.get_profile("Klant A"))

                    # Ontgrendelen en verifiëren dat aanpassen van API-key Stap 2B weer vergrendelt
                    gui._set_step2b_unlocked(True)
                    self.assertEqual(str(gui.btn_unifi_provision.cget("state")), "normal")
                    gui.unifi_key_var.set("nieuwe-key")
                    self.assertFalse(gui._unifi_verified)
                    self.assertEqual(str(gui.btn_unifi_provision.cget("state")), "disabled")

                    # Cloud Connector modus schakelt URL/gateway/TLS-velden uit
                    gui.conn_mode_var.set("cloud")
                    gui._on_conn_mode_changed()
                    self.assertEqual(gui.unifi_url_var.get(), "https://api.ui.com")
                    self.assertEqual(str(gui.url_entry.cget("state")), "disabled")
                    gui.conn_mode_var.set("local")
                    gui._on_conn_mode_changed()
                    self.assertEqual(str(gui.url_entry.cget("state")), "normal")

                    # Bestaande Wi-Fi dropdown vullen en selecteren (SSID & band vergrendeld, wachtwoord optioneel)
                    gui._set_step2b_unlocked(True)
                    gui._populate_existing_wifi_dropdown(
                        [{"id": "w-abc12345", "name": "Bestaand-IoT", "enabled": True, "broadcastingFrequenciesGHz": [2.4, 5.0]}]
                    )
                    options = list(gui.existing_wifi_combo.cget("values"))
                    self.assertEqual(len(options), 2)
                    gui.existing_wifi_var.set(options[1])
                    gui._on_existing_wifi_selected()
                    self.assertEqual(gui.ssid_var.get(), "Bestaand-IoT")
                    self.assertEqual(gui.wifi_band_var.get(), "2.4+5")
                    self.assertEqual(gui.psk_var.get(), "")
                    self.assertIn("optioneel", gui.psk_label_var.get())
                    self.assertEqual(str(gui.ssid_entry.cget("state")), "disabled")
                    self.assertEqual(str(gui.band_combo.cget("state")), "disabled")
                    self.assertIn("Koppel Bestaand Wi-Fi", str(gui.btn_unifi_provision.cget("text")))

                    # Terug naar nieuwe Wi-Fi maakt SSID weer bewerkbaar en herstelt standaard wachtwoord
                    gui.existing_wifi_var.set(options[0])
                    gui._on_existing_wifi_selected()
                    self.assertEqual(str(gui.ssid_entry.cget("state")), "normal")
                    self.assertEqual(gui.ssid_var.get(), "Toon-Root-Lab")
                    self.assertEqual(gui.psk_var.get(), "ToonRoot2026!")

                    # Handmatige router-modus (geen UniFi) wisselt naar router-instructies
                    gui.router_mode_var.set("manual")
                    gui._on_router_mode_changed()
                    self.assertTrue(gui.manual_router_container.winfo_manager())
                    self.assertFalse(gui.unifi_container.winfo_manager())
                    instr = gui.manual_instructions_text.get("1.0", "end-1c")
                    self.assertIn("Primaire DNS:", instr)
                    self.assertIn("2.4 GHz", instr)
                    gui.router_mode_var.set("unifi")
                    gui._on_router_mode_changed()
                    self.assertTrue(gui.unifi_container.winfo_manager())

                    gui.set_status("Test status")
                    gui._set_status("Test status 2")
                    gui._run_preflight_checks()
                    # Zonder aangemaakt test-VLAN mag geen foutieve test-VLAN subnet waarschuwing verschijnen
                    checks_txt = gui.checks_text.get("1.0", "end-1c")
                    self.assertNotIn("valt NIET binnen test-VLAN", checks_txt)
                    self.assertIn("Nog geen test-VLAN actief", checks_txt)
                    # Standaard opstart-payload is Root-payload zodat gebruikers niet per ongeluk alleen testen
                    self.assertIn("ROOT-PAYLOAD", gui.payload_mode_var.get())
                    self.assertEqual(str(gui.btn_root_payload.cget("style")), "Primary.TButton")
                    self.assertEqual(str(gui.btn_test_payload.cget("style")), "TButton")
                    self.assertEqual(str(gui.btn_diag_payload.cget("style")), "TButton")

                    # Test-payload, Root-payload en Credits zijn aanwezig voor Toon 1 & Toon 2
                    gui._set_test_payload()
                    self.assertIn("killall -9 qt-gui", gui.payload_editor.get("1.0", "end-1c"))
                    self.assertIn("TEST-PAYLOAD", gui.payload_mode_var.get())
                    self.assertEqual(str(gui.btn_test_payload.cget("style")), "Primary.TButton")
                    self.assertEqual(str(gui.btn_root_payload.cget("style")), "TButton")

                    gui._set_root_payload()
                    root_txt = gui.payload_editor.get("1.0", "end-1c")
                    self.assertIn(f"{PAYLOAD_BASE_URL_TOKEN}/assets/toon_apply_root.sh", root_txt)
                    self.assertIn("/tmp/toon_root_done", root_txt)
                    self.assertIn("ROOT-PAYLOAD", gui.payload_mode_var.get())
                    self.assertEqual(str(gui.btn_root_payload.cget("style")), "Primary.TButton")
                    self.assertEqual(str(gui.btn_test_payload.cget("style")), "TButton")
                    self.assertIn("https://github.com/timkoers/Root-A-Toon", dict(CREDITS_REPOS).values())
                    self.assertIn(
                        "https://github.com/ToonSoftwareCollective/Root-A-Toon-USB-Stick",
                        dict(CREDITS_REPOS).values(),
                    )
                    gui._set_diag_payload()
                    self.assertIn("DIAGNOSE-PAYLOAD", gui.payload_mode_var.get())
                    self.assertEqual(str(gui.btn_diag_payload.cget("style")), "Primary.TButton")
                    self.assertEqual(str(gui.btn_root_payload.cget("style")), "TButton")

                    # Terug naar Root-payload
                    gui._set_root_payload()
                    self.assertIn("ROOT-PAYLOAD", gui.payload_mode_var.get())
                    self.assertEqual(str(gui.btn_root_payload.cget("style")), "Primary.TButton")
                    self.assertEqual(str(gui.btn_diag_payload.cget("style")), "TButton")

                    # FreeToon & ReToon opties bij Root-payload inclusief Home Assistant toelichting + versie/datum
                    self.assertTrue(gui.prefer_latest_extra_var.get())
                    self.assertIn("FreeToon: v1.0.9 (2026-11-24", gui.extra_app_versions_var.get())
                    self.assertIn("ReToon: v1.0.18 (2026-11-17", gui.extra_app_versions_var.get())
                    gui.prefer_latest_extra_var.set(False)
                    gui._on_prefer_latest_changed()
                    self.assertIn("gebundeld", gui.extra_app_versions_var.get())
                    gui.prefer_latest_extra_var.set(True)
                    gui._extra_apps_checked_online = True
                    gui._on_prefer_latest_changed()

                    self.assertEqual(str(gui.chk_extra_ui_auto.cget("state")), "disabled")
                    self.assertEqual(str(gui.chk_prefer_latest_extra.cget("state")), "disabled")
                    self.assertEqual(str(gui.btn_refresh_extra_apps.cget("state")), "disabled")
                    gui.extra_ui_var.set("retoon")
                    gui._on_extra_ui_user_changed()
                    self.assertEqual(str(gui.chk_extra_ui_auto.cget("state")), "normal")
                    self.assertEqual(str(gui.chk_prefer_latest_extra.cget("state")), "normal")
                    self.assertEqual(str(gui.btn_refresh_extra_apps.cget("state")), "normal")
                    self.assertIn("Home Assistant", gui.extra_ui_hint_var.get())
                    self.assertIn('"retoon" "0"', gui.payload_editor.get("1.0", "end-1c"))
                    self.assertIn("RETOON APP", gui.payload_mode_var.get())
                    self.assertEqual(str(gui.btn_root_payload.cget("style")), "Primary.TButton")

                    # ReToon auto-switch vraagt om expliciete bevestiging ter bescherming
                    gui.extra_ui_auto_switch_var.set(True)
                    with patch("toon_root.gui.messagebox.askyesno", return_value=False):
                        gui._on_extra_ui_auto_switch_changed()
                    self.assertFalse(gui.extra_ui_auto_switch_var.get())
                    self.assertIn('"retoon" "0"', gui.payload_editor.get("1.0", "end-1c"))
                    gui.extra_ui_auto_switch_var.set(True)
                    with patch("toon_root.gui.messagebox.askyesno", return_value=True):
                        gui._on_extra_ui_auto_switch_changed()
                    self.assertTrue(gui.extra_ui_auto_switch_var.get())
                    self.assertIn('"retoon" "1"', gui.payload_editor.get("1.0", "end-1c"))
                    gui.extra_ui_auto_switch_var.set(False)

                    gui.extra_ui_var.set("freetoon")
                    gui.extra_ui_auto_switch_var.set(True)
                    gui._on_extra_ui_user_changed()
                    self.assertIn('"freetoon" "1"', gui.payload_editor.get("1.0", "end-1c"))
                    self.assertIn("FREETOON", gui.payload_mode_var.get())
                    self.assertIn("https://github.com/ToonSoftwareCollective/freetoon", dict(CREDITS_REPOS).values())
                    self.assertIn("https://github.com/ToonSoftwareCollective/ReToon", dict(CREDITS_REPOS).values())

                    gui.extra_ui_var.set("none")
                    gui._on_extra_ui_user_changed()
                    self.assertEqual(str(gui.chk_extra_ui_auto.cget("state")), "disabled")

                    # Live payload sync updates draaiende ToonRootRuntime direct
                    fake_rt = ToonRootRuntime(
                        laptop_ip="192.168.99.20",
                        payload_port=8081,
                        payload_cmd="init",
                        log_fn=lambda _: None,
                        status_fn=lambda _: None,
                    )
                    gui.toon_runtime = fake_rt
                    gui._set_root_payload()
                    self.assertIn("toon_apply_root.sh", fake_rt.payload_cmd)
                    gui.toon_runtime = None

                    # Sync UniFi VLAN DNS knop wordt actief bij IP-afwijking binnen test-VLAN
                    gui._set_step2b_unlocked(True)
                    gui.created_network_id = "net-99"
                    gui.subnet_var.set("192.168.99.1/24")
                    gui.vlan_dns_var.set("192.168.99.10")
                    gui.ip_var.set("192.168.99.20")
                    with patch("toon_root.gui.get_local_ipv4_addresses", return_value=["192.168.99.20"]), patch(
                        "toon_root.gui.check_windows_firewall_rules",
                        return_value=(False, ["ToonRoot-Payload dekt huidige poort 80 niet"]),
                    ):
                        gui._run_preflight_checks(user_initiated=True)
                    self.assertIn("[FOUT] Windows Firewall: ToonRoot-Payload dekt huidige poort 80 niet", gui.checks_text.get("1.0", "end-1c"))
                    self.assertIn("Controle (", gui.status_var.get())
                    self.assertIn("Controle uitgevoerd om", gui.checks_text.get("1.0", "end-1c"))
                    self.assertEqual(str(gui.btn_sync_vlan_dns.cget("state")), "normal")
                    gui.created_network_id = None

                    # SelfTest DNS hit on 127.0.0.1 must not mark Toon DNS badge as done
                    gui._set_status("Test status 2")
                    gui._selftest_busy = True
                    gui._on_dns_toon_ip("127.0.0.1")
                    root.update()
                    self.assertEqual(gui.status_var.get(), "Test status 2")
                    self.assertTrue(gui._live_checks["dns"].cget("text").startswith("[ ]"))

                    # Echt Toon-IP via DNS zet SSH-commando klaar en kopieer/open-knoppen actief
                    gui._selftest_busy = False
                    gui._on_dns_toon_ip("192.168.99.55")
                    root.update()
                    self.assertEqual(gui._detected_toon_ip, "192.168.99.55")
                    self.assertIn("ssh root@192.168.99.55", gui.toon_ssh_var.get())
                    gui._copy_ssh_command()
                    copied_ssh = root.clipboard_get()
                    self.assertIn("HostKeyAlgorithms=+ssh-rsa", copied_ssh)
                    self.assertIn("MACs=+hmac-sha1,hmac-md5", copied_ssh)
                    self.assertIn("Ciphers=+aes128-cbc,3des-cbc", copied_ssh)
                    ssh_cfg = (Path(tmpdir) / ".ssh" / "config").read_text(encoding="utf-8")
                    self.assertIn("Host toon toon.*", ssh_cfg)
                    self.assertNotIn("192.168.99.55", ssh_cfg)
                    self.assertIn("HostKeyAlgorithms +ssh-rsa", ssh_cfg)
                    self.assertIn("MACs +hmac-sha1,hmac-md5", ssh_cfg)
                    self.assertIn("Ciphers +aes128-cbc,3des-cbc", ssh_cfg)

                    # Firmware-update dialoog, pre-update blockers en live Test Root (Bewijs)
                    self.assertEqual(str(gui.btn_fw_update.cget("state")), "normal")
                    self.assertEqual(str(gui.btn_test_root.cget("state")), "normal")
                    gui._show_firmware_update_dialog()
                    root.update()

                    from toon_root.network_utils import ToonRootProof

                    good_proof = ToonRootProof(
                        toon_ip="192.168.99.55",
                        ssh_reachable=True,
                        ssh_banner="SSH-2.0-dropbear_2014.66",
                        root_login_ok=True,
                        uid="0",
                        arch="nxt",
                        firmware="4.9.124",
                        dropbear_running=True,
                        tsc_installed=True,
                        tsc_running=True,
                        toonstore_installed=True,
                        activated_persisted=True,
                        iptables_22_persisted=True,
                        root_free_kb=45000,
                        data_free_kb=32000,
                        internet_ok=True,
                    )
                    can_go, lines_ok, blockers_ok = gui._format_root_proof_report(
                        good_proof, require_internet=True, servers_running=False
                    )
                    self.assertTrue(can_go)
                    self.assertEqual(blockers_ok, [])
                    self.assertTrue(any("uid=0" in ln for ln in lines_ok))

                    # Pre-update blockers moeten starten tegenhouden bij draaiende DNS, geen internet of weinig schijfruimte
                    blocked_srv, _, b_srv = gui._format_root_proof_report(
                        good_proof, require_internet=True, servers_running=True
                    )
                    self.assertFalse(blocked_srv)
                    self.assertTrue(any("Lokale root-servers" in b for b in b_srv))

                    low_disk_inet_bad = ToonRootProof(
                        toon_ip="192.168.99.55",
                        ssh_reachable=True,
                        ssh_banner="SSH-2.0-dropbear_2014.66",
                        root_login_ok=True,
                        uid="0",
                        arch="nxt",
                        firmware="4.9.124",
                        root_free_kb=4096,
                        internet_ok=False,
                    )
                    can_bad, _, b_bad = gui._format_root_proof_report(
                        low_disk_inet_bad, require_internet=True, servers_running=False
                    )
                    self.assertFalse(can_bad)
                    self.assertEqual(len(b_bad), 2)

                    with patch("toon_root.gui.run_toon_ssh_probe", return_value=good_proof):
                        gui._show_test_root_dialog()
                        deadline = time.monotonic() + 2.0
                        while "[ROOT BEWIJS]" not in gui.log_box.get("1.0", "end-1c") and time.monotonic() < deadline:
                            root.update()
                            time.sleep(0.02)
                        root.update()
                    self.assertIn("[ROOT BEWIJS]", gui.log_box.get("1.0", "end-1c"))
                    self.assertIn("Root BEWEZEN", gui._live_checks["toon_log"].cget("text"))

                    # toon_apply_root.sh gebruikt valide iptables-restore regels, pauzeert happ_scsync en installeert ToonStore op nxt
                    apply_sh = (Path(__file__).resolve().parents[1] / "toon_root" / "assets" / "toon_apply_root.sh").read_text(encoding="utf-8")
                    self.assertIn("-A INPUT -p tcp -m tcp --dport ", apply_sh)
                    self.assertIn("--dport ${PORT} -j ACCEPT", apply_sh)
                    self.assertNotIn("-I INPUT -j ACCEPT", apply_sh)
                    self.assertIn("killall -STOP happ_scsync", apply_sh)
                    self.assertIn("/tmp/toon_root_done", apply_sh)
                    self.assertIn("--force-depends", apply_sh)
                    self.assertIn("NO_START=0", apply_sh)
                    self.assertIn('"$ARCH" = "nxt"', apply_sh)
                    self.assertNotIn("sed -n -r", apply_sh)

                    # Tab 3 overzichtsbalk reflecteert veilige en risicovolle instellingen direct
                    self.assertIn("Poort=80", gui.exec_summary_var.get())
                    gui.payload_port_var.set("31080")
                    gui._update_exec_summary()
                    self.assertIn("LET OP", gui.exec_summary_var.get())
                    self.assertIn("poort != 80", gui.exec_summary_var.get())
                    gui.payload_port_var.set("80")
                    gui._update_exec_summary()
                    self.assertEqual(str(gui.btn_copy_ssh.cget("state")), "normal")
                    self.assertEqual(str(gui.btn_open_ssh.cget("state")), "normal")

                    checks_txt = gui.checks_text.get("1.0", "end-1c")
                    gui._copy_checks()
                    self.assertEqual(root.clipboard_get(), checks_txt)
                    self.assertEqual(gui.payload_port_var.get(), "80")

                    # AWS IoT DNS-hit markeert DNS-fase en toont gerichte 5.xx.100 melding
                    gui._reset_live_checks()
                    gui._on_dns_aws_iot("192.168.99.66", "a1b2-ats.iot.eu-west-1.amazonaws.com")
                    root.update()
                    self.assertTrue(gui._stage_state["dns"])
                    self.assertTrue(gui.live_alert_frame.winfo_manager())
                    self.assertIn("AWS IoT", gui.live_alert_var.get())
                    self.assertEqual(gui._detected_toon_ip, "192.168.99.66")

                    # Begeleide alerts voor DNS-, SC-, activatie-, firmware- en payload-stadia in Stap 3B
                    fake_wait_rt = MagicMock()
                    fake_wait_rt.is_running = True
                    fake_wait_rt.payload_delivered = False
                    fake_wait_rt.bound_payload_port = 31080
                    fake_wait_rt.payload_port = 31080
                    fake_wait_rt.laptop_ip = "192.168.99.10"
                    fake_wait_rt.detected_arch = "nxt"
                    fake_wait_rt.detected_ver = "5.49.100"
                    fake_wait_rt.dpc_subscriptions_seen = True
                    gui.toon_runtime = fake_wait_rt

                    gui._reset_live_checks()
                    gui._schedule_stage_watchdog("dns", delay_ms=10)
                    root.after(40, root.quit)
                    root.mainloop()
                    self.assertTrue(gui.live_alert_frame.winfo_manager())
                    self.assertIn("DNS-verzoek", gui.live_alert_var.get())
                    self.assertTrue(gui.btn_alert_router.winfo_manager())

                    gui._on_runtime_event("register_quby", "eneco-1")
                    root.update()
                    self.assertTrue(gui.live_alert_frame.winfo_manager())
                    self.assertIn("Activatie geaccepteerd", gui.live_alert_var.get())

                    # Latere token/boxtalk polling voor GetUpgrade mag activatie-uitleg niet wegwissen
                    gui._on_runtime_event("token_requested", "eneco-1")
                    gui._on_runtime_event("boxtalk", "getSubscriptions")
                    root.update()
                    self.assertTrue(gui.live_alert_frame.winfo_manager())
                    self.assertIn("Activatie geaccepteerd", gui.live_alert_var.get())

                    gui._on_runtime_event("firmware_warning", "nxt|5.49.100")
                    root.update()
                    self.assertTrue(gui.live_alert_frame.winfo_manager())
                    self.assertIn("5.49.100", gui.live_alert_var.get())
                    self.assertIn("Even wachten", gui.live_alert_var.get())
                    self.assertTrue(gui.btn_alert_recovery.winfo_manager())

                    gui._schedule_payload_watchdog(delay_ms=10)
                    root.after(40, root.quit)
                    root.mainloop()
                    self.assertIn("5.49.100", gui._live_checks["payload"].cget("text"))
                    self.assertIn("4.9.x", gui.live_alert_var.get())
                    self.assertIn("DIAGNOSE STAP 3B (4)", gui.log_box.get("1.0", "end-1c"))
                    self.assertEqual(gui._step_badges["payload"].cget("bg"), "#fee2e2")

                    # Opnieuw versturen van GetUpgrade reset eerdere payload-[!] foutstatus
                    gui._on_runtime_event("upgrade_sent", "eneco-1")
                    root.update()
                    self.assertIn("[ ] 4. Payload opgehaald door Toon", gui._live_checks["payload"].cget("text"))
                    self.assertEqual(gui._step_badges["payload"].cget("bg"), "#fef3c7")

                    gui._clear_live_alert()
                    self.assertFalse(gui.live_alert_frame.winfo_manager())
                    gui._cancel_payload_watchdog()

                    # UniFi background-worker fout mag niet met NameError vastlopen (_unifi_busy moet False worden)
                    seen_errs: list[str] = []
                    with patch("toon_root.gui.messagebox.showerror"):
                        gui._run_unifi_bg(
                            "Test foutafhandeling...",
                            lambda: (_ for _ in ()).throw(RuntimeError("boom-unifi")),
                            lambda _: None,
                            on_error=lambda exc: seen_errs.append(str(exc)),
                        )
                        deadline = time.monotonic() + 2.0
                        while gui._unifi_busy and time.monotonic() < deadline:
                            root.update()
                            time.sleep(0.02)
                        root.update()
                    self.assertFalse(gui._unifi_busy)
                    self.assertEqual(seen_errs, ["boom-unifi"])

                    # Update-check werkt knop bij zodra er een nieuwere release op GitHub staat
                    from toon_root.updater import UpdateCheckResult

                    fake_upd = UpdateCheckResult(
                        ok=True,
                        update_available=True,
                        current_version="1.0.4",
                        latest_version="9.9.9",
                        release_url="https://github.com/simkin/toon-root-windows/releases/tag/v9.9.9",
                        zip_url="https://api.github.com/repos/simkin/toon-root-windows/zipball/v9.9.9",
                        published_at="2026-12-05",
                        notes="Nieuwe update",
                        message="Nieuwe versie beschikbaar: v9.9.9",
                    )
                    wait_start = time.monotonic() + 5.0
                    while gui._update_check_busy and time.monotonic() < wait_start:
                        root.update()
                        time.sleep(0.02)
                    with patch("toon_root.gui.check_for_app_update", return_value=fake_upd):
                        gui._check_for_updates_async(user_initiated=False)
                        deadline = time.monotonic() + 2.0
                        while gui._update_check_busy and time.monotonic() < deadline:
                            root.update()
                            time.sleep(0.02)
                        root.update()
                    self.assertEqual(str(gui.btn_update_check.cget("text")), "Update v9.9.9!")
                    self.assertIn("[UPDATE]", gui.log_box.get("1.0", "end-1c"))
                    self.assertIn("v9.9.9", gui.status_var.get())
                    self.assertIsNotNone(gui._update_dialog)
                    self.assertTrue(gui._update_dialog.winfo_exists())

                    # Toon stuurt wel vpn.eneco.toon.eu.lan maar geen feed.hae.int -> specifieke diagnose
                    gui._reset_live_checks()
                    gui.toon_runtime = type(
                        "_FakeRT",
                        (),
                        {
                            "is_running": True,
                            "laptop_ip": "192.168.99.20",
                            "bound_payload_port": 80,
                            "payload_port": 80,
                        },
                    )()
                    gui._on_dns_toon_other("192.168.99.77", "vpn.eneco.toon.eu.lan")
                    root.update()
                    self.assertEqual(gui._detected_toon_ip, "192.168.99.77")
                    self.assertIn("[~]", gui._live_checks["dns"].cget("text"))
                    self.assertIn("vpn.eneco.toon.eu.lan", gui._live_checks["dns"].cget("text"))
                    self.assertIn("Service Center niet bereikbaar", gui.live_alert_var.get())
                    gui._schedule_stage_watchdog("dns", delay_ms=10)
                    time.sleep(0.03)
                    root.update()
                    self.assertIn("Eneco-server niet bestaat", gui.live_alert_var.get())
                    self.assertIn("Activeren", gui.live_alert_var.get())

                    gui._on_dns_toon_ip("192.168.99.77")
                    root.update()
                    self.assertTrue(gui._live_checks["dns"].cget("text").startswith("[OK]"))
                    self.assertEqual(gui.live_alert_var.get(), "")
                    gui.toon_runtime = None

                    # Strenge eindverificatie: bootstrapper maakt stap niet 'done', alleen bewezen SSH+TSC zet stap groen
                    with patch.object(gui, "_start_toon_log_polling"):
                        gui._on_runtime_event("payload_delivered", "192.168.99.77")
                        root.update()
                    self.assertEqual(gui._step_badges["payload"].cget("bg"), "#fef3c7")

                    bad_ssh = ToonRootProof(
                        toon_ip="192.168.99.77",
                        ssh_reachable=True,
                        ssh_banner="SSH-2.0-dropbear_2014.66",
                        root_login_ok=False,
                        error="exec request failed on channel 0",
                    )
                    gui._apply_live_root_verification("192.168.99.77", bad_ssh, [])
                    self.assertFalse(gui._stage_state["payload_done"])
                    self.assertIn("NIET bewezen", gui._live_checks["toon_log"].cget("text"))
                    self.assertEqual(gui._step_badges["payload"].cget("bg"), "#fee2e2")

                    partial_proof = ToonRootProof(
                        toon_ip="192.168.99.77",
                        ssh_reachable=True,
                        ssh_banner="SSH-2.0-dropbear_2014.66",
                        root_login_ok=True,
                        uid="0",
                        arch="nxt",
                        firmware="4.9.124",
                        dropbear_running=True,
                        tsc_installed=False,
                        activated_persisted=True,
                    )
                    gui._apply_live_root_verification("192.168.99.77", partial_proof, [])
                    self.assertFalse(gui._stage_state["payload_done"])
                    self.assertTrue(gui._live_checks["toon_log"].cget("text").startswith("[!]"))
                    self.assertIn("/usr/bin/tsc ontbreekt", gui.live_alert_var.get())
                    self.assertEqual(gui._step_badges["payload"].cget("bg"), "#fef3c7")

                    gui._apply_live_root_verification("192.168.99.77", good_proof, ["[WARN] test warning"])
                    self.assertTrue(gui._live_checks["toon_log"].cget("text").startswith("[!]"))
                    self.assertEqual(gui._step_badges["payload"].cget("bg"), "#fef3c7")

                    gui._apply_live_root_verification("192.168.99.55", good_proof, [])
                    self.assertTrue(gui._live_checks["toon_log"].cget("text").startswith("[OK]"))
                    self.assertIn("Root BEWEZEN", gui._live_checks["toon_log"].cget("text"))
                    self.assertEqual(gui._step_badges["payload"].cget("bg"), "#dcfce7")

                    # -f (alleen bestanden herstellen) wordt geblokkeerd op <4.16 (bijv. 4.9.124) maar toegestaan op 6.3.30
                    can_upg_49, _, _ = gui._format_root_proof_report(good_proof, update_mode="upgrade")
                    self.assertTrue(can_upg_49)
                    can_fix_49, lines_fix_49, blockers_fix_49 = gui._format_root_proof_report(
                        good_proof, update_mode="fix"
                    )
                    self.assertFalse(can_fix_49)
                    self.assertTrue(any("4.9.124" in b and "qmf_tenant.xml" in b for b in blockers_fix_49))
                    self.assertTrue(any("5.49.19" in ln for ln in lines_fix_49))

                    proof_63 = ToonRootProof(
                        toon_ip="192.168.99.55",
                        ssh_reachable=True,
                        root_login_ok=True,
                        uid="0",
                        arch="nxt",
                        firmware="6.3.30",
                    )
                    can_fix_63, _, blockers_fix_63 = gui._format_root_proof_report(proof_63, update_mode="fix")
                    self.assertTrue(can_fix_63, blockers_fix_63)

                    proof_missing_ip_route = ToonRootProof(
                        toon_ip="192.168.99.55",
                        ssh_reachable=True,
                        root_login_ok=True,
                        uid="0",
                        arch="nxt",
                        firmware="4.9.124",
                        root_free_kb=45120,
                        internet_ok=True,
                        tools_checked=True,
                        missing_fw_tools=("ip",),
                        ip_fallback="route",
                    )
                    can_ip_fb, lines_ipfb, blockers_ipfb = gui._format_root_proof_report(
                        proof_missing_ip_route, require_internet=True, update_mode="upgrade"
                    )
                    self.assertTrue(can_ip_fb, blockers_ipfb)
                    self.assertTrue(any("route-afhandeling" in ln for ln in lines_ipfb))

                    proof_missing_ip_hard = ToonRootProof(
                        toon_ip="192.168.99.55",
                        ssh_reachable=True,
                        root_login_ok=True,
                        uid="0",
                        arch="nxt",
                        firmware="4.9.124",
                        root_free_kb=45120,
                        internet_ok=True,
                        tools_checked=True,
                        missing_fw_tools=("ip",),
                        ip_fallback="none",
                    )
                    can_missing_ip, lines_mip, blockers_mip = gui._format_root_proof_report(
                        proof_missing_ip_hard, require_internet=True, update_mode="upgrade"
                    )
                    self.assertFalse(can_missing_ip)
                    self.assertTrue(any("Ontbrekende Toon-commando's zonder fallback" in b for b in blockers_mip))
                    self.assertTrue(any("Ontbrekende Toon-commando's" in ln for ln in lines_mip))

                    with patch("toon_root.gui.resolve_ssh_executable", return_value=None):
                        gui._run_preflight_checks()
                    self.assertIn("Geen SSH-client ('ssh') gevonden", gui.checks_text.get("1.0", "end-1c"))

                    # UI/UX: banner beweegt mee met handmatige tabwissel zonder actieve melding te overschrijven,
                    # _set_diag_payload klapt geavanceerd paneel open, en btn_finish_cleanup is disabled zonder activiteit.
                    self.assertEqual(str(gui.btn_finish_cleanup.cget("state")), "disabled")
                    self.assertTrue(gui._adv_payload_visible)
                    gui._toggle_adv_payload_panel(force_show=False)
                    self.assertFalse(gui._adv_payload_visible)
                    gui._toggle_adv_net_panel(force_show=True)
                    self.assertTrue(gui._adv_net_visible)
                    gui._toggle_adv_net_panel(force_show=False)
                    self.assertFalse(gui._adv_net_visible)

                    gui.status_var.set(gui._tab_default_banners[0])
                    gui.notebook.select(1)
                    gui._on_tab_changed()
                    self.assertIn("Stap 2:", gui.status_var.get())
                    gui.status_var.set("Aangepaste actieve status")
                    gui.notebook.select(2)
                    gui._on_tab_changed()
                    self.assertEqual(gui.status_var.get(), "Aangepaste actieve status")

                    gui.toon_runtime = None
                finally:
                    gui._on_close()

                # Firmware-classificatie voor <5.x, 5.x, 5.xx.100 en Toon 1 (qb2) vs Toon 2 (nxt)
                lvl_49, msg_49, act_49 = build_payload_timeout_guidance("nxt", "4.9.124", False, "http://1.2.3.4:31080/payload.sh", payload_port=31080)
                self.assertEqual(lvl_49, "warn")
                self.assertNotIn("Voer dan eerst Toon 2 recovery", msg_49)
                self.assertIn("naar 80", msg_49)
                self.assertIn("GL.iNet", msg_49)
                self.assertIn("fw", act_49)

                lvl_49_80, msg_49_80, _ = build_payload_timeout_guidance("nxt", "4.9.124", False, "http://1.2.3.4/payload.sh", payload_port=80)
                self.assertEqual(lvl_49_80, "warn")
                self.assertIn("TCP/80", msg_49_80)
                self.assertIn("7.;curl r.t|sh;;", msg_49_80)
                self.assertIn("1.1", msg_49_80)

                lvl_qb_100, msg_qb_100, _ = build_payload_timeout_guidance("qb2", "5.49.100", True, "http://1.2.3.4:31080/payload.sh")
                self.assertEqual(lvl_qb_100, "err")
                self.assertIn("ToonRooter", msg_qb_100)
                self.assertNotIn("Toon 2", msg_qb_100)

                lvl_nxt_100, msg_nxt_100, _ = build_payload_timeout_guidance("nxt", "5.49.100", True, "http://1.2.3.4:31080/payload.sh")
                self.assertEqual(lvl_nxt_100, "err")
                self.assertIn("4.9.x", msg_nxt_100)

                self.assertTrue((Path(tmpdir) / ".toon_root_settings.json").is_file())
                self.assertTrue((Path(tmpdir) / ".toon_root_profiles.json").is_file())

                # Oude v1/v2-instellingen met payload_port=8081 of 31080 migreren eenmalig naar 80
                root2 = tk.Tk()
                root2.withdraw()
                gui2 = ToonRootGUI(root2)
                try:
                    settings_file = Path(tmpdir) / ".toon_root_settings.json"
                    settings_file.write_text('{"payload_port": "8081"}', encoding="utf-8")
                    gui2.payload_port_var.set("8081")
                    gui2._load_settings()
                    self.assertEqual(gui2.payload_port_var.get(), "80")

                    settings_file.write_text('{"settings_version": 2, "payload_port": "31080"}', encoding="utf-8")
                    gui2.payload_port_var.set("31080")
                    gui2._load_settings()
                    self.assertEqual(gui2.payload_port_var.get(), "80")
                    self.assertFalse(gui2.use_1_1_inject_var.get())

                    gui2.use_1_1_inject_var.set(True)
                    gui2._run_preflight_checks()
                    self.assertIn("werkt NIET achter een gewone router", gui2.checks_text.get("1.0", "end-1c"))
                    self.assertIn("werkt ook offline zonder WAN", gui2.checks_text.get("1.0", "end-1c"))
                    gui2._save_settings()
                    gui2.use_1_1_inject_var.set(False)
                    gui2._load_settings()
                    self.assertTrue(gui2.use_1_1_inject_var.get())

                    # Firmware-update precheck-rapport toont vpn.eneco.toon.eu pin-status
                    from toon_root.network_utils import ToonRootProof

                    ok_go, lines_vpn, blockers_vpn = gui2._format_root_proof_report(
                        ToonRootProof(
                            toon_ip="192.168.1.50",
                            ssh_reachable=True,
                            root_login_ok=True,
                            uid="0",
                            arch="nxt",
                            firmware="4.17.11",
                            root_free_kb=40960,
                            internet_ok=True,
                            tools_checked=True,
                            vpn_checked=True,
                            vpn_total_ips=28,
                            vpn_working_ip="3.248.171.25",
                            vpn_working_count=14,
                            vpn_dead_count=14,
                        ),
                        require_internet=True,
                        servers_running=False,
                        update_mode="upgrade",
                    )
                    self.assertTrue(ok_go)
                    self.assertEqual(blockers_vpn, [])
                    self.assertTrue(any("3.248.171.25" in ln and "14/28" in ln for ln in lines_vpn))
                finally:
                    gui2._on_close()


if __name__ == "__main__":
    unittest.main()
