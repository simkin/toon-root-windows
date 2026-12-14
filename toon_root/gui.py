"""Stap-voor-stap begeleide Tkinter GUI voor de Toon 1 & 2 Root Assistent."""

from __future__ import annotations

import ctypes
import json
import os
from pathlib import Path
import queue
import re
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, scrolledtext, ttk
from typing import Callable
import webbrowser

import requests

from toon_root import __version__
from toon_root.dns_server import (
    SHORT_PAYLOAD_DOMAIN,
    LocalDNSServer,
    is_self_loop_upstream,
    parse_dns_query,
)
from toon_root.http_servers import (
    PAYLOAD_BASE_URL_TOKEN,
    ToonRootRuntime,
    fetch_latest_extra_app,
    get_extra_app_info,
)
from toon_root.network_utils import (
    TOON_SSH_LEGACY_OPTS,
    ToonRootProof,
    check_windows_firewall_rules,
    ensure_toon_ssh_config,
    find_free_port,
    get_default_gateway_ipv4,
    get_local_ipv4_addresses,
    get_port_owners,
    is_ip_in_subnet,
    is_likely_virtual_ipv4,
    is_port_free,
    is_valid_ipv4,
    is_windows_admin,
    parse_payload_port,
    parse_port,
    resolve_bind_ip,
    resolve_dns_bind_ip,
    resolve_ssh_executable,
    run_toon_ssh_probe,
    suggest_static_ip_in_subnet,
    validate_subnet_cidr,
    _to_windows_short_path,
)
from toon_root.profile_store import SiteProfile, SiteProfileStore
from toon_root.updater import (
    RELEASES_PAGE_URL,
    UpdateCheckResult,
    check_for_app_update,
    parse_version_tuple,
    perform_app_upgrade,
)
from toon_root.unifi_client import (
    CLOUD_API_BASE_URL,
    UniFiClient,
    extract_resource_id,
    format_console_label,
)

MAX_LOG_LINES = 2000
UPDATE_ROOTED_URL = "https://raw.githubusercontent.com/ToonSoftwareCollective/update-rooted/main/update-rooted.sh"


def build_firmware_update_remote_cmd(
    mode: str = "upgrade",
    *,
    ip_fallback: str = "none",
    vpn_pin_ip: str = "",
) -> str:
    """Bouw het remote SSH-commando voor update-rooted.sh; voeg alleen een ip-wrapper/VPN-pin toe indien nodig."""
    flag = " -f" if mode == "fix" else ""
    base_path = "/usr/local/sbin:/usr/sbin:/sbin:/usr/local/bin:/usr/bin:/bin"
    # Dropbear non-login SSH-exec laadt /etc/profile niet (mist /sbin:/usr/sbin).
    if ip_fallback == "busybox":
        shim = (
            "mkdir -p /tmp/tb&&printf '#!/bin/sh\\nexec busybox ip \\042\\044@\\042\\n'>/tmp/tb/ip"
            "&&chmod +x /tmp/tb/ip&&"
        )
        run_path = f"/tmp/tb:{base_path}"
    elif ip_fallback == "route":
        shim = (
            "mkdir -p /tmp/tb&&printf '#!/bin/sh\\nroute -n|awk \\047NR>2&&\\0442!=\\0420.0.0.0\\042&&\\0442!=\\042*\\042"
            "{print \\0441,\\042via\\042,\\0442,\\042dev\\042,\\044NF}\\047\\n'>/tmp/tb/ip&&chmod +x /tmp/tb/ip&&"
        )
        run_path = f"/tmp/tb:{base_path}"
    else:
        shim = ""
        run_path = base_path
    pin_cmd = ""
    clean_vpn_ip = (vpn_pin_ip or "").strip()
    if mode == "upgrade" and is_valid_ipv4(clean_vpn_ip):
        # Toon overschrijft /etc/hosts bij elke reboot; pin een werkend TCP/443 IP vlak voor OpenVPN start.
        pin_cmd = f"sed -i /vpn\\.eneco/d /etc/hosts;echo '{clean_vpn_ip} vpn.eneco.toon.eu'>>/etc/hosts;"
    return (
        f"[ -f /etc/profile ]&&. /etc/profile >/dev/null 2>&1;"
        f"{shim}"
        f"export PATH={run_path};"
        f"{pin_cmd}"
        f"curl -fNks {UPDATE_ROOTED_URL} -o /root/update-rooted.sh"
        f"&&chmod +x /root/update-rooted.sh&&sh /root/update-rooted.sh{flag}"
    )

DEFAULT_TEST_PAYLOAD = (
    "#!/bin/sh\n"
    "iptables -I HCB-INPUT -p tcp --dport 80 -j ACCEPT 2>/dev/null\n"
    "mkdir -p /qmf/www/rsrc\n"
    "echo \"We have connection\" > /qmf/www/rsrc/log\n"
    "echo \"Do not touch the screen of your Toon\" >> /qmf/www/rsrc/log\n"
    "/qmf/bin/bxt -d :happ_usermsg -s Notification -n CreateNotification "
    "-a type -v task -a subType -v notify -a text -v \"Restarting your GUI\" 2>/dev/null >/dev/null\n"
    "sleep 2\n"
    "/qmf/bin/bxt -d :happ_usermsg -s Notification -n CreateNotification "
    "-a type -v task -a subType -v notify -a text -v \"Please wait...\" 2>/dev/null >/dev/null\n"
    "sleep 2\n"
    "echo \"### Reached End Of Job ###\" >> /qmf/www/rsrc/log\n"
    "killall -9 qt-gui\n"
)

def build_root_payload(extra_ui: str = "none", auto_switch: bool = False) -> str:
    """Bouw het zelfvoorzienende Toon 1 & 2 root-script met optionele extra UI-app."""
    ui = extra_ui if extra_ui in ("none", "freetoon", "retoon") else "none"
    cmd = f'exec /bin/sh /tmp/toon_apply_root.sh "{PAYLOAD_BASE_URL_TOKEN}/assets"'
    if ui != "none":
        switch_flag = "1" if auto_switch else "0"
        cmd = f'{cmd} "{ui}" "{switch_flag}"'
    return (
        "#!/bin/sh\n"
        "[ -f /tmp/toon_root_done ] || [ -d /tmp/toon_root_running.lock ] && exit 0\n"
        "iptables -I HCB-INPUT -p tcp --dport 80 -j ACCEPT >/dev/null 2>&1\n"
        "mkdir -p /qmf/www/rsrc\n"
        "echo \"Downloading toon_apply_root.sh from "
        + PAYLOAD_BASE_URL_TOKEN
        + "...\" > /qmf/www/rsrc/log\n"
        "curl -fNks --connect-timeout 5 --max-time 30 "
        + PAYLOAD_BASE_URL_TOKEN
        + "/assets/toon_apply_root.sh -o /tmp/toon_apply_root.sh >> /qmf/www/rsrc/log 2>&1 || exit 1\n"
        "chmod +x /tmp/toon_apply_root.sh\n"
        + cmd
        + "\n"
    )


SELF_CONTAINED_ROOT_PAYLOAD = build_root_payload("none", False)

EXTRA_UI_INFO: dict[str, str] = {
    "none": (
        "Standaard (aanbevolen): behoudt de bekende Toon-interface, geroot met SSH + ToonStore. "
        "Je kunt FreeToon of ReToon later altijd nog handmatig installeren."
    ),
    "freetoon": (
        "FreeToon (voor iedereen geschikt): moderne, snelle LVGL-interface (klok/dimscherm, Buienradar, Afvalkalender, "
        "HomeWizard P1, ESPHome/HA). De ToonStore-app wordt lokaal meegeïnstalleerd en je kunt altijd terug naar standaard Toon."
    ),
    "retoon": (
        "ReToon — vooral interessant als je al Home Assistant gebruikt in huis: maakt van de Toon een Home Assistant "
        "wandpaneel (live dashboards, MQTT, Z-Wave JS) + basis-thermostaat. Let op: nog in testfase volgens de makers "
        "(nog niet getest op een echte cv-ketel; apart OS-image van 13–29 MB)."
    ),
}

SSH_CHECK_PAYLOAD = (
    "#!/bin/sh\n"
    "iptables -I HCB-INPUT -p tcp --dport 80 -j ACCEPT >/dev/null 2>&1\n"
    "mkdir -p /qmf/www/rsrc\n"
    "echo \"Diagnose gestart\" > /qmf/www/rsrc/log\n"
    "ps | grep dropbear >> /qmf/www/rsrc/log\n"
    "id >> /qmf/www/rsrc/log\n"
    "ps | grep dropbear > /tmp/toon_root_check.txt\n"
    "id >> /tmp/toon_root_check.txt\n"
    "echo \"### Reached End Of Job ###\" >> /qmf/www/rsrc/log\n"
)

CREDITS_REPOS = [
    ("ToonSoftwareCollective — Root-A-Toon & Toon-ecosystem (inspiratie & IPK/QML-pakketten)", "https://github.com/ToonSoftwareCollective/Root-A-Toon"),
    ("ToonSoftwareCollective/update-rooted (firmware-upgrade na rooten via SSH)", "https://github.com/ToonSoftwareCollective/update-rooted"),
    ("timkoers/Root-A-Toon (payload-flow & dropbear IPK-pakketten)", "https://github.com/timkoers/Root-A-Toon"),
    ("ToonSoftwareCollective/Root-A-Toon-USB-Stick (activatie- & logflow)", "https://github.com/ToonSoftwareCollective/Root-A-Toon-USB-Stick"),
    ("ToonSoftwareCollective/freetoon & ToonzDev/freetoon-lvgl (FreeToon — IerlandFan)", "https://github.com/ToonSoftwareCollective/freetoon"),
    ("ToonSoftwareCollective/ReToon & ReToon-images (Home Assistant wandpaneel-OS)", "https://github.com/ToonSoftwareCollective/ReToon"),
]


def build_payload_timeout_guidance(
    fw_arch: str,
    fw_ver: str,
    dpc_seen: bool,
    payload_url: str,
    payload_port: int = 31080,
) -> tuple[str, str, tuple[str, ...]]:
    """Bepaal (level, message, actions) wanneer Toon na GetUpgrade geen payload ophaalt."""
    arch_norm = (fw_arch or "").strip().lower()
    ver_norm = (fw_ver or "").strip()
    fw_tag = " ".join(p for p in (arch_norm, ver_norm) if p)

    major_ver: int | None = None
    if ver_norm:
        first_part = ver_norm.split(".", 1)[0]
        if first_part.isdigit():
            major_ver = int(first_part)

    is_aws_100 = bool(ver_norm and re.match(r"^5\.\d+\.100$", ver_norm))
    if is_aws_100:
        if arch_norm == "qb2":
            return (
                "err",
                f"Toon 1 draait op firmware {fw_tag} (AWS IoT-testgroep).\n"
                "Op deze versie werkt de software-only methode via GetUpgrade meestal niet. "
                "Controleer eerst firewall/WAN; blijft hij hangen, dan is voor Toon 1 op 5.xx.100 meestal ToonRooter nodig.",
                ("fw", "router"),
            )
        return (
            "err",
            f"Toon draait op firmware {fw_tag} (AWS IoT-testgroep).\n"
            "Op deze versie werkt deze root-methode niet. Zet de Toon eerst terug naar recovery-firmware 4.9.x:\n"
            "• Houd de resetknop onderaan het scherm ingedrukt tijdens herstart -> tik op het scherm -> "
            "BLIJF vasthouden tot na de melding 'over 3 seconden herstart'.",
            ("recovery",),
        )

    if major_ver is not None and major_ver < 5:
        port_hint = (
            "• Payload-poort staat niet op 80: zet Payload-poort op Tab 1 naar 80 voor de kortste 16-teken curl-string (`7.;curl r.t|sh;;`), "
            "want de GetUpgrade-buffer op Toon (met name 4.9.x) breekt af als de string te lang wordt (zoals met IP + ':31080')."
            if int(payload_port) != 80
            else "• Standaard gebruikt Toon de 16-teken host `r.t` (`7.;curl r.t|sh;;`) via onze DNS-server. "
            "Gebruik je een hotspot/router die `1.0.0.1` routeert naar je laptop, vink dan op Tab 1 eventueel 'Korte injectie 1.1' aan. "
            "Klik ook op 'Windows Firewall Openzetten' (voor TCP/80) of pauzeer aparte antivirus-firewalls."
        )
        return (
            "warn",
            f"GetUpgrade op :31080 is ontvangen ({fw_tag}, <5.x), maar Toon haalde {payload_url} na 60s niet op.\n"
            f"{port_hint}\n"
            "• Tik op Toon op Instellingen -> Software. Reageert Toon niet meer? Haal Toon 10s van de stroom en zet op travelrouters (bijv. GL.iNet) AP Isolation + DNS Rebinding Protection UIT en haal WAN los.",
            ("fw", "router", "selftest"),
        )

    if (major_ver is not None and major_ver >= 5) or dpc_seen:
        fw_desc = fw_tag if fw_tag else "nieuwere 5.x-firmware"
        if arch_norm == "qb2":
            return (
                "warn",
                f"GetUpgrade verstuurd naar Toon 1 ({fw_desc}), maar de Toon haalt de payload niet op.\n"
                "• Klik op 'Windows Firewall Openzetten', zet Client/AP Isolation uit en haal tijdelijk WAN/internet van de router los.\n"
                "• Op nieuwere gepatchte Toon 1-firmware (boven 5.0.x) werkt deze software-injectie soms niet meer (dan is ToonRooter nodig).",
                ("fw", "router"),
            )
        return (
            "warn",
            f"GetUpgrade verstuurd naar {fw_desc}, maar de Toon haalt de payload niet op.\n"
            "• Staat de Toon niet op recovery 4.9.x (bijv. door een automatische update na activatie)? "
            "Voer dan eerst Toon 2 recovery naar 4.9.x uit (houd resetknop vast tot na 'over 3 seconden herstart').\n"
            "• Zit hij wél op 5.0.x? Klik op 'Windows Firewall Openzetten' en haal tijdelijk WAN/internet van de router los.",
            ("recovery", "fw", "router"),
        )

    return (
        "warn",
        f"GetUpgrade verstuurd, maar de Toon haalt de payload op {payload_url} na 60s nog niet op.\n"
        "• Klik op 'Windows Firewall Openzetten' en schakel een eventuele aparte antivirus-firewall tijdelijk uit.\n"
        "• Zet Client/AP Isolation en DNS Rebinding Protection op de router uit en haal bij internet op de router tijdelijk WAN los.",
        ("fw", "router", "recovery"),
    )


def run_local_self_test(
    laptop_ip: str,
    dns_port: int,
    sc_port: int,
    payload_port: int,
    dns_host: str = "127.0.0.1",
    sc_host: str = "127.0.0.1",
    payload_host: str = "127.0.0.1",
    inject_host: str = SHORT_PAYLOAD_DOMAIN,
) -> list[tuple[bool, str]]:
    """Voer een non-destructieve lokale test uit tegen DNS, Service Center en Payload-server."""
    results: list[tuple[bool, str]] = []

    # 1. DNS test (feed.hae.int & korte r.t host -> laptop_ip)
    try:
        expected_ip_bytes = socket.inet_aton(laptop_ip)
        dns_domains: list[tuple[int, str, bytes]] = [
            (0xBEEF, "feed.hae.int", b"\x04feed\x03hae\x03int\x00"),
        ]
        if inject_host == SHORT_PAYLOAD_DOMAIN:
            dns_domains.append((0xBEF0, SHORT_PAYLOAD_DOMAIN, b"\x01r\x01t\x00"))
        for tx_id, dom_label, qname_bytes in dns_domains:
            query_pkt = struct.pack("!HHHHHH", tx_id, 0x0100, 1, 0, 0, 0) + qname_bytes + struct.pack("!HH", 1, 1)
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.settimeout(2.0)
                sock.sendto(query_pkt, (dns_host, dns_port))
                resp, _ = sock.recvfrom(4096)
            parsed = parse_dns_query(resp)
            if parsed.tx_id == tx_id and resp.endswith(expected_ip_bytes):
                results.append((True, f"DNS {dns_host}:{dns_port} OK — {dom_label} -> {laptop_ip}"))
            else:
                results.append((False, f"DNS {dns_host}:{dns_port} gaf onverwacht antwoord voor {dom_label}."))
    except Exception as exc:
        results.append((False, f"DNS {dns_host}:{dns_port} test mislukt: {exc}"))

    headers = {"X-Toon-SelfTest": "1"}

    # 2. Service Center token test
    try:
        r_tok = requests.get(
            f"http://{sc_host}:{sc_port}/device-token-service/token",
            headers=headers,
            timeout=2.0,
        )
        data = r_tok.json()
        if r_tok.status_code == 200 and "access_token" in data:
            results.append((True, f"Service Center {sc_host}:{sc_port} token endpoint OK"))
        else:
            results.append((False, f"Service Center {sc_host}:{sc_port} token gaf HTTP {r_tok.status_code}"))
    except Exception as exc:
        results.append((False, f"Service Center {sc_host}:{sc_port} token test mislukt: {exc}"))

    # 3. Service Center GetUpgrade XML test
    try:
        sample_xml = (
            '<action class="request" commonname="selftest-toon" requestid="99">'
            "<u:GetUpgrade/></action>"
        )
        r_upg = requests.post(
            f"http://{sc_host}:{sc_port}/hcb_config",
            data=sample_xml.encode("utf-8"),
            headers=headers,
            timeout=2.0,
        )
        expected_inject = f"curl {inject_host}|sh" if int(payload_port) == 80 else f"curl {inject_host}:{int(payload_port)}|sh"
        if (
            r_upg.status_code == 200
            and "<DoUpgrade>true</DoUpgrade>" in r_upg.text
            and expected_inject in r_upg.text
        ):
            results.append((True, f"Service Center {sc_host}:{sc_port} GetUpgrade injectie OK"))
        else:
            results.append((False, f"Service Center {sc_host}:{sc_port} GetUpgrade gaf onverwachte response"))
    except Exception as exc:
        results.append((False, f"Service Center {sc_host}:{sc_port} GetUpgrade test mislukt: {exc}"))

    # 4. Payload server test
    try:
        r_pl = requests.get(
            f"http://{payload_host}:{payload_port}/payload.sh",
            headers=headers,
            timeout=2.0,
        )
        if r_pl.status_code == 200 and len(r_pl.text.strip()) > 0:
            results.append((True, f"Payload-server {payload_host}:{payload_port} levert script ({len(r_pl.text)} tekens)"))
        else:
            results.append((False, f"Payload-server {payload_host}:{payload_port} gaf lege/foute response"))
    except Exception as exc:
        results.append((False, f"Payload-server {payload_host}:{payload_port} test mislukt: {exc}"))

    return results


class ToonRootGUI:
    """Hoofdvenster met stapsgewijze begeleiding, gated UniFi-setup, preflight checks en cleanup."""

    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title(f"Toon 1 & 2 Root Assistent v{__version__}")
        self.root.geometry("1100x900")
        self.root.minsize(940, 780)

        self._is_closing = False
        self._unifi_busy = False
        self._unifi_verified = False
        self._selftest_busy = False
        self._extra_fetch_busy = False
        self._extra_apps_checked_online = False
        self._update_check_busy = False
        self._latest_update_info: UpdateCheckResult | None = None
        self._update_check_after_id: str | None = None
        self._update_dialog: tk.Toplevel | None = None
        self._auto_prompted_version: str = ""
        self._loading_settings = False
        self._last_local_url = "https://192.168.1.1"
        self._saved_new_psk = "ToonRoot2026!"

        self.dns_server: LocalDNSServer | None = None
        self.toon_runtime: ToonRootRuntime | None = None
        self.created_network_id: str | None = None
        self.created_wifi_id: str | None = None
        self.modified_wifi_snapshot: tuple[str, dict] | None = None
        self._sites_cache: list[dict] = []
        self._console_map: dict[str, str] = {}
        self._existing_wifi_map: dict[str, dict] = {}
        self._detected_gateway: str | None = get_default_gateway_ipv4()
        self._detected_toon_ip: str = ""
        self._toon_other_dns_hit: tuple[str, str] | None = None
        self._log_poll_stop: threading.Event | None = None
        self._log_poll_thread: threading.Thread | None = None
        self._log_poll_ip: str = ""
        self._log_poll_seen_lines: list[str] = []
        self._ssh_config_saved_ips: set[str] = set()
        self._pending_close_cleanup: bool = False
        self._payload_watchdog_id: str | None = None
        self._stage_state: dict[str, bool] = {
            "dns": False,
            "sc": False,
            "activation": False,
            "activation_done": False,
            "upgrade": False,
            "payload": False,
            "payload_done": False,
        }

        self._step_badges: dict[str, tk.Label] = {}
        self._live_checks: dict[str, tk.Label] = {}
        self._step2b_widgets: list[tuple[tk.Widget, str]] = []
        self._ui_queue: queue.SimpleQueue[Callable[[], None]] = queue.SimpleQueue()
        self._ui_pump_id: str | None = None
        self._settings_path = os.path.join(os.path.expanduser("~"), ".toon_root_settings.json")
        self.profile_store = SiteProfileStore()

        self._build_ui()
        self._load_settings()
        self._init_profiles_ui()
        self._apply_detected_gateway_default()
        self._sync_vlan_dns_suggestion(force=False)
        self._set_step2b_unlocked(False)
        self._refresh_ips()
        self._on_router_mode_changed()
        self._run_preflight_checks()
        self._refresh_cleanup_status()
        self._schedule_ui_pump()
        try:
            self._update_check_after_id = self.root.after(
                900, lambda: self._check_for_updates_async(user_initiated=False)
            )
        except (tk.TclError, RuntimeError):
            self._update_check_after_id = None

    def _schedule_ui_pump(self) -> None:
        if self._is_closing:
            return
        try:
            if self.root.winfo_exists():
                self._ui_pump_id = self.root.after(25, self._drain_ui_queue)
        except (tk.TclError, RuntimeError):
            self._ui_pump_id = None

    def _drain_ui_queue_once(self) -> None:
        while not self._is_closing:
            try:
                fn = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            self._run_if_alive(fn)

    def _drain_ui_queue(self) -> None:
        self._ui_pump_id = None
        self._drain_ui_queue_once()
        self._schedule_ui_pump()

    def _safe_ui(self, fn: Callable[[], None]) -> None:
        if self._is_closing:
            return
        if threading.current_thread() is threading.main_thread():
            self._run_if_alive(fn)
            return
        self._ui_queue.put(fn)
        try:
            self.root.after(0, self._drain_ui_queue_once)
        except (tk.TclError, RuntimeError):
            # Hoofdthread zit nog niet in mainloop; periodieke UI-pump pakt dit item op.
            pass

    def _run_if_alive(self, fn: Callable[[], None]) -> None:
        if self._is_closing:
            return
        try:
            if self.root.winfo_exists():
                fn()
        except tk.TclError:
            pass

    def _configure_theme(self) -> None:
        """Configureer een hoog-contrast, modern ttk-thema met duidelijke focus- en statuskleuren."""
        self.root.configure(bg="#e8edf3")
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass

        bg_win = "#e8edf3"
        bg_card = "#ffffff"
        fg_main = "#0f172a"
        fg_muted = "#334155"
        border_col = "#94a3b8"
        accent = "#1d4ed8"
        accent_hover = "#1e40af"
        focus_col = "#2563eb"
        danger = "#b91c1c"
        danger_hover = "#991b1b"

        style.configure(".", font=("Segoe UI", 9), background=bg_win, foreground=fg_main)
        style.configure("TFrame", background=bg_win)
        style.configure("Card.TFrame", background=bg_card)
        style.configure("TLabel", background=bg_win, foreground=fg_main)
        style.configure("Card.TLabel", background=bg_card, foreground=fg_main)
        style.configure("Hint.TLabel", background=bg_card, foreground=fg_muted)

        style.configure(
            "TLabelframe",
            background=bg_card,
            bordercolor=border_col,
            relief="solid",
            borderwidth=1,
        )
        style.configure(
            "TLabelframe.Label",
            background=bg_card,
            foreground=fg_main,
            font=("Segoe UI", 10, "bold"),
        )

        # In LabelFrames moeten child-widgets de witte kaartachtergrond overnemen
        style.configure("Card.TRadiobutton", background=bg_card, foreground=fg_main, font=("Segoe UI", 9, "bold"))
        style.configure("Card.TCheckbutton", background=bg_card, foreground=fg_main)

        style.configure(
            "TNotebook",
            background=bg_win,
            borderwidth=0,
            tabmargins=(2, 4, 2, 0),
        )
        style.configure(
            "TNotebook.Tab",
            background="#d5dfec",
            foreground="#1e293b",
            padding=(14, 7),
            font=("Segoe UI", 9, "bold"),
            borderwidth=1,
        )
        style.map(
            "TNotebook.Tab",
            background=[("selected", bg_card), ("active", "#e2e8f0")],
            foreground=[("selected", accent), ("active", fg_main)],
            padding=[("selected", (16, 9))],
        )

        style.configure(
            "TEntry",
            fieldbackground="#ffffff",
            foreground=fg_main,
            bordercolor=border_col,
            lightcolor=focus_col,
            darkcolor=border_col,
            insertcolor=fg_main,
            padding=(6, 4),
        )
        style.map(
            "TEntry",
            fieldbackground=[("disabled", "#e2e8f0")],
            foreground=[("disabled", "#64748b")],
            bordercolor=[("focus", focus_col), ("disabled", "#cbd5e1")],
        )

        style.configure(
            "TCombobox",
            fieldbackground="#ffffff",
            background="#f1f5f9",
            foreground=fg_main,
            bordercolor=border_col,
            lightcolor=focus_col,
            arrowcolor=fg_main,
            padding=(6, 4),
        )
        style.map(
            "TCombobox",
            fieldbackground=[("disabled", "#e2e8f0"), ("readonly", "#f8fafc")],
            foreground=[("disabled", "#64748b"), ("readonly", fg_main)],
            bordercolor=[("focus", focus_col), ("disabled", "#cbd5e1")],
        )

        style.configure(
            "TButton",
            background="#f1f5f9",
            foreground=fg_main,
            bordercolor=border_col,
            focuscolor=focus_col,
            font=("Segoe UI", 9, "bold"),
            padding=(10, 5),
        )
        style.map(
            "TButton",
            background=[("disabled", "#e2e8f0"), ("pressed", "#cbd5e1"), ("active", "#e2e8f0")],
            foreground=[("disabled", "#64748b")],
            bordercolor=[("focus", focus_col), ("disabled", "#cbd5e1")],
        )

        style.configure(
            "Primary.TButton",
            background=accent,
            foreground="#ffffff",
            bordercolor="#1e3a8a",
            focuscolor="#93c5fd",
            font=("Segoe UI", 9, "bold"),
            padding=(12, 6),
        )
        style.map(
            "Primary.TButton",
            background=[("disabled", "#cbd5e1"), ("pressed", "#1e3a8a"), ("active", accent_hover)],
            foreground=[("disabled", "#64748b"), ("active", "#ffffff")],
            bordercolor=[("focus", "#93c5fd"), ("disabled", "#cbd5e1")],
        )

        style.configure(
            "Danger.TButton",
            background=danger,
            foreground="#ffffff",
            bordercolor="#7f1d1d",
            focuscolor="#fca5a5",
            font=("Segoe UI", 9, "bold"),
            padding=(12, 6),
        )
        style.map(
            "Danger.TButton",
            background=[("disabled", "#cbd5e1"), ("pressed", "#7f1d1d"), ("active", danger_hover)],
            foreground=[("disabled", "#64748b"), ("active", "#ffffff")],
            bordercolor=[("focus", "#fca5a5"), ("disabled", "#cbd5e1")],
        )

    def _build_ui(self) -> None:
        self._configure_theme()

        header = ttk.Frame(self.root, padding=(12, 10, 12, 6))
        header.pack(fill="x")

        steps_frame = ttk.LabelFrame(header, text="Stappenplan & Live Voortgang", padding=8)
        steps_frame.pack(fill="x", pady=(0, 8))

        step_defs = [
            ("preflight", "1. Systeem & IP"),
            ("unifi", "2. Router / Wi-Fi"),
            ("servers", "3. Servers Actief"),
            ("toon_contact", "4. Toon Contact"),
            ("payload", "5. Payload"),
            ("cleanup", "6. Opgeruimd"),
        ]
        for idx, (key, label) in enumerate(step_defs):
            lbl = tk.Label(
                steps_frame,
                text=label,
                bd=0,
                highlightthickness=2,
                highlightbackground="#cbd5e1",
                padx=8,
                pady=6,
                font=("Segoe UI", 9, "bold"),
                bg="#e2e8f0",
                fg="#334155",
            )
            lbl.pack(side="left", expand=True, fill="x", padx=(0 if idx == 0 else 6, 0))
            self._step_badges[key] = lbl

        top_status = tk.Frame(
            header,
            bg="#0f172a",
            padx=12,
            pady=10,
            highlightthickness=1,
            highlightbackground="#334155",
        )
        top_status.pack(fill="x")

        self._tab_default_banners = {
            0: "Stap 1: Controleer of deze laptop klaar is en kies het juiste netwerk-IP.",
            1: "Stap 2: Stel je router / test-Wi-Fi in (UniFi gaat automatisch; elke andere router handmatig).",
            2: "Stap 3: Start de root-servers, verbind je Toon en volg de voortgang live.",
            3: "Stap 4: Live logboek — kopieer of bewaar de regels als er ergens een fout optreedt.",
        }
        self.status_var = tk.StringVar(value=self._tab_default_banners[0])
        tk.Label(
            top_status,
            textvariable=self.status_var,
            bg="#0f172a",
            fg="#f8fafc",
            font=("Segoe UI", 10, "bold"),
            anchor="w",
        ).pack(side="left", fill="x", expand=True)

        ttk.Button(top_status, text="Credits", command=self._show_credits).pack(side="right", padx=(8, 0))
        self.btn_update_check = ttk.Button(
            top_status,
            text=f"v{__version__} • Check Update",
            command=self._on_update_button_clicked,
        )
        self.btn_update_check.pack(side="right", padx=(8, 0))

        self.notebook = ttk.Notebook(self.root)
        self.notebook.pack(fill="both", expand=True, padx=12, pady=(4, 10))

        self._build_tab_preflight()
        self._build_tab_unifi()
        self._build_tab_execution()
        self._build_tab_logs()

        self.notebook.bind("<<NotebookTabChanged>>", self._on_tab_changed)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    def _on_tab_changed(self, _event: object = None) -> None:
        try:
            idx = self.notebook.index("current")
        except tk.TclError:
            return
        cur_status = self.status_var.get().strip()
        if idx in self._tab_default_banners and (
            not cur_status or cur_status in self._tab_default_banners.values()
        ):
            self.status_var.set(self._tab_default_banners[idx])
        tab2_focus = (
            self.manual_instructions_text
            if self.router_mode_var.get() == "manual"
            else (self.key_entry if not self._unifi_verified else self.existing_wifi_combo)
        )
        focus_targets = {
            0: self.ip_combo,
            1: tab2_focus,
            2: self.btn_start if not (self.dns_server and self.dns_server.is_running) else self.btn_stop,
            3: self.log_box,
        }
        target = focus_targets.get(idx)
        if target is not None:
            try:
                target.focus_set()
            except tk.TclError:
                pass

    def _build_tab_preflight(self) -> None:
        tab = ttk.Frame(self.notebook, padding=10)
        self.notebook.add(tab, text="1. Controle & Laptop-IP")

        intro = (
            "Doel: Controleer of deze laptop klaar is om met je Toon te verbinden en hem veilig te rooten.\n"
            "• Kies hieronder je netwerk-IP, stel in Stap 2 je Wi-Fi in (elke router werkt — UniFi gaat automatisch), en start daarna in Stap 3."
        )
        ttk.Label(tab, text=intro, foreground="#1e293b", justify="left").pack(anchor="w", pady=(0, 8))

        ip_frame = ttk.LabelFrame(tab, text="Netwerk-instellingen", padding=10)
        ip_frame.pack(fill="x", pady=(0, 8))

        top_net = ttk.Frame(ip_frame, style="Card.TFrame")
        top_net.pack(fill="x")
        ttk.Label(top_net, text="Jouw netwerk-IP (Laptop IPv4):", style="Card.TLabel").pack(side="left", padx=(0, 6))
        self.ip_var = tk.StringVar()
        self.ip_combo = ttk.Combobox(top_net, textvariable=self.ip_var, width=20)
        self.ip_combo.pack(side="left", padx=(0, 6))
        self.ip_combo.bind("<<ComboboxSelected>>", lambda _e: self._run_preflight_checks(user_initiated=True))
        ttk.Button(top_net, text="Ververs IP's", command=self._on_refresh_ips).pack(side="left")

        self.upstream_dns_var = tk.StringVar(value="1.1.1.1")
        self.payload_port_var = tk.StringVar(value="80")
        self.auto_payload_port_var = tk.BooleanVar(value=True)
        self.use_1_1_inject_var = tk.BooleanVar(value=False)

        self._adv_net_visible = False
        self._btn_adv_net = ttk.Button(
            top_net,
            text="Geavanceerde poort-/DNS-opties ▸",
            command=self._toggle_adv_net_panel,
        )
        self._btn_adv_net.pack(side="right")

        self._adv_net_frame = ttk.Frame(ip_frame, style="Card.TFrame")
        ttk.Label(self._adv_net_frame, text="Upstream DNS:", style="Card.TLabel").grid(
            row=0, column=0, sticky="w", padx=4, pady=4
        )
        upstream_entry = ttk.Entry(self._adv_net_frame, textvariable=self.upstream_dns_var, width=15)
        upstream_entry.grid(row=0, column=1, sticky="w", padx=4, pady=4)
        upstream_entry.bind("<FocusOut>", lambda _e: self._run_preflight_checks())
        upstream_entry.bind("<Return>", lambda _e: self._run_preflight_checks(user_initiated=True))

        ttk.Label(self._adv_net_frame, text="Payload-poort:", style="Card.TLabel").grid(
            row=0, column=2, sticky="w", padx=(16, 4), pady=4
        )
        port_entry = ttk.Entry(self._adv_net_frame, textvariable=self.payload_port_var, width=8)
        port_entry.grid(row=0, column=3, sticky="w", padx=4, pady=4)
        port_entry.bind("<FocusOut>", lambda _e: self._run_preflight_checks())
        port_entry.bind("<Return>", lambda _e: self._run_preflight_checks(user_initiated=True))
        ttk.Button(
            self._adv_net_frame,
            text="Kies Vrije Poort",
            command=self._pick_free_payload_port,
        ).grid(row=0, column=4, sticky="w", padx=(10, 4), pady=4)

        ttk.Checkbutton(
            self._adv_net_frame,
            text="Kies automatisch 31080 (of vrije poort) indien payload-poort bezet is (80 = aanbevolen)",
            variable=self.auto_payload_port_var,
            style="Card.TCheckbutton",
        ).grid(row=1, column=0, columnspan=5, sticky="w", padx=4, pady=(2, 0))
        ttk.Checkbutton(
            self._adv_net_frame,
            text="Alleen voor hotspot/static-route: gebruik '1.1' (1.0.0.1) i.p.v. DNS 'r.t' (laat uit bij gewone router/Opal)",
            variable=self.use_1_1_inject_var,
            command=lambda: self._run_preflight_checks(user_initiated=True),
            style="Card.TCheckbutton",
        ).grid(row=2, column=0, columnspan=5, sticky="w", padx=4, pady=(2, 0))

        checks_box = ttk.LabelFrame(tab, text="Automatische Systeemcontrole", padding=10)
        checks_box.pack(fill="both", expand=True)

        self.checks_text = tk.Text(
            checks_box,
            height=13,
            bg="#f8fafc",
            fg="#0f172a",
            font=("Consolas", 10),
            wrap="word",
            padx=8,
            pady=6,
            highlightthickness=1,
            highlightbackground="#94a3b8",
            highlightcolor="#2563eb",
        )
        self.checks_text.tag_configure("ok", foreground="#15803d", font=("Consolas", 10, "bold"))
        self.checks_text.tag_configure("warn", foreground="#b45309", font=("Consolas", 10, "bold"))
        self.checks_text.tag_configure("err", foreground="#b91c1c", font=("Consolas", 10, "bold"))
        self.checks_text.tag_configure("info", foreground="#334155")
        self._make_text_readonly_copyable(self.checks_text)
        self.checks_text.pack(fill="both", expand=True)

        self._preflight_fix_row = ttk.Frame(checks_box, style="Card.TFrame")
        self._preflight_fix_row.pack(fill="x", pady=(8, 0))
        self.btn_relaunch_admin = ttk.Button(
            self._preflight_fix_row,
            text="Herstart als Administrator",
            command=self._relaunch_as_admin,
        )
        self.btn_relaunch_admin.pack(side="left")
        ttk.Button(
            self._preflight_fix_row,
            text="DNS & Poort Hulp",
            command=self._diagnose_port_53,
        ).pack(side="left", padx=(6, 0))
        self.btn_firewall_fix = ttk.Button(
            self._preflight_fix_row,
            text="Windows Firewall Openzetten",
            command=self._add_firewall_rules,
        )
        self.btn_firewall_fix.pack(side="left", padx=(6, 0))
        self.btn_sync_vlan_dns = ttk.Button(
            self._preflight_fix_row,
            text="Sync UniFi VLAN DNS -> Laptop-IP",
            command=self._sync_unifi_dns_to_laptop_ip,
            state="disabled",
        )
        ttk.Button(
            self._preflight_fix_row,
            text="Kopieer Controle",
            command=self._copy_checks,
        ).pack(side="right")

        btn_row = ttk.Frame(checks_box, style="Card.TFrame")
        btn_row.pack(fill="x", pady=(8, 0))
        ttk.Button(
            btn_row,
            text="Controleer Alles Opnieuw",
            command=lambda: self._run_preflight_checks(user_initiated=True),
        ).pack(side="left")
        ttk.Button(
            btn_row,
            text="Volgende: Stap 2 (Router / Wi-Fi) ->",
            command=lambda: self.notebook.select(1),
            style="Primary.TButton",
        ).pack(side="right")

    def _toggle_adv_net_panel(self, force_show: bool | None = None) -> None:
        show = (not self._adv_net_visible) if force_show is None else bool(force_show)
        self._adv_net_visible = show
        if show:
            self._adv_net_frame.pack(fill="x", pady=(6, 0))
            self._btn_adv_net.configure(text="Geavanceerde poort-/DNS-opties ▾")
        else:
            self._adv_net_frame.pack_forget()
            self._btn_adv_net.configure(text="Geavanceerde poort-/DNS-opties ▸")

    def _build_tab_unifi(self) -> None:
        tab = ttk.Frame(self.notebook, padding=10)
        self.notebook.add(tab, text="2. Router / Wi-Fi Setup")

        self.router_mode_var = tk.StringVar(value="unifi")
        self.profile_var = tk.StringVar(value="Standaard")
        self.auto_save_key_var = tk.BooleanVar(value=True)
        self.profile_key_status_var = tk.StringVar(value="Geen opgeslagen API-key voor dit profiel.")
        self.conn_mode_var = tk.StringVar(value="local")
        self.unifi_url_var = tk.StringVar(value="https://192.168.1.1")
        self.unifi_console_var = tk.StringVar(value="[Lokale Console (direct)]")
        self.unifi_key_var = tk.StringVar(value="")
        self.unifi_site_var = tk.StringVar(value="")
        self.vlan_id_var = tk.StringVar(value="99")
        self.vlan_name_var = tk.StringVar(value="ToonRoot")
        self.subnet_var = tk.StringVar(value="192.168.99.1/24")
        self.vlan_dns_var = tk.StringVar(value="192.168.99.10")
        self.ssid_var = tk.StringVar(value="Toon-Root-Lab")
        self.psk_var = tk.StringVar(value="ToonRoot2026!")
        self.psk_label_var = tk.StringVar(value="Wi-Fi Wachtwoord:")
        self.wifi_band_var = tk.StringVar(value="2.4")
        self.existing_wifi_var = tk.StringVar(value="[Nieuwe test-Wi-Fi aanmaken]")
        self.unifi_ignore_ssl_var = tk.BooleanVar(value=True)
        self.show_key_var = tk.BooleanVar(value=False)

        router_type_box = ttk.LabelFrame(tab, text="Kies je router-type voor Stap 2", padding=6)
        router_type_box.pack(fill="x", pady=(0, 5))
        ttk.Radiobutton(
            router_type_box,
            text="UniFi Router / Cloud Connector (automatisch VLAN & Wi-Fi)",
            variable=self.router_mode_var,
            value="unifi",
            command=self._on_router_mode_changed,
            style="Card.TRadiobutton",
        ).pack(side="left", padx=(4, 16))
        ttk.Radiobutton(
            router_type_box,
            text="Thuisrouter / Andere router (Ziggo, KPN, Fritz!Box, travelrouter)",
            variable=self.router_mode_var,
            value="manual",
            command=self._on_router_mode_changed,
            style="Card.TRadiobutton",
        ).pack(side="left")

        nav_row = ttk.Frame(tab)
        nav_row.pack(fill="x", side="bottom", pady=(6, 0))
        ttk.Button(
            nav_row,
            text="<- Terug naar Stap 1 (Ververs IP's)",
            command=lambda: (self._on_refresh_ips(), self.notebook.select(0)),
        ).pack(side="left")
        ttk.Button(
            nav_row,
            text="Volgende: Stap 3 (Start & Rooten) ->",
            command=self._go_to_step3_from_tab2,
            style="Primary.TButton",
        ).pack(side="right")

        self.unifi_container = ttk.Frame(tab)
        self.unifi_container.pack(fill="both", expand=True)

        # Profielbeheer: optioneel en standaard compact ingeklapt voor thuisgebruikers
        prof_box = ttk.LabelFrame(
            self.unifi_container,
            text="Locatieprofielen & API-keys (optioneel)",
            padding=6,
        )
        prof_box.pack(fill="x", pady=(0, 5))

        prof_hdr = ttk.Frame(prof_box, style="Card.TFrame")
        prof_hdr.pack(fill="x")
        self._prof_visible = False
        self._btn_prof_toggle = ttk.Button(
            prof_hdr,
            text="Profielen & key-opslag tonen ▸",
            command=self._toggle_profiles_panel,
        )
        self._btn_prof_toggle.pack(side="left")
        ttk.Label(
            prof_hdr,
            textvariable=self.profile_key_status_var,
            foreground="#1d4ed8",
            background="#ffffff",
            font=("Segoe UI", 9, "bold"),
        ).pack(side="right", padx=4)

        self._prof_body = ttk.Frame(prof_box, style="Card.TFrame")
        ttk.Label(self._prof_body, text="Profielnaam:", style="Card.TLabel").grid(
            row=0, column=0, sticky="w", padx=4, pady=2
        )
        self.profile_combo = ttk.Combobox(self._prof_body, textvariable=self.profile_var, width=24)
        self.profile_combo.grid(row=0, column=1, sticky="ew", padx=4, pady=2)
        self.profile_combo.bind("<<ComboboxSelected>>", self._on_profile_selected)

        prof_btns = ttk.Frame(self._prof_body, style="Card.TFrame")
        prof_btns.grid(row=0, column=2, columnspan=2, sticky="e", padx=4, pady=2)
        ttk.Button(prof_btns, text="Profiel / Key Opslaan", command=self._save_profile_manual).pack(
            side="left"
        )
        ttk.Button(prof_btns, text="Verwijder API-key", command=self._delete_saved_api_key).pack(
            side="left", padx=6
        )
        ttk.Button(prof_btns, text="Verwijder Profiel", command=self._delete_profile).pack(side="left")

        ttk.Checkbutton(
            self._prof_body,
            text="API-key automatisch veilig opslaan na geslaagde verbinding (Windows DPAPI)",
            variable=self.auto_save_key_var,
            style="Card.TCheckbutton",
        ).grid(row=1, column=0, columnspan=4, sticky="w", padx=4, pady=1)
        self._prof_body.columnconfigure(1, weight=1)

        # Stap 2A: Verbindingstype, URL & API-key
        step2a = ttk.LabelFrame(
            self.unifi_container,
            text="Stap 2A: Verbinden met UniFi Router (Lokaal) of UniFi Cloud Connector (api.ui.com)",
            padding=6,
        )
        step2a.pack(fill="x", pady=(0, 5))

        mode_frame = ttk.Frame(step2a, style="Card.TFrame")
        mode_frame.grid(row=0, column=0, columnspan=4, sticky="w", padx=4, pady=(0, 2))
        ttk.Label(mode_frame, text="Verbindingstype:", style="Card.TLabel").pack(side="left", padx=(0, 8))
        ttk.Radiobutton(
            mode_frame,
            text="Lokaal op Console (LAN / VPN)",
            variable=self.conn_mode_var,
            value="local",
            command=self._on_conn_mode_changed,
            style="Card.TRadiobutton",
        ).pack(side="left", padx=(0, 12))
        ttk.Radiobutton(
            mode_frame,
            text="UniFi Cloud Connector (api.ui.com — alle beheerde consoles/sites)",
            variable=self.conn_mode_var,
            value="cloud",
            command=self._on_conn_mode_changed,
            style="Card.TRadiobutton",
        ).pack(side="left")

        ttk.Label(step2a, text="Console / API URL:", style="Card.TLabel").grid(
            row=1, column=0, sticky="w", padx=4, pady=2
        )
        url_frame = ttk.Frame(step2a, style="Card.TFrame")
        url_frame.grid(row=1, column=1, sticky="ew", padx=4, pady=2)
        self.url_entry = ttk.Entry(url_frame, textvariable=self.unifi_url_var, width=24)
        self.url_entry.pack(side="left", fill="x", expand=True)
        self.btn_detect_gw = ttk.Button(
            url_frame, text="Detecteer Gateway", command=self._detect_gateway_to_url
        )
        self.btn_detect_gw.pack(side="left", padx=(4, 0))

        ttk.Label(step2a, text="API Key (X-API-Key):", style="Card.TLabel").grid(
            row=1, column=2, sticky="w", padx=(12, 4), pady=2
        )
        key_frame = ttk.Frame(step2a, style="Card.TFrame")
        key_frame.grid(row=1, column=3, sticky="ew", padx=4, pady=2)
        self.key_entry = ttk.Entry(key_frame, textvariable=self.unifi_key_var, width=24, show="*")
        self.key_entry.pack(side="left", fill="x", expand=True)
        ttk.Checkbutton(
            key_frame,
            text="Toon",
            variable=self.show_key_var,
            command=self._toggle_key_visibility,
            style="Card.TCheckbutton",
        ).pack(side="left", padx=(4, 0))

        self.chk_ignore_ssl = ttk.Checkbutton(
            step2a,
            text="Router-certificaat vertrouwen (standaard voor lokale UniFi-routers)",
            variable=self.unifi_ignore_ssl_var,
            style="Card.TCheckbutton",
        )
        self.chk_ignore_ssl.grid(row=2, column=0, columnspan=3, sticky="w", padx=4, pady=2)

        self.btn_unifi_sites = ttk.Button(
            step2a,
            text="1. Verbind & Haal Consoles/Sites Op",
            command=self._unifi_connect_and_verify,
            style="Primary.TButton",
        )
        self.btn_unifi_sites.grid(row=2, column=3, sticky="e", padx=4, pady=2)

        self.unifi_conn_label = tk.Label(
            step2a,
            text="Status: Nog niet verbonden — kies Lokaal of Cloud Connector en klik op stap 1.",
            anchor="w",
            bg="#ffffff",
            fg="#334155",
            font=("Segoe UI", 9, "bold"),
        )
        self.unifi_conn_label.grid(row=3, column=0, columnspan=4, sticky="w", padx=4, pady=(2, 0))

        step2a.columnconfigure(1, weight=1)
        step2a.columnconfigure(3, weight=1)

        # Stap 2B: Pas ontgrendeld na succesvolle verbinding
        self.unifi_feedback_var = tk.StringVar(
            value="Tip: Stap 2B wordt actief zodra Stap 2A verbonden is. DHCP deelt .20-.250 uit zodat .10 vrij blijft voor een vast laptop-IP."
        )
        ttk.Label(
            self.unifi_container,
            textvariable=self.unifi_feedback_var,
            foreground="#1e3a8a",
            font=("Segoe UI", 9, "bold"),
            wraplength=960,
            justify="left",
        ).pack(anchor="w", pady=(2, 4))

        step2b = ttk.LabelFrame(
            self.unifi_container,
            text="Stap 2B: Kies Console/Site, Bestaand of Nieuw Wi-Fi & Test-VLAN (ontgrendelt na stap 1)",
            padding=6,
        )
        step2b.pack(fill="x", pady=(0, 4))

        ttk.Label(step2b, text="Console / Router:", style="Card.TLabel").grid(
            row=0, column=0, sticky="w", padx=4, pady=2
        )
        self.console_combo = ttk.Combobox(
            step2b,
            textvariable=self.unifi_console_var,
            values=["[Lokale Console (direct)]"],
            state="readonly",
            width=30,
        )
        self.console_combo.grid(row=0, column=1, sticky="ew", padx=4, pady=2)
        self.console_combo.bind("<<ComboboxSelected>>", self._on_console_selected)

        ttk.Label(step2b, text="Site ID:", style="Card.TLabel").grid(
            row=0, column=2, sticky="w", padx=(12, 4), pady=2
        )
        self.site_combo = ttk.Combobox(step2b, textvariable=self.unifi_site_var, width=26)
        self.site_combo.grid(row=0, column=3, sticky="ew", padx=4, pady=2)
        self.site_combo.bind("<<ComboboxSelected>>", self._on_site_selected)

        ttk.Label(step2b, text="Wi-Fi Doel (Nieuw / Bestaand):", style="Card.TLabel").grid(
            row=1, column=0, sticky="w", padx=4, pady=2
        )
        wifi_pick_frame = ttk.Frame(step2b, style="Card.TFrame")
        wifi_pick_frame.grid(row=1, column=1, columnspan=3, sticky="ew", padx=4, pady=2)
        self.existing_wifi_combo = ttk.Combobox(
            wifi_pick_frame,
            textvariable=self.existing_wifi_var,
            values=["[Nieuwe test-Wi-Fi aanmaken]"],
            state="readonly",
            width=46,
        )
        self.existing_wifi_combo.pack(side="left", fill="x", expand=True)
        self.existing_wifi_combo.bind("<<ComboboxSelected>>", self._on_existing_wifi_selected)
        self.btn_refresh_wifis = ttk.Button(
            wifi_pick_frame, text="Ververs Wi-Fi's", command=self._refresh_existing_wifis
        )
        self.btn_refresh_wifis.pack(side="left", padx=(6, 0))

        ttk.Label(step2b, text="VLAN ID (1-4094):", style="Card.TLabel").grid(
            row=2, column=0, sticky="w", padx=4, pady=2
        )
        ent_vlan = ttk.Entry(step2b, textvariable=self.vlan_id_var, width=26)
        ent_vlan.grid(row=2, column=1, sticky="ew", padx=4, pady=2)

        ttk.Label(step2b, text="Tijdelijke VLAN-naam:", style="Card.TLabel").grid(
            row=2, column=2, sticky="w", padx=(12, 4), pady=2
        )
        ent_net = ttk.Entry(step2b, textvariable=self.vlan_name_var, width=26)
        ent_net.grid(row=2, column=3, sticky="ew", padx=4, pady=2)

        ttk.Label(step2b, text="Subnet (CIDR):", style="Card.TLabel").grid(
            row=3, column=0, sticky="w", padx=4, pady=2
        )
        ent_sub = ttk.Entry(step2b, textvariable=self.subnet_var, width=26)
        ent_sub.grid(row=3, column=1, sticky="ew", padx=4, pady=2)

        ttk.Label(step2b, text="DNS-adres voor Toon (laptop):", style="Card.TLabel").grid(
            row=3, column=2, sticky="w", padx=(12, 4), pady=2
        )
        dns_frame = ttk.Frame(step2b, style="Card.TFrame")
        dns_frame.grid(row=3, column=3, sticky="ew", padx=4, pady=2)
        ent_dns = ttk.Entry(dns_frame, textvariable=self.vlan_dns_var, width=18)
        ent_dns.pack(side="left", fill="x", expand=True)
        btn_use_ip = ttk.Button(dns_frame, text="Huidig IP", command=self._use_current_ip_for_vlan_dns)
        btn_use_ip.pack(side="left", padx=(4, 0))

        ttk.Label(step2b, text="Wi-Fi SSID:", style="Card.TLabel").grid(
            row=4, column=0, sticky="w", padx=4, pady=2
        )
        self.ssid_entry = ttk.Entry(step2b, textvariable=self.ssid_var, width=26)
        self.ssid_entry.grid(row=4, column=1, sticky="ew", padx=4, pady=2)

        ttk.Label(step2b, text="Wi-Fi Frequentie:", style="Card.TLabel").grid(
            row=4, column=2, sticky="w", padx=(12, 4), pady=2
        )
        self.band_combo = ttk.Combobox(
            step2b,
            textvariable=self.wifi_band_var,
            values=["2.4", "2.4+5"],
            state="readonly",
            width=24,
        )
        self.band_combo.grid(row=4, column=3, sticky="ew", padx=4, pady=2)

        ttk.Label(step2b, textvariable=self.psk_label_var, style="Card.TLabel").grid(
            row=5, column=0, sticky="w", padx=4, pady=2
        )
        self.psk_entry = ttk.Entry(step2b, textvariable=self.psk_var, width=26)
        self.psk_entry.grid(row=5, column=1, sticky="ew", padx=4, pady=2)
        ttk.Label(
            step2b,
            text="Tip: '2.4' voor Toon 1 & 2; '2.4+5' alleen voor Toon 2.",
            style="Hint.TLabel",
        ).grid(row=5, column=2, columnspan=2, sticky="w", padx=(12, 4), pady=2)

        step2b.columnconfigure(1, weight=1)
        step2b.columnconfigure(3, weight=1)

        u_btns = ttk.Frame(step2b, style="Card.TFrame")
        u_btns.grid(row=6, column=0, columnspan=4, sticky="ew", pady=(6, 2))

        self.btn_unifi_provision = ttk.Button(
            u_btns,
            text="2. Maak Test-VLAN + Nieuwe Wi-Fi Aan",
            command=self._unifi_provision,
            style="Primary.TButton",
        )
        self.btn_unifi_provision.pack(side="left")

        self.btn_unifi_cleanup = ttk.Button(
            u_btns,
            text="Opruimen: Verwijder Test VLAN/Wi-Fi",
            command=self._unifi_cleanup,
            style="Danger.TButton",
        )
        self.btn_unifi_cleanup.pack(side="right")

        self._step2b_widgets = [
            (self.console_combo, "readonly"),
            (self.site_combo, "normal"),
            (self.existing_wifi_combo, "readonly"),
            (self.btn_refresh_wifis, "normal"),
            (ent_vlan, "normal"),
            (ent_net, "normal"),
            (ent_sub, "normal"),
            (ent_dns, "normal"),
            (btn_use_ip, "normal"),
            (self.ssid_entry, "normal"),
            (self.band_combo, "readonly"),
            (self.psk_entry, "normal"),
            (self.btn_unifi_provision, "normal"),
            (self.btn_unifi_cleanup, "normal"),
        ]

        # Alternatieve pagina voor routers zonder UniFi API (handmatige instructies)
        self.manual_router_container = ttk.Frame(tab)
        manual_box = ttk.LabelFrame(
            self.manual_router_container,
            text="Handmatige Router-instructies (Ziggo, KPN, Fritz!Box, TP-Link, enz.)",
            padding=10,
        )
        manual_box.pack(fill="both", expand=True)

        m_btns = ttk.Frame(manual_box, style="Card.TFrame")
        m_btns.pack(fill="x", pady=(0, 8))
        ttk.Button(
            m_btns,
            text="Ververs IP uit Stap 1",
            command=self._refresh_manual_router_instructions,
        ).pack(side="left")
        ttk.Button(
            m_btns,
            text="Kopieer Instructies",
            command=self._copy_manual_instructions,
        ).pack(side="left", padx=6)
        self.btn_open_router = ttk.Button(
            m_btns,
            text="Open Router in Browser",
            command=self._open_gateway_in_browser,
        )
        self.btn_open_router.pack(side="left")

        self.manual_instructions_text = scrolledtext.ScrolledText(
            manual_box,
            height=18,
            bg="#f8fafc",
            fg="#0f172a",
            font=("Segoe UI", 10),
            wrap="word",
            padx=10,
            pady=8,
            highlightthickness=1,
            highlightbackground="#94a3b8",
            highlightcolor="#2563eb",
        )
        self.manual_instructions_text.tag_configure("heading", font=("Segoe UI", 10, "bold"), foreground="#1d4ed8")
        self.manual_instructions_text.tag_configure("warn", font=("Segoe UI", 10, "bold"), foreground="#92400e")
        self.manual_instructions_text.tag_configure("code", font=("Consolas", 10, "bold"), foreground="#0f172a")
        self._make_text_readonly_copyable(self.manual_instructions_text)
        self.manual_instructions_text.pack(fill="both", expand=True)

        # Re-lock Stap 2B als URL of API-key wordt aangepast na verificatie
        self.unifi_url_var.trace_add("write", self._on_unifi_credentials_changed)
        self.unifi_key_var.trace_add("write", self._on_unifi_credentials_changed)
        self.subnet_var.trace_add("write", lambda *_: self._sync_vlan_dns_suggestion(force=False))
        self.profile_var.trace_add("write", lambda *_: self._update_profile_key_status())

    def _build_tab_execution(self) -> None:
        tab = ttk.Frame(self.notebook, padding=(10, 8))
        self.notebook.add(tab, text="3. Payload & Uitvoering")

        ctrl_box = ttk.LabelFrame(
            tab,
            text="Stap 3A: Lokale Servers Starten & Controleren (DNS :53, Service Center :31080, Payload)",
            padding=(8, 6),
        )
        ctrl_box.pack(fill="x", pady=(0, 5))

        ctrl_top = ttk.Frame(ctrl_box, style="Card.TFrame")
        ctrl_top.pack(fill="x")

        self.btn_start = ttk.Button(
            ctrl_top,
            text="Start DNS + 31080/Payload",
            command=self.start_services,
            style="Primary.TButton",
        )
        self.btn_start.pack(side="left")

        self.btn_selftest = ttk.Button(
            ctrl_top,
            text="Zelftest Servers",
            command=self._run_selftest,
            state="disabled",
        )
        self.btn_selftest.pack(side="left", padx=(8, 0))

        self.btn_stop = ttk.Button(
            ctrl_top,
            text="Stop Alles",
            command=self.stop_services,
            state="disabled",
            style="Danger.TButton",
        )
        self.btn_stop.pack(side="right")

        self.start_order_hint = tk.Label(
            ctrl_box,
            text=(
                "Volgorde: 1) Klik eerst op 'Start DNS + 31080/Payload' -> 2) Verbind NU pas Toon met het test-Wi-Fi "
                "(zat Toon er al op? Laat deze app AAN staan en haal Toon 10s van de stroom)."
            ),
            anchor="w",
            justify="left",
            wraplength=900,
            bg="#eff6ff",
            fg="#1e3a8a",
            font=("Segoe UI", 8),
            padx=6,
            pady=3,
        )
        self.start_order_hint.pack(fill="x", pady=(4, 0))

        self.exec_summary_var = tk.StringVar(value="")
        self.exec_summary_label = tk.Label(
            ctrl_box,
            textvariable=self.exec_summary_var,
            anchor="w",
            bg="#f0fdf4",
            fg="#166534",
            font=("Segoe UI", 8, "bold"),
            padx=6,
            pady=3,
        )
        self.exec_summary_label.pack(fill="x", pady=(4, 0))

        live_box = ttk.LabelFrame(tab, text="Stap 3B: Live Toon Voortgang (automatisch bijgewerkt)", padding=(8, 6))
        live_box.pack(fill="x", pady=(0, 5))

        live_items = [
            ("dns", "[ ] 1. DNS-verzoek feed.hae.int ontvangen (wacht op Toon...)"),
            ("service_center", "[ ] 2. Service Center contact (:31080 token / Boxtalk)"),
            ("upgrade", "[ ] 3. GetUpgrade injectie verstuurd naar Toon"),
            ("payload", "[ ] 4. Bootstrap-script opgehaald door Toon"),
            ("toon_log", "[ ] 5. Script-uitvoering (/rsrc/log) & live SSH/TSC-bewijs"),
        ]
        for key, text in live_items:
            lbl = tk.Label(
                live_box,
                text=text,
                anchor="w",
                bg="#ffffff",
                fg="#334155",
                font=("Segoe UI", 9),
                pady=1,
            )
            lbl.pack(fill="x", pady=0)
            self._live_checks[key] = lbl

        self.live_alert_var = tk.StringVar(value="")
        self.live_alert_frame = tk.Frame(
            live_box,
            bg="#fef3c7",
            padx=8,
            pady=6,
            highlightthickness=1,
            highlightbackground="#f59e0b",
        )
        self.live_alert_label = tk.Label(
            self.live_alert_frame,
            textvariable=self.live_alert_var,
            anchor="w",
            justify="left",
            wraplength=960,
            bg="#fef3c7",
            fg="#92400e",
            font=("Segoe UI", 9, "bold"),
        )
        self.live_alert_label.pack(fill="x")
        self.live_alert_btn_row = tk.Frame(self.live_alert_frame, bg="#fef3c7")
        self.live_alert_btn_row.pack(fill="x", pady=(4, 0))
        self.btn_alert_fw = ttk.Button(
            self.live_alert_btn_row,
            text="Windows Firewall Openzetten",
            command=self._add_firewall_rules,
        )
        self.btn_alert_recovery = ttk.Button(
            self.live_alert_btn_row,
            text="Activatie & Netwerk Hulp",
            command=self._show_activation_recovery_help,
        )
        self.btn_alert_router = ttk.Button(
            self.live_alert_btn_row,
            text="Controleer Router / DNS",
            command=lambda: self.notebook.select(1),
        )
        self.btn_alert_selftest = ttk.Button(
            self.live_alert_btn_row,
            text="Test Lokale Servers",
            command=self._run_selftest,
        )
        self.btn_alert_hide = ttk.Button(
            self.live_alert_btn_row,
            text="Sluiten",
            command=self._clear_live_alert,
        )
        self._alert_action_buttons = {
            "fw": self.btn_alert_fw,
            "recovery": self.btn_alert_recovery,
            "router": self.btn_alert_router,
            "selftest": self.btn_alert_selftest,
        }

        self.ssh_row = ttk.Frame(live_box, style="Card.TFrame")
        self.ssh_row.pack(fill="x", pady=(4, 0))
        self.toon_ssh_var = tk.StringVar(value="Toon IP / SSH: wacht op Toon-contact...")
        ttk.Label(self.ssh_row, textvariable=self.toon_ssh_var, style="Card.TLabel", font=("Segoe UI", 9, "bold")).pack(
            side="left", fill="x", expand=True
        )
        self.btn_copy_ssh = ttk.Button(
            self.ssh_row,
            text="Kopieer SSH",
            command=self._copy_ssh_command,
            state="disabled",
        )
        self.btn_copy_ssh.pack(side="right", padx=(6, 0))
        self.btn_open_ssh = ttk.Button(
            self.ssh_row,
            text="Open SSH",
            command=self._open_ssh_terminal,
            state="disabled",
        )
        self.btn_open_ssh.pack(side="right", padx=(6, 0))

        self.tools_row = ttk.Frame(live_box, style="Card.TFrame")
        self.tools_row.pack(fill="x", pady=(4, 0))
        ttk.Label(self.tools_row, text="Na rooten & hulp:", style="Card.TLabel").pack(side="left")
        self.btn_test_root = ttk.Button(
            self.tools_row,
            text="Test Root (Bewijs)",
            command=self._show_test_root_dialog,
        )
        self.btn_test_root.pack(side="right", padx=(6, 0))
        self.btn_fw_update = ttk.Button(
            self.tools_row,
            text="Update Toon Firmware (SSH)",
            command=self._show_firmware_update_dialog,
        )
        self.btn_fw_update.pack(side="right", padx=(6, 0))
        ttk.Button(
            self.tools_row,
            text="Activatie & Recovery Hulp",
            command=self._show_activation_recovery_help,
        ).pack(side="right")

        footer = ttk.Frame(tab)
        footer.pack(fill="x", side="bottom", pady=(4, 0))
        ttk.Label(
            footer,
            text="Tip: Klik na 'Start DNS + 31080/Payload' op 'Zelftest Servers' om te verifiëren dat alles lokaal reageert.",
            foreground="#334155",
        ).pack(side="left", fill="x", expand=True)
        ttk.Button(footer, text="Bekijk Live Logs ->", command=lambda: self.notebook.select(3)).pack(
            side="right"
        )

        # Stap 5/6: Afronden & Opruimen (altijd zichtbaar onderaan)
        cleanup_box = ttk.LabelFrame(tab, text="Afronden & Opruimen (laatste stap na rooten)", padding=(8, 5))
        cleanup_box.pack(fill="x", side="bottom", pady=(5, 0))

        self.cleanup_status_var = tk.StringVar(value="Geen actief test-VLAN/Wi-Fi aangemaakt in deze sessie.")
        ttk.Label(cleanup_box, textvariable=self.cleanup_status_var, style="Card.TLabel").pack(
            side="left", fill="x", expand=True
        )
        self.btn_finish_cleanup = ttk.Button(
            cleanup_box,
            text="Stop Servers & Ruim Test-VLAN/Wi-Fi Op",
            command=self._finish_and_cleanup,
            style="Danger.TButton",
        )
        self.btn_finish_cleanup.pack(side="right", padx=(8, 0))

        payload_box = ttk.LabelFrame(
            tab,
            text="Root-keuze (wat wordt op Toon 1/2 geïnstalleerd)",
            padding=(8, 6),
        )
        payload_box.pack(fill="both", expand=True)

        p_btns = ttk.Frame(payload_box, style="Card.TFrame")
        p_btns.pack(fill="x", pady=(0, 6))
        self.btn_root_payload = ttk.Button(
            p_btns,
            text="Standaard Root (Toon 1 & 2)",
            command=self._set_root_payload,
            style="Primary.TButton",
        )
        self.btn_root_payload.pack(side="left")
        self.btn_test_payload = ttk.Button(
            p_btns,
            text="Alleen Testen (schermmelding)",
            command=self._set_test_payload,
            style="TButton",
        )
        self.btn_test_payload.pack(side="left", padx=6)

        self._adv_payload_visible = False
        self._btn_adv_payload = ttk.Button(
            p_btns,
            text="Geavanceerd: script / diagnose ▸",
            command=self._toggle_adv_payload_panel,
        )
        self._btn_adv_payload.pack(side="right")

        self.payload_mode_var = tk.StringVar(
            value="Actieve payload: TEST-PAYLOAD (veilig — toont melding + herstart GUI)"
        )
        self.payload_mode_label = tk.Label(
            payload_box,
            textvariable=self.payload_mode_var,
            anchor="w",
            bg="#eff6ff",
            fg="#1e40af",
            font=("Segoe UI", 9, "bold"),
            padx=8,
            pady=4,
            highlightthickness=1,
            highlightbackground="#bfdbfe",
        )
        self.payload_mode_label.pack(fill="x", pady=(0, 4))

        self.extra_ui_var = tk.StringVar(value="none")
        self.prefer_latest_extra_var = tk.BooleanVar(value=True)
        self.extra_ui_auto_switch_var = tk.BooleanVar(value=False)
        self.extra_ui_hint_var = tk.StringVar(value=EXTRA_UI_INFO["none"])
        self.extra_app_versions_var = tk.StringVar(value="")

        extra_box = tk.Frame(
            payload_box,
            bg="#f8fafc",
            padx=8,
            pady=4,
            highlightthickness=1,
            highlightbackground="#cbd5e1",
        )
        extra_box.pack(fill="x", pady=(0, 4))

        extra_row = tk.Frame(extra_box, bg="#f8fafc")
        extra_row.pack(fill="x")
        tk.Label(
            extra_row,
            text="Optioneel extra uiterlijk:",
            bg="#f8fafc",
            fg="#0f172a",
            font=("Segoe UI", 9, "bold"),
        ).pack(side="left", padx=(0, 8))
        for val, lbl in (
            ("none", "Alleen standaard Toon + ToonStore"),
            ("freetoon", "FreeToon app"),
            ("retoon", "ReToon app (Home Assistant)"),
        ):
            tk.Radiobutton(
                extra_row,
                text=lbl,
                value=val,
                variable=self.extra_ui_var,
                command=self._on_extra_ui_user_changed,
                bg="#f8fafc",
                activebackground="#f8fafc",
                fg="#0f172a",
                selectcolor="#ffffff",
                font=("Segoe UI", 9),
            ).pack(side="left", padx=(0, 10))
        self.btn_refresh_extra_apps = ttk.Button(
            extra_row,
            text="Ververs versies",
            command=lambda: self._refresh_extra_app_versions_async(force=True),
            state="disabled",
        )

        self._extra_detail_frame = tk.Frame(extra_box, bg="#f8fafc")
        source_row = tk.Frame(self._extra_detail_frame, bg="#f8fafc")
        source_row.pack(fill="x", pady=(2, 0))
        self.chk_prefer_latest_extra = tk.Checkbutton(
            source_row,
            text="Voor FreeToon/ReToon: eerst nieuwste ophalen van GitHub (offline fallback: gebundeld)",
            variable=self.prefer_latest_extra_var,
            command=self._on_prefer_latest_changed,
            bg="#f8fafc",
            activebackground="#f8fafc",
            fg="#64748b",
            selectcolor="#ffffff",
            font=("Segoe UI", 8, "bold"),
            state="disabled",
        )
        self.chk_prefer_latest_extra.pack(side="left")
        self.extra_app_versions_label = tk.Label(
            source_row,
            textvariable=self.extra_app_versions_var,
            bg="#f8fafc",
            fg="#1e40af",
            font=("Segoe UI", 8),
            anchor="e",
        )
        self.extra_app_versions_label.pack(side="right", fill="x", expand=True)

        self.chk_extra_ui_auto = tk.Checkbutton(
            self._extra_detail_frame,
            text="Direct na rooten ook downloaden & starten op Toon (vereist internet op Wi-Fi; laat uit om alleen de app-tegel klaar te zetten)",
            variable=self.extra_ui_auto_switch_var,
            command=self._on_extra_ui_auto_switch_changed,
            bg="#f8fafc",
            activebackground="#f8fafc",
            fg="#334155",
            selectcolor="#ffffff",
            font=("Segoe UI", 8),
            state="disabled",
        )
        self.chk_extra_ui_auto.pack(anchor="w", pady=(1, 1))

        self.extra_ui_hint_label = tk.Label(
            extra_box,
            textvariable=self.extra_ui_hint_var,
            bg="#f8fafc",
            fg="#334155",
            font=("Segoe UI", 8),
            wraplength=960,
            justify="left",
            anchor="w",
        )
        self.extra_ui_hint_label.pack(fill="x", pady=(2, 0))
        self._update_extra_app_versions_label()

        # Geavanceerd paneel (Diagnose-payload, eigen bestand laden en rauw bash-script) — standaard ingeklapt
        self._adv_payload_frame = ttk.Frame(payload_box, style="Card.TFrame")
        adv_p_bar = ttk.Frame(self._adv_payload_frame, style="Card.TFrame")
        adv_p_bar.pack(fill="x", pady=(0, 4))
        self.btn_diag_payload = ttk.Button(
            adv_p_bar,
            text="Diagnose-payload (ps/id check)",
            command=self._set_diag_payload,
            style="TButton",
        )
        self.btn_diag_payload.pack(side="left")
        self.btn_load_payload = ttk.Button(
            adv_p_bar,
            text="Laad Payload-bestand...",
            command=self._load_payload_file,
            style="TButton",
        )
        self.btn_load_payload.pack(side="left", padx=(6, 0))

        self.payload_editor = scrolledtext.ScrolledText(
            self._adv_payload_frame,
            height=7,
            wrap="word",
            bg="#ffffff",
            fg="#0f172a",
            font=("Consolas", 10),
            highlightthickness=1,
            highlightbackground="#94a3b8",
            highlightcolor="#2563eb",
        )
        self.payload_editor.pack(fill="both", expand=True)
        self.payload_editor.insert("1.0", SELF_CONTAINED_ROOT_PAYLOAD)
        self._sync_runtime_payload_live(announce=False)
        self.payload_editor.bind("<KeyRelease>", lambda _e: self._sync_runtime_payload_live(announce=False))

    def _toggle_adv_payload_panel(self, force_show: bool | None = None) -> None:
        show = (not self._adv_payload_visible) if force_show is None else bool(force_show)
        self._adv_payload_visible = show
        if show:
            self._adv_payload_frame.pack(fill="both", expand=True, pady=(2, 0))
            self._btn_adv_payload.configure(text="Geavanceerd: script / diagnose ▾")
        else:
            self._adv_payload_frame.pack_forget()
            self._btn_adv_payload.configure(text="Geavanceerd: script / diagnose ▸")

    def _build_tab_logs(self) -> None:
        tab = ttk.Frame(self.notebook, padding=10)
        self.notebook.add(tab, text="4. Live Logs")

        ttk.Label(
            tab,
            text="Alleen nodig als iets blijft hangen of als je de technische logregels wilt bewaren/delen.",
            foreground="#334155",
        ).pack(anchor="w", pady=(0, 6))

        toolbar = ttk.Frame(tab)
        toolbar.pack(fill="x", pady=(0, 8))
        ttk.Button(toolbar, text="Kopieer Logs", command=self._copy_logs).pack(side="left")
        ttk.Button(toolbar, text="Sla Logs Op...", command=self._save_logs).pack(side="left", padx=6)
        ttk.Button(toolbar, text="Wis Logs", command=self._clear_logs).pack(side="left")
        ttk.Button(
            toolbar,
            text="<- Terug naar Stap 3",
            command=lambda: self.notebook.select(2),
        ).pack(side="right")

        self.log_box = scrolledtext.ScrolledText(
            tab,
            height=18,
            bg="#0f172a",
            fg="#e2e8f0",
            insertbackground="#ffffff",
            font=("Consolas", 10),
            highlightthickness=1,
            highlightbackground="#334155",
            highlightcolor="#2563eb",
        )
        self._make_text_readonly_copyable(self.log_box)
        self.log_box.pack(fill="both", expand=True)

    def _toggle_profiles_panel(self, force_show: bool | None = None) -> None:
        show = (not self._prof_visible) if force_show is None else bool(force_show)
        self._prof_visible = show
        if show:
            self._prof_body.pack(fill="x", pady=(6, 0))
            self._btn_prof_toggle.configure(text="Profielen & key-opslag verbergen ▾")
        else:
            self._prof_body.pack_forget()
            self._btn_prof_toggle.configure(text="Profielen & key-opslag tonen ▸")

    def _go_to_step3_from_tab2(self) -> None:
        if self.router_mode_var.get() == "manual":
            self._mark_manual_router_ready()
        else:
            self.notebook.select(2)

    def _sync_mode_widgets(self) -> None:
        is_cloud = self.conn_mode_var.get() == "cloud"
        self.url_entry.configure(state="disabled" if is_cloud else "normal")
        self.btn_detect_gw.configure(state="disabled" if is_cloud else "normal")
        self.chk_ignore_ssl.configure(state="disabled" if is_cloud else "normal")

    def _on_conn_mode_changed(self) -> None:
        is_cloud = self.conn_mode_var.get() == "cloud"
        self._loading_settings = True
        try:
            if is_cloud:
                cur = self.unifi_url_var.get().strip()
                if cur and cur != CLOUD_API_BASE_URL:
                    self._last_local_url = cur
                self.unifi_url_var.set(CLOUD_API_BASE_URL)
            else:
                self.unifi_url_var.set(self._last_local_url or "https://192.168.1.1")
                self._console_map = {}
                self.console_combo["values"] = ["[Lokale Console (direct)]"]
                self.unifi_console_var.set("[Lokale Console (direct)]")
        finally:
            self._loading_settings = False
        self._sync_mode_widgets()
        self._on_unifi_credentials_changed()

    def _set_step2b_unlocked(self, unlocked: bool) -> None:
        self._unifi_verified = unlocked
        for widget, active_state in self._step2b_widgets:
            widget.configure(state=active_state if unlocked else "disabled")
        if unlocked:
            is_cloud = self.conn_mode_var.get() == "cloud"
            self.console_combo.configure(state="readonly" if is_cloud else "disabled")
            self._sync_wifi_mode_fields()

    def _sync_wifi_mode_fields(self) -> None:
        if not self._unifi_verified:
            return
        choice = self.existing_wifi_var.get().strip()
        wifi_obj = self._existing_wifi_map.get(choice)
        if wifi_obj is None:
            self.ssid_entry.configure(state="normal")
            self.band_combo.configure(state="readonly")
            self.psk_label_var.set("Wi-Fi Wachtwoord:")
            self.btn_unifi_provision.configure(text="2. Maak Test-VLAN + Nieuwe Wi-Fi Aan")
        else:
            # Bij een bestaand Wi-Fi blijven SSID en frequentie vergrendeld en is het wachtwoord optioneel.
            self.ssid_entry.configure(state="disabled")
            self.band_combo.configure(state="disabled")
            self.psk_label_var.set("Wi-Fi Wachtwoord (optioneel):")
            self.btn_unifi_provision.configure(text="2. Koppel Bestaand Wi-Fi aan Test-VLAN")

    def _on_unifi_credentials_changed(self, *_args: object) -> None:
        if self._loading_settings:
            return
        if self._unifi_verified:
            self._set_step2b_unlocked(False)
            self.unifi_conn_label.configure(
                text="Status: URL of API-key gewijzigd — klik opnieuw op '1. Verbind & Haal Consoles/Sites Op'.",
                fg="#9a6700",
            )
            self._set_step_state("unifi", "pending")

    def _apply_detected_gateway_default(self) -> None:
        if (
            self._detected_gateway
            and not self.profile_store.profiles
            and self.unifi_url_var.get().strip() == "https://192.168.1.1"
        ):
            self._loading_settings = True
            try:
                self.unifi_url_var.set(f"https://{self._detected_gateway}")
            finally:
                self._loading_settings = False

    def _detect_gateway_to_url(self) -> None:
        gw = get_default_gateway_ipv4()
        self._detected_gateway = gw
        if gw:
            self.unifi_url_var.set(f"https://{gw}")
            self._append_log(f"Standaardgateway (router) gedetecteerd: {gw}")
            self.set_status(f"Router-gateway gedetecteerd: https://{gw}")
        else:
            messagebox.showinfo(
                "Gateway niet gedetecteerd",
                "Kon geen standaardgateway detecteren. Vul handmatig het IP van je UniFi-router in (bijv. https://192.168.1.1).",
            )

    def _sync_vlan_dns_suggestion(self, force: bool = False) -> None:
        if self._loading_settings and not force:
            return
        cidr = self.subnet_var.get().strip()
        suggested = suggest_static_ip_in_subnet(cidr, host_offset=10)
        if not suggested:
            return
        current = self.vlan_dns_var.get().strip()
        if force or not current or not is_ip_in_subnet(current, cidr):
            self.vlan_dns_var.set(suggested)

    def _use_current_ip_for_vlan_dns(self) -> None:
        ip = self.ip_var.get().strip()
        if not is_valid_ipv4(ip):
            messagebox.showerror("Geen geldig IP", "Selecteer eerst een geldig Laptop IPv4-adres op Tab 1.")
            return
        self.vlan_dns_var.set(ip)

    def _refresh_cleanup_status(self) -> None:
        servers_running = bool(
            (self.dns_server and self.dns_server.is_running)
            or (self.toon_runtime and self.toon_runtime.is_running)
        )
        has_unifi = bool(self.created_network_id or self.created_wifi_id or self.modified_wifi_snapshot)
        if hasattr(self, "btn_finish_cleanup"):
            self.btn_finish_cleanup.configure(
                state="normal" if (servers_running or has_unifi) else "disabled"
            )
        if self.router_mode_var.get() == "manual" and not has_unifi:
            self.cleanup_status_var.set(
                "Handmatige router-modus: zet na het rooten je tijdelijke Wi-Fi / router-DNS weer terug."
            )
            return
        if self.modified_wifi_snapshot is not None:
            _, snap = self.modified_wifi_snapshot
            orig_name = str(snap.get("name") or self.ssid_var.get().strip())
            self.cleanup_status_var.set(
                f"Actief op UniFi: VLAN '{self.vlan_name_var.get().strip()}' + aangepaste Wi-Fi '{orig_name}' (wordt teruggezet bij opruimen)."
            )
        elif self.created_network_id or self.created_wifi_id:
            self.cleanup_status_var.set(
                f"Actief op UniFi: VLAN '{self.vlan_name_var.get().strip()}' / Wi-Fi '{self.ssid_var.get().strip()}' — ruim op na het rooten."
            )
        else:
            self.cleanup_status_var.set(
                "Servers draaien — klik na het rooten om alles netjes te stoppen."
                if servers_running
                else "Geen actieve servers of test-VLAN/Wi-Fi in deze sessie."
            )

    def _on_router_mode_changed(self) -> None:
        is_manual = self.router_mode_var.get() == "manual"
        if is_manual:
            self.unifi_container.pack_forget()
            self.manual_router_container.pack(fill="both", expand=True)
            self._refresh_manual_router_instructions()
            self._set_step_state("unifi", "active")
            self.set_status("Handmatige router-instructies actief op Stap 2.")
        else:
            self.manual_router_container.pack_forget()
            self.unifi_container.pack(fill="both", expand=True)
            self._set_step_state("unifi", "done" if (self.created_network_id or self.created_wifi_id or self.modified_wifi_snapshot) else "pending")
        self._refresh_cleanup_status()
        self._run_preflight_checks()

    def _make_text_readonly_copyable(self, widget: tk.Text) -> None:
        """Maak een Text-widget alleen-lezen maar volledig selecteer- en kopieerbaar (Ctrl+C / rechtsklik)."""
        allowed_keysyms = {"Left", "Right", "Up", "Down", "Home", "End", "Prior", "Next", "Shift_L", "Shift_R", "Control_L", "Control_R"}

        def _on_key(event: tk.Event) -> str | None:
            ctrl_pressed = bool(event.state & 0x4)
            if ctrl_pressed and event.keysym.lower() in ("c", "a"):
                if event.keysym.lower() == "a":
                    widget.tag_add("sel", "1.0", "end-1c")
                    return "break"
                return None
            if event.keysym in allowed_keysyms:
                return None
            return "break"

        menu = tk.Menu(widget, tearoff=0)
        menu.add_command(label="Kopiëren", command=lambda: widget.event_generate("<<Copy>>"))
        menu.add_command(label="Alles selecteren", command=lambda: widget.tag_add("sel", "1.0", "end-1c"))

        def _show_menu(event: tk.Event) -> None:
            try:
                menu.tk_popup(event.x_root, event.y_root)
            finally:
                menu.grab_release()

        widget.bind("<Key>", _on_key)
        widget.bind("<Button-3>", _show_menu)

    def _copy_checks(self) -> None:
        content = self.checks_text.get("1.0", "end-1c")
        self.root.clipboard_clear()
        self.root.clipboard_append(content)
        self.set_status("Preflight checks gekopieerd naar klembord.")

    def _pick_free_payload_port(self) -> None:
        selected_ip = self.ip_var.get().strip()
        try:
            start_port = parse_payload_port(self.payload_port_var.get())
        except ValueError:
            start_port = 80
        if start_port == 80:
            ok31080, bind31080, _ = resolve_bind_ip(31080, "tcp", selected_ip)
            if ok31080:
                self.payload_port_var.set("31080")
                self.set_status(f"Gedeelde Service Center-poort gekozen als payload-poort: TCP/31080 ({bind31080})")
                self._run_preflight_checks()
                return
            start_port = 8081
        elif start_port == 31080:
            ok80, bind80, _ = resolve_bind_ip(80, "tcp", selected_ip)
            if ok80:
                self.payload_port_var.set("80")
                self.set_status(f"Poort 80 gekozen als payload-poort ({bind80})")
                self._run_preflight_checks()
                return
            start_port = 8081
        found = find_free_port(start_port, "tcp", preferred_ip=selected_ip)
        if found is None:
            messagebox.showerror("Geen vrije poort", "Geen vrije TCP-poort gevonden in het bereik.")
            return
        new_port, bind_ip = found
        self.payload_port_var.set(str(new_port))
        self.set_status(f"Vrije payload-poort gekozen: TCP/{new_port} ({bind_ip})")
        self._run_preflight_checks()

    def _relaunch_as_admin(self) -> None:
        if os.name != "nt":
            messagebox.showinfo("Alleen Windows", "Administrator-herstart is alleen van toepassing op Windows.")
            return
        if is_windows_admin():
            messagebox.showinfo("Al Administrator", "Deze applicatie draait al met Administrator-rechten.")
            return
        script_path = _to_windows_short_path(
            Path(os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "toon_root_windows.py")))
        )
        exe_esc = _to_windows_short_path(Path(sys.executable)).replace("'", "''")
        script_esc = script_path.replace("'", "''")
        ps_cmd = (
            f"Start-Process -FilePath '{exe_esc}' -ArgumentList '-B \"{script_esc}\"' -Verb RunAs -PassThru | Out-Null"
        )
        self.set_status("Bevestig het Administrator-venster (UAC) om verhoogd opnieuw te starten...")

        def _launch() -> None:
            try:
                proc = subprocess.run(
                    [
                        "powershell",
                        "-NoProfile",
                        "-ExecutionPolicy",
                        "Bypass",
                        "-Command",
                        ps_cmd,
                    ],
                    capture_output=True,
                    text=True,
                    timeout=60.0,
                    check=False,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            except OSError as exc:
                self._safe_ui(
                    lambda e=exc: (
                        self.set_status("Administrator-herstart mislukt."),
                        messagebox.showerror("Herstart mislukt", f"Kon niet als Administrator herstarten: {e}"),
                    )
                )
                return

            if proc.returncode == 0:
                self._safe_ui(self._finalize_close)
            else:
                err_txt = (proc.stderr or proc.stdout or "").strip()
                self._safe_ui(
                    lambda: (
                        self._append_log(
                            "Administrator-herstart geannuleerd of geweigerd door gebruiker."
                            + (f" ({err_txt})" if err_txt else "")
                        ),
                        self.set_status("Administrator-herstart geannuleerd — app blijft actief."),
                    )
                )

        threading.Thread(target=_launch, name="RelaunchAdminUAC", daemon=True).start()

    def _diagnose_port_53(self) -> None:
        owners = get_port_owners(53, "udp")
        selected_ip = self.ip_var.get().strip()
        is_admin = is_windows_admin()
        ok53, bind_host, msg53 = resolve_dns_bind_ip(selected_ip)
        ok31080, _, msg31080 = resolve_bind_ip(31080, "tcp", selected_ip)
        try:
            pl_port = parse_payload_port(self.payload_port_var.get())
        except ValueError:
            pl_port = 80
        if pl_port == 31080:
            okpl, msgpl = ok31080, f"gedeeld met Service Center (TCP/31080)"
            pl_owners: list[str] = []
        else:
            okpl, _, msgpl = resolve_bind_ip(pl_port, "tcp", selected_ip)
            pl_owners = [] if okpl else get_port_owners(pl_port, "tcp")

        sc_owners = [] if ok31080 else get_port_owners(31080, "tcp")

        if ok53 and ok31080 and okpl:
            if bind_host == "0.0.0.0":
                verdict = (
                    "ALLES IN ORDE\n"
                    f"• DNS (poort 53), Service Center (31080) en Payload ({pl_port}) zijn vrij en bruikbaar.\n"
                    "• Je hoeft hier niets aan te passen."
                )
            else:
                verdict = (
                    "ALLES IN ORDE (met slimme uitwijkroute)\n"
                    f"• Een andere Windows-dienst gebruikt alle adressen tegelijk (0.0.0.0:53), maar deze app "
                    f"kan poort 53 wél exclusief openen op jouw gekozen Laptop-IP ({bind_host}).\n"
                    f"• Ook poort 31080 en {pl_port} zijn beschikbaar. Je kunt dus gewoon doorgaan!"
                )
        elif not is_admin and not ok53 and "toegang geweigerd" in msg53.lower():
            verdict = (
                "ACTIE NODIG: Beheerdersrechten (Administrator) vereist\n"
                "• Windows staat gewone gebruikersprogramma's niet toe om DNS-poort 53 te gebruiken.\n"
                "• Oplossing: klik hieronder op 'Herstart als Administrator' (of start via start_toon_root.bat)."
            )
        elif ok53 and (not okpl or not ok31080):
            tcp_owners_text = "; ".join(pl_owners or sc_owners)
            blocked_desc = f"Payload-poort TCP/{pl_port}" if not okpl else "Service Center TCP/31080"
            hints = [f"• DNS-poort 53 is vrij, maar {blocked_desc} is al bezet door een ander programma."]
            if tcp_owners_text:
                hints.append(f"• Gevonden proces: {tcp_owners_text}")
            if not okpl and pl_port != 31080 and ok31080:
                hints.append(
                    "• Snelle oplossing: sluit dat programma (bijv. lokale webserver/IIS/Skype) óf klik op Tab 1 bij 'Geavanceerde poort-/DNS-opties' op 'Kies Vrije Poort' (31080)."
                )
            verdict = "PROBLEEM GEVONDEN: TCP-poort al bezet\n" + "\n".join(hints)
        else:
            joined_owners = " ".join(owners).lower()
            hints: list[str] = []
            if "svchost" in joined_owners:
                hints.append("• 'svchost.exe' is meestal Windows 'Internet Connection Sharing (SharedAccess)' of Hyper-V/WSL.")
            if any(k in joined_owners for k in ("wsl", "vmmem", "vmms", "docker")):
                hints.append("• WSL2, Hyper-V of Docker lijkt poort 53 te gebruiken.")
            if any(k in joined_owners for k in ("adguard", "nextdns", "tailscale", "acrylic", "unbound", "dnscrypt")):
                hints.append("• Een lokale VPN of DNS-adblocker houdt poort 53 vast — pauzeer die tijdelijk tijdens het rooten.")
            if not hints:
                hints.append("• Sluit eventuele actieve VPN's, adblockers, lokale DNS-tools of Hyper-V/ICS-hotspots.")
            if not is_admin:
                hints.append("• Tip: start ook als Administrator om precies te zien welk programma de poort vasthoudt.")
            verdict = (
                "PROBLEEM GEVONDEN: Een benodigde poort wordt geblokkeerd\n"
                + "\n".join(hints)
            )

        tech_lines = [
            f"Beheerdersrechten (Admin): {'Ja' if is_admin else 'Nee'}",
            f"Gekozen Laptop-IP: {selected_ip or '(geen)'}",
            f"DNS (UDP 53): {'OK via ' + bind_host if ok53 else 'GEBLOKKEERD'} — {msg53}",
            f"Service Center (TCP 31080): {'OK' if ok31080 else 'GEBLOKKEERD'} — {msg31080}",
            f"Payload (TCP {pl_port}): {'OK' if okpl else 'GEBLOKKEERD'} — {msgpl}",
            "",
            "Processen op UDP/53:" if owners else "Geen proces-eigenaar op UDP/53 gevonden (start als Admin om systeemdiensten te zien).",
        ]
        tech_lines.extend(f"  • {o}" for o in owners)
        if pl_owners:
            tech_lines.append(f"\nProcessen op TCP/{pl_port}:")
            tech_lines.extend(f"  • {o}" for o in pl_owners)
        if sc_owners:
            tech_lines.append("\nProcessen op TCP/31080:")
            tech_lines.extend(f"  • {o}" for o in sc_owners)
        tech_lines.extend(
            [
                "",
                "Eventuele PowerShell-commando's (als Administrator):",
                "  Get-NetUDPEndpoint -LocalPort 53 | Select-Object LocalAddress, OwningProcess",
                f"  Get-NetTCPConnection -LocalPort {pl_port} | Select-Object LocalAddress, OwningProcess",
                "  Stop-Service SharedAccess  # alleen nodig als Windows Internet Connection Sharing blokkeert",
            ]
        )

        full_report = verdict + "\n\n--- Technische details (voor support) ---\n" + "\n".join(tech_lines)
        self._append_log("DNS & Poort Hulp:\n" + full_report)

        dlg = tk.Toplevel(self.root)
        dlg.title("DNS & Poorten Hulp")
        dlg.geometry("720x520")
        dlg.transient(self.root)

        btns = ttk.Frame(dlg, padding=(10, 6, 10, 10))
        btns.pack(fill="x", side="bottom")
        if not is_admin:
            ttk.Button(
                btns,
                text="Herstart als Administrator",
                command=lambda: (dlg.destroy(), self._relaunch_as_admin()),
                style="Primary.TButton",
            ).pack(side="left", padx=(0, 6))
        ttk.Button(
            btns,
            text="Kopieer rapport",
            command=lambda: (
                self.root.clipboard_clear(),
                self.root.clipboard_append(full_report),
                self.set_status("Poort-rapport gekopieerd naar klembord."),
            ),
        ).pack(side="left")
        ttk.Button(btns, text="Sluiten", command=dlg.destroy, style="Primary.TButton").pack(side="right")

        summary_box = scrolledtext.ScrolledText(
            dlg,
            wrap="word",
            height=12,
            bg="#f8fafc",
            fg="#0f172a",
            font=("Segoe UI", 10),
            padx=12,
            pady=10,
            highlightthickness=1,
            highlightbackground="#cbd5e1",
        )
        summary_box.tag_configure("heading", font=("Segoe UI", 11, "bold"), foreground="#0f172a")
        summary_box.tag_configure("tech", font=("Consolas", 9), foreground="#334155")
        summary_box.insert("1.0", verdict + "\n\n", "heading")
        summary_box.insert("end", "Technische details (alleen nodig bij verder uitzoeken):\n", "heading")
        summary_box.insert("end", "\n".join(tech_lines), "tech")
        self._make_text_readonly_copyable(summary_box)
        summary_box.pack(fill="both", expand=True, padx=10, pady=(10, 4))

    def _add_firewall_rules(
        self,
        *,
        ask_confirm: bool = True,
        refresh_after: bool = True,
        on_complete: Callable[[bool], None] | None = None,
    ) -> bool:
        def _finish(ok_val: bool) -> bool:
            if on_complete is not None:
                on_complete(ok_val)
            return ok_val

        if os.name != "nt":
            if ask_confirm:
                messagebox.showinfo("Alleen Windows", "Windows Firewall-regels zijn alleen van toepassing op Windows.")
            return _finish(True)
        try:
            pl_port = parse_payload_port(self.payload_port_var.get())
        except ValueError:
            pl_port = 80

        if ask_confirm and not messagebox.askyesno(
            "Windows Firewall-regels toevoegen",
            f"Inkomende Windows Defender Firewall-regels toevoegen voor:\n"
            f"• ToonRoot-DNS (UDP poort 53)\n"
            f"• ToonRoot-ServiceCenter (TCP poort 31080)\n"
            + (f"• ToonRoot-Payload (TCP poort {pl_port})\n" if pl_port != 31080 else "")
            + "\nDoorgaan?",
        ):
            return _finish(False)

        netsh_cmds = (
            "netsh advfirewall firewall delete rule name=\"ToonRoot-DNS\" > $null 2>&1; "
            "netsh advfirewall firewall add rule name=\"ToonRoot-DNS\" dir=in action=allow protocol=UDP localport=53; "
            "netsh advfirewall firewall delete rule name=\"ToonRoot-ServiceCenter\" > $null 2>&1; "
            "netsh advfirewall firewall add rule name=\"ToonRoot-ServiceCenter\" dir=in action=allow protocol=TCP localport=31080; "
            "netsh advfirewall firewall delete rule name=\"ToonRoot-Payload\" > $null 2>&1"
            + (
                f"; netsh advfirewall firewall add rule name=\"ToonRoot-Payload\" dir=in action=allow protocol=TCP localport={pl_port}"
                if pl_port != 31080
                else ""
            )
        )
        try:
            if is_windows_admin():
                proc = subprocess.run(
                    ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", netsh_cmds],
                    capture_output=True,
                    text=True,
                    timeout=10.0,
                    check=False,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                fw_ok_now, fw_issues_now = check_windows_firewall_rules(pl_port)
                if proc.returncode == 0 and fw_ok_now:
                    ports_desc = "UDP/53, TCP/31080" if pl_port == 31080 else f"UDP/53, TCP/31080, TCP/{pl_port}"
                    self._append_log(f"Windows Firewall-regels toegevoegd ({ports_desc}).")
                    self.set_status("Windows Firewall-regels toegevoegd.")
                    if refresh_after:
                        self._run_preflight_checks()
                    if ask_confirm:
                        messagebox.showinfo("Firewall OK", f"Inkomende Windows Firewall-regels toegevoegd ({ports_desc}).")
                    return _finish(True)
                err_detail = proc.stderr or proc.stdout or "; ".join(fw_issues_now) or "Onbekende fout"
                messagebox.showerror("Firewall-fout", err_detail)
                return _finish(False)

            def _run_uac_wait() -> None:
                try:
                    proc_uac = subprocess.run(
                        [
                            "powershell",
                            "-NoProfile",
                            "-ExecutionPolicy",
                            "Bypass",
                            "-Command",
                            f"Start-Process powershell -Verb RunAs -Wait -ArgumentList '-NoProfile','-ExecutionPolicy','Bypass','-Command','{netsh_cmds.replace(chr(39), chr(39)*2)}'",
                        ],
                        capture_output=True,
                        text=True,
                        timeout=60.0,
                        check=False,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                except (OSError, subprocess.SubprocessError) as exc:
                    def _on_uac_err(err: Exception = exc) -> None:
                        self._append_log(f"Administrator-UAC voor firewall mislukt of verlopen: {err}")
                        self.set_status("Firewall-regels niet gewijzigd (UAC-fout).")
                        if on_complete is not None:
                            on_complete(False)

                    self._safe_ui(_on_uac_err)
                    return

                fw_ok_after, fw_issues_after = check_windows_firewall_rules(pl_port)

                def _after_uac() -> None:
                    succeeded = proc_uac.returncode == 0 and fw_ok_after
                    if succeeded:
                        self._append_log("Firewall-regels toegepast via Administrator-UAC.")
                        self.set_status("Firewall-regels toegevoegd via Administrator-prompt.")
                    elif proc_uac.returncode == 0 and not fw_ok_after:
                        self._append_log(
                            "UAC bevestigd, maar netsh firewall-regels konden niet worden geverifieerd: "
                            + ", ".join(fw_issues_after)
                        )
                        self.set_status("Firewall-regels onvolledig ondanks UAC — controleer logboek.")
                    else:
                        self._append_log("Administrator-UAC voor firewall geannuleerd of mislukt.")
                        self.set_status("Firewall-regels niet gewijzigd (UAC geannuleerd).")
                    if refresh_after:
                        self._run_preflight_checks(user_initiated=True)
                    if on_complete is not None:
                        on_complete(succeeded)

                self._safe_ui(_after_uac)

            self.set_status("Bevestig het Administrator-venster (UAC) om firewallregels toe te voegen...")
            threading.Thread(target=_run_uac_wait, name="FirewallUACWait", daemon=True).start()
            return True
        except (OSError, subprocess.SubprocessError) as exc:
            messagebox.showerror("Firewall-fout", f"Kon firewall-regels niet instellen: {exc}")
            return _finish(False)

    def _sync_unifi_dns_to_laptop_ip(self, on_complete: Callable[[bool], None] | None = None) -> None:
        selected_ip = self.ip_var.get().strip()
        if not self.created_network_id:
            messagebox.showinfo("Geen actief VLAN", "Er is in deze sessie geen UniFi test-VLAN aangemaakt.")
            if on_complete:
                on_complete(False)
            return
        if not is_valid_ipv4(selected_ip):
            messagebox.showerror("Ongeldig IP", "Selecteer eerst een geldig Laptop IPv4-adres op Tab 1.")
            if on_complete:
                on_complete(False)
            return
        try:
            client = self._get_unifi_client()
            site_id = self.unifi_site_var.get().strip()
            if not site_id:
                raise ValueError("Geen actieve Site ID geselecteerd op Stap 2.")
        except ValueError as exc:
            messagebox.showerror("UniFi gegevens nodig", str(exc))
            if on_complete:
                on_complete(False)
            return

        net_id = self.created_network_id

        def _work() -> None:
            try:
                client.update_vlan_dhcp_dns(site_id, net_id, selected_ip)
            finally:
                client.close()

        def _done(_res: object) -> None:
            self.vlan_dns_var.set(selected_ip)
            self._append_log(f"UniFi VLAN {net_id} DHCP DNS bijgewerkt naar {selected_ip}.")
            self.set_status(f"UniFi test-VLAN DHCP DNS bijgewerkt naar {selected_ip}.")
            self._run_preflight_checks()
            if on_complete is not None:
                on_complete(True)
            else:
                messagebox.showinfo(
                    "UniFi DNS bijgewerkt",
                    f"De DHCP DNS-server van het test-VLAN wijst nu naar {selected_ip}.\n\n"
                    "Zorg dat de Toon (eventueel via opnieuw Wi-Fi verbinden / herstart) het nieuwe DNS-adres krijgt.",
                )

        def _err(_exc: Exception) -> None:
            if on_complete is not None:
                on_complete(False)

        self._run_unifi_bg("UniFi VLAN DHCP DNS bijwerken...", _work, _done, on_error=_err)

    def _refresh_manual_router_instructions(self) -> None:
        laptop_ip = self.ip_var.get().strip() or "<LAPTOP_IP_UIT_STAP_1>"
        gw_ip = self._detected_gateway or "192.168.1.1"
        try:
            pl_port = parse_payload_port(self.payload_port_var.get())
        except ValueError:
            pl_port = 80

        self.btn_open_router.configure(state="normal" if self._detected_gateway else "disabled")

        sections: list[tuple[str, str]] = [
            ("heading", "Kort 3-stappenplan voor je eigen router\n"),
            (
                "normal",
                "1) Maak op je router bij voorkeur een tijdelijk 2.4 GHz Wi-Fi (bijv. Toon-Root-Lab, WPA2, géén gastnetwerk).\n"
                f"2) Zet bij DHCP op dat netwerk de DNS-server op jouw laptop-IP ({laptop_ip}) en laat secundaire DNS leeg.\n"
                "3) Klik rechtsonder op 'Volgende: Stap 3' — hieronder staan de exacte aandachtspunten per stap.\n\n",
            ),
            (
                "heading",
                "Advies: maak bij voorkeur een TIJDELIJK nieuw Wi-Fi-netwerk aan op je router\n",
            ),
            (
                "normal",
                "Zo voorkom je dat andere apparaten in huis last hebben van de aangepaste DNS-instelling, "
                "en kun je dat test-Wi-Fi na het rooten in één keer weer verwijderen.\n\n",
            ),
            ("heading", "1. Wi-Fi vereisten voor Toon 1 & Toon 2\n"),
            (
                "normal",
                "• Frequentie: kies bij voorkeur 2.4 GHz (verplicht voor Toon 1; Toon 2 werkt op 2.4 GHz en 5 GHz). Zet eventuele 'Band Steering' op deze SSID uit.\n"
                "• Beveiliging: WPA2-Personal (PSK / AES). Gebruik geen WPA3-only.\n"
                "• Voorbeeldnaam: ",
            ),
            ("code", "Toon-Root-Lab"),
            ("normal", " (met tijdelijk wachtwoord van min. 8 tekens).\n\n"),
            ("heading", "2. DHCP DNS-server naar deze laptop laten wijzen (cruciaal)\n"),
            ("normal", "• Stel in je router bij DHCP-instellingen de Primaire DNS-server in op het IP van deze laptop:\n  "),
            ("code", f"Primaire DNS: {laptop_ip}\n"),
            (
                "warn",
                "• Belangrijk: laat een eventuele Secundaire DNS-server LEEG (of zet daar ook "
                f"{laptop_ip} neer), anders valt Toon terug op de router/internet-DNS en werkt de root niet!\n"
                "• Gebruik voor de Toon géén eigen Pi-hole, AdGuard Home of andere losse DNS-server: de ingebouwde DNS "
                "van deze app is essentieel (hij regelt naast feed.hae.int ook het korte r.t-adres, blokkeert Eneco-VPN/AWS IoT "
                "en herkent live het IP en de firmwarestatus van je Toon).\n\n",
            ),
            ("normal", "• Kan jouw router geen aparte DNS per gast-Wi-Fi instellen? Pas dan tijdelijk de DHCP DNS op je hoofd-LAN aan naar "),
            ("code", f"{laptop_ip}"),
            ("normal", " (en zet die na afloop weer terug).\n\n"),
            ("heading", "3. Client-isolatie & bereikbaarheid (Firewall / Gastnetwerk)\n"),
            (
                "warn",
                "• Let op bij 'Gastnetwerk': veel routers schakelen op een gastnetwerk 'Client/AP-isolatie' in "
                "waardoor apparaten elkaar niet mogen zien. Schakel client-isolatie UIT (of gebruik een normaal/apart Wi-Fi-profiel zonder isolatie).\n",
            ),
            ("normal", "• Zorg dat zowel deze laptop als de Toon met hetzelfde Wi-Fi / subnet verbonden zijn en de Toon deze poorten op "),
            ("code", f"{laptop_ip}"),
            ("normal", " mag bereiken:\n  "),
            (
                "code",
                "UDP/53 (DNS)  |  TCP/31080 (Service Center + Payload)\n\n"
                if pl_port == 31080
                else f"UDP/53 (DNS)  |  TCP/31080 (Service Center)  |  TCP/{pl_port} (Payload)\n\n",
            ),
            ("heading", "4. Activatie, Toon 2 Recovery & al-geactiveerde Toons\n"),
            (
                "normal",
                "• Niet-geactiveerde Toon (activatiewizard / na recovery): vul een willekeurige 10-teken code in -> accepteer lege instellingen -> "
                "wacht 10 sec en haal de stroom eraf (herstart) -> klik daarna op Klaar/Finish -> ga naar Instellingen -> Software.\n"
                "• Toon 2 op firmware 5.xx.100 zonder reactie: voer factory recovery terug naar 4.9.x uit (houd resetknop onderaan scherm ingedrukt tijdens opstarten, tik op scherm en blijf resetknop vasthouden tot herstart).\n"
                "• Travelrouter (bijv. GL.iNet Opal) / internet op router:\n"
                "  1) Zet 'DNS Rebinding Protection' UIT (bij GL.iNet onder Network -> DNS), anders blokkeert de router feed.hae.int -> lokaal laptop-IP.\n"
                "  2) Zet 'AP / Client Isolation' UIT en gebruik het normale 2.4 GHz Wi-Fi (geen Guest Wi-Fi).\n"
                "  3) Haal tijdelijk het internet (WAN) van de router af óf blokkeer TCP/443 & 8883 voor de Toon op je router totdat de payload is binnengehaald.\n"
                "• Maakt de Toon na meerdere pogingen helemaal geen contact meer? Haal de Toon 10 sec van de stroom, controleer of je Laptop-IP op Tab 1 nog klopt in de router-DNS, "
                "test desnoods http://"
                + (f"{laptop_ip}/payload.sh" if pl_port == 80 else f"{laptop_ip}:{pl_port}/payload.sh")
                + " vanaf je telefoon op hetzelfde Wi-Fi en ga op Toon opnieuw naar Instellingen -> Software.\n\n",
            ),
            ("heading", "5. Afronden & Opruimen na het rooten\n"),
            (
                "normal",
                "• Verwijder het tijdelijke test-Wi-Fi weer (of zet je gewone DHCP DNS-server weer terug op automatisch / "
                f"{gw_ip}).\n",
            ),
        ]

        self.manual_instructions_text.delete("1.0", "end")
        for tag, txt in sections:
            if tag == "normal":
                self.manual_instructions_text.insert("end", txt)
            else:
                self.manual_instructions_text.insert("end", txt, tag)

    def _copy_manual_instructions(self) -> None:
        txt = self.manual_instructions_text.get("1.0", "end-1c")
        self.root.clipboard_clear()
        self.root.clipboard_append(txt)
        self.set_status("Router-instructies gekopieerd naar klembord.")

    def _open_gateway_in_browser(self) -> None:
        if self._detected_gateway:
            webbrowser.open(f"http://{self._detected_gateway}")

    def _mark_manual_router_ready(self) -> None:
        self._set_step_state("unifi", "done")
        self.set_status("Router gemarkeerd als ingesteld — ga verder op Stap 3.")
        self.notebook.select(2)

    def _on_existing_wifi_selected(self, _event: object = None) -> None:
        choice = self.existing_wifi_var.get().strip()
        wifi_obj = self._existing_wifi_map.get(choice)
        if wifi_obj is None:
            existing_names = {
                str(w.get("name") or w.get("ssid") or "").strip()
                for w in self._existing_wifi_map.values()
            }
            if self.ssid_var.get().strip() in existing_names:
                self.ssid_var.set("Toon-Root-Lab")
            if not self.psk_var.get().strip():
                self.psk_var.set(self._saved_new_psk or "ToonRoot2026!")
            self._sync_wifi_mode_fields()
            self.unifi_feedback_var.set(
                "Modus: nieuwe test-Wi-Fi aanmaken op het tijdelijke test-VLAN."
            )
            return

        cur_psk = self.psk_var.get().strip()
        if cur_psk:
            self._saved_new_psk = cur_psk
        # Maak wachtwoord standaard leeg bij een bestaand Wi-Fi zodat het niet onbedoeld wordt overschreven.
        self.psk_var.set("")

        name = str(wifi_obj.get("name") or wifi_obj.get("ssid") or "").strip()
        if name:
            self.ssid_var.set(name)
        freqs = wifi_obj.get("broadcastingFrequenciesGHz") or []
        if isinstance(freqs, list):
            has_24 = any(float(f) == 2.4 for f in freqs)
            has_5 = any(float(f) == 5.0 for f in freqs)
            if has_24 and has_5:
                self.wifi_band_var.set("2.4+5")
            else:
                self.wifi_band_var.set("2.4")
        self._sync_wifi_mode_fields()
        self.unifi_feedback_var.set(
            f"Bestaande Wi-Fi '{name}' gekozen: SSID & frequentie zijn vergrendeld en wachtwoord is optioneel. "
            "Alleen het tijdelijke test-VLAN wordt aangemaakt en dit Wi-Fi wordt daaraan gekoppeld (en bij Opruimen hersteld)."
        )

    def _set_step_state(self, key: str, state: str) -> None:
        styles = {
            "pending": ("#e2e8f0", "#334155", "#cbd5e1"),
            "active": ("#fef3c7", "#92400e", "#d97706"),
            "done": ("#dcfce7", "#14532d", "#16a34a"),
            "error": ("#fee2e2", "#7f1d1d", "#dc2626"),
        }
        bg, fg, border = styles.get(state, styles["pending"])
        lbl = self._step_badges.get(key)
        if lbl is not None:
            lbl.configure(bg=bg, fg=fg, highlightbackground=border)

    def _set_live_check(
        self,
        key: str,
        done: bool,
        text: str,
        *,
        prefix: str | None = None,
        fg: str | None = None,
    ) -> None:
        lbl = self._live_checks.get(key)
        if lbl is None:
            return
        badge = prefix if prefix is not None else ("[OK]" if done else "[ ]")
        color = fg if fg is not None else ("#15803d" if done else "#334155")
        font = ("Segoe UI", 10, "bold") if (done or fg is not None) else ("Segoe UI", 10)
        lbl.configure(text=f"{badge} {text}", fg=color, font=font)

    def _cancel_payload_watchdog(self) -> None:
        if self._payload_watchdog_id is not None:
            try:
                self.root.after_cancel(self._payload_watchdog_id)
            except tk.TclError:
                pass
            self._payload_watchdog_id = None

    def _show_live_alert(
        self,
        message: str,
        *,
        level: str = "warn",
        actions: tuple[str, ...] = ("hide",),
    ) -> None:
        themes = {
            "err": ("#fee2e2", "#991b1b", "#dc2626"),
            "warn": ("#fef3c7", "#92400e", "#f59e0b"),
            "info": ("#eff6ff", "#1e3a8a", "#3b82f6"),
        }
        bg, fg, border = themes.get(level, themes["warn"])
        self.live_alert_frame.configure(bg=bg, highlightbackground=border)
        self.live_alert_label.configure(bg=bg, fg=fg)
        self.live_alert_btn_row.configure(bg=bg)
        self.live_alert_var.set(message)

        for btn in (*self._alert_action_buttons.values(), self.btn_alert_hide):
            btn.pack_forget()
        for key in actions:
            btn = self._alert_action_buttons.get(key)
            if btn is not None:
                btn.pack(side="left", padx=(0, 6))
        self.btn_alert_hide.pack(side="right")

        if not self.live_alert_frame.winfo_manager():
            self.live_alert_frame.pack(fill="x", pady=(4, 2), before=self.ssh_row)

    def _clear_live_alert(self) -> None:
        self.live_alert_var.set("")
        if self.live_alert_frame.winfo_manager():
            self.live_alert_frame.pack_forget()

    def _schedule_stage_watchdog(self, stage: str, delay_ms: int = 15000) -> None:
        self._cancel_payload_watchdog()
        if self._is_closing:
            return

        def _on_timeout() -> None:
            self._payload_watchdog_id = None
            rt = self.toon_runtime
            if self._is_closing or rt is None or not rt.is_running:
                return

            laptop_ip = rt.laptop_ip
            pl_port = rt.bound_payload_port or rt.payload_port
            payload_url = f"http://{laptop_ip}/payload.sh" if int(pl_port) == 80 else f"http://{laptop_ip}:{pl_port}/payload.sh"

            if stage == "dns" and not self._stage_state["dns"]:
                if self._toon_other_dns_hit is not None:
                    seen_ip, seen_dom = self._toon_other_dns_hit
                    self._show_live_alert(
                        f"Toon ({seen_ip}) gebruikt jouw DNS wél (o.a. {seen_dom}), maar vroeg het Service Center (feed.hae.int) nog niet op — "
                        "daarom meldt Toon 'Service Center niet bereikbaar'.\n"
                        "1) Toon zat al op test-Wi-Fi vóór Starten (meest voorkomend): je testrouter of Toon heeft onthouden dat de Eneco-server niet bestaat. "
                        "Laat deze app AAN staan, herstart zonodig even je testrouter en haal daarna de Toon 10 seconden van de stroom.\n"
                        "2) Begonnen met factory/recovery reset? Rond eerst Activeren op Toon af (10 willekeurige cijfers → lege instellingen accepteren → 10s stroom eraf → 'Klaar') voordat je naar Instellingen → Software gaat.\n"
                        "3) Travelrouter (GL.iNet e.d.): trek tijdelijk de internet-/WAN-kabel uit de travelrouter en zet DNS Rebinding Protection UIT.",
                        level="warn",
                        actions=("recovery", "router"),
                    )
                    self.set_status(
                        f"Toon ({seen_ip}) gebruikt DNS wel, maar mist feed.hae.int — laat app aan en herstart Toon."
                    )
                    return
                self._show_live_alert(
                    f"Nog geen DNS-verzoek van de Toon ontvangen (na 35s).\n"
                    f"1) Verbind de Toon met het test-Wi-Fi (2.4 GHz voor Toon 1; na herstart kan verbinden 30-60s duren).\n"
                    f"2) Controleer in je router-instellingen of DHCP DNS staat ingesteld op {laptop_ip} (zonder secundaire DNS) en op travelrouters DNS Rebinding Protection uitstaat.",
                    level="warn",
                    actions=("router", "selftest"),
                )
                self.set_status("Wacht op Toon DNS-verzoek — controleer Wi-Fi en router-DNS.")
                return

            if stage == "sc" and not self._stage_state["sc"]:
                self._show_live_alert(
                    "Toon gebruikt nu jouw DNS, maar bereikt poort 31080 (Service Center) nog niet.\n"
                    "1) Klik hieronder op 'Windows Firewall Openzetten' (nieuw Wi-Fi staat vaak op Openbaar netwerk).\n"
                    "2) Controleer of Client/AP Isolation op het aparte Wi-Fi uitstaat.\n"
                    "3) Heeft je router internet? Haal tijdelijk de WAN-kabel los of blokkeer TCP/443 & 8883, en herstart de Toon.",
                    level="warn",
                    actions=("fw", "router", "recovery"),
                )
                self.set_status("DNS ontvangen, wacht op poort 31080 — controleer firewall of TCP/443.")
                return

            if stage == "upgrade" and not self._stage_state["upgrade"]:
                if self._stage_state["activation"]:
                    msg = (
                        "Activatie-stap is verwerkt! Rond nu op het Toon-scherm af:\n"
                        "1) Accepteer het scherm met lege instellingen.\n"
                        "2) Wacht 10 seconden en haal de Toon even van de stroom.\n"
                        "3) Tik na herstart op 'Klaar'/'Finish' en ga naar Instellingen → Software."
                    )
                else:
                    msg = (
                        "Service Center is verbonden met de Toon! Ga nu op het Toon-scherm naar:\n"
                        "Menu → Instellingen → Software (of herstart de Toon via Instellingen → Software → Herstart)."
                    )
                self._show_live_alert(msg, level="info", actions=("recovery",))
                self.set_status("Service Center verbonden — ga op de Toon naar Instellingen -> Software.")
                return

            if stage == "payload_wait" and not rt.payload_delivered:
                fw_ver = rt.detected_ver or ""
                fw_arch = rt.detected_arch or ""
                fw_tag = " ".join(p for p in (fw_arch, fw_ver) if p)
                self._show_live_alert(
                    f"GetUpgrade ({fw_tag or 'Toon'}) is verstuurd — wacht nog even (op 4.9.x/5.x kan ophalen tot ~60s duren).\n"
                    "• Zit je nog niet op het Software-scherm? Tik op de Toon op: Menu -> Instellingen -> Software.\n"
                    "• Zie je een update-melding op het scherm, laat de Toon dan rustig doorgaan.",
                    level="info",
                    actions=("recovery",) if fw_arch.lower() != "qb2" else (),
                )
                self.set_status(f"Wacht op payload-ophalen ({fw_tag or 'Toon'}) — tot ~60s...")
                self._schedule_stage_watchdog("payload", delay_ms=45000)
                return

            if stage == "payload" and not rt.payload_delivered:
                fw_ver = rt.detected_ver or ""
                fw_arch = rt.detected_arch or ""
                fw_tag = f"{fw_arch} {fw_ver}".strip()
                lbl = self._live_checks.get("payload")
                if lbl is not None:
                    lbl.configure(
                        text=(
                            f"[!] 4. Toon haalt payload nog niet op — "
                            + (f"gedetecteerde firmware: {fw_tag}" if fw_tag else "zie actieadvies hieronder")
                        ),
                        fg="#b45309",
                        font=("Segoe UI", 10, "bold"),
                    )
                self._set_step_state("payload", "error")
                alert_lvl, alert_msg, alert_actions = build_payload_timeout_guidance(
                    fw_arch,
                    fw_ver,
                    rt.dpc_subscriptions_seen,
                    payload_url,
                    payload_port=pl_port,
                )

                self._show_live_alert(alert_msg, level=alert_lvl, actions=alert_actions)
                self.set_status(
                    f"Wacht op payload ({fw_tag or 'onbekende firmware'}) — volg de aanwijzing in Stap 3B."
                )
                self._append_log(
                    "DIAGNOSE STAP 3B (4): GetUpgrade is naar de Toon gestuurd"
                    + (f" (firmware={fw_tag})" if fw_tag else "")
                    + ", maar er kwam geen payload-verzoek binnen."
                )

        self._payload_watchdog_id = self.root.after(delay_ms, _on_timeout)

    def _schedule_payload_watchdog(self, delay_ms: int | None = None) -> None:
        if delay_ms is not None:
            self._schedule_stage_watchdog("payload", delay_ms=delay_ms)
        else:
            self._schedule_stage_watchdog("payload_wait", delay_ms=15000)

    def _reset_live_checks(self) -> None:
        self._cancel_payload_watchdog()
        self._stop_toon_log_polling()
        self._log_poll_seen_lines = []
        self._clear_live_alert()
        for k in self._stage_state:
            self._stage_state[k] = False
        self._detected_toon_ip = ""
        self._toon_other_dns_hit = None
        self._set_live_check("dns", False, "1. DNS-verzoek feed.hae.int ontvangen (wacht op Toon...)")
        self._set_live_check("service_center", False, "2. Service Center contact (:31080 token / Boxtalk)")
        self._set_live_check("upgrade", False, "3. GetUpgrade injectie verstuurd naar Toon")
        self._set_live_check("payload", False, "4. Bootstrap-script opgehaald door Toon")
        self._set_live_check("toon_log", False, "5. Script-uitvoering (/rsrc/log) & live SSH/TSC-bewijs")
        self.toon_ssh_var.set("Toon IP / SSH: wacht op Toon-contact...")
        self.btn_copy_ssh.configure(state="disabled")
        self.btn_open_ssh.configure(state="disabled")
        self._set_step_state("toon_contact", "pending")
        self._set_step_state("payload", "pending")

    def _toggle_key_visibility(self) -> None:
        self.key_entry.configure(show="" if self.show_key_var.get() else "*")

    def _append_log(self, msg: str) -> None:
        ts = time.strftime("%H:%M:%S")
        line = f"[{ts}] {msg}\n"

        def _write() -> None:
            self.log_box.insert("end", line)
            line_count = int(self.log_box.index("end-1c").split(".")[0])
            if line_count > MAX_LOG_LINES:
                self.log_box.delete("1.0", f"{line_count - MAX_LOG_LINES}.0")
            self.log_box.see("end")

        self._safe_ui(_write)

    def set_status(self, text: str) -> None:
        self._safe_ui(lambda: self.status_var.set(text))

    _set_status = set_status

    def _copy_logs(self) -> None:
        content = self.log_box.get("1.0", "end-1c")
        self.root.clipboard_clear()
        self.root.clipboard_append(content)
        self.set_status("Logs gekopieerd naar klembord.")

    def _save_logs(self) -> None:
        path = filedialog.asksaveasfilename(
            title="Logs opslaan",
            defaultextension=".txt",
            filetypes=[("Tekstbestanden", "*.txt"), ("Alle bestanden", "*.*")],
        )
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(self.log_box.get("1.0", "end-1c"))
            self.set_status(f"Logs opgeslagen naar {path}")
        except OSError as exc:
            messagebox.showerror("Opslaan mislukt", f"Kon logs niet opslaan: {exc}")

    def _clear_logs(self) -> None:
        self.log_box.delete("1.0", "end")

    def _refresh_ips(self) -> list[str]:
        preferred_subnet = self.subnet_var.get().strip()
        ips = get_local_ipv4_addresses(preferred_subnet=preferred_subnet)
        self.ip_combo["values"] = ips
        if ips and (
            self.ip_var.get().strip() not in ips
            or (
                not is_ip_in_subnet(self.ip_var.get().strip(), preferred_subnet)
                and is_ip_in_subnet(ips[0], preferred_subnet)
            )
        ):
            self.ip_var.set(ips[0])
        return ips

    def _on_refresh_ips(self) -> None:
        ips = self._refresh_ips()
        if self.router_mode_var.get() == "manual":
            self._refresh_manual_router_instructions()
        self._run_preflight_checks(user_initiated=True)
        if ips:
            self.set_status(
                f"IP-adressen ververst ({time.strftime('%H:%M:%S')}): actief={self.ip_var.get().strip()} ({len(ips)} gevonden)."
            )
        else:
            self.set_status(f"IP-adressen ververst ({time.strftime('%H:%M:%S')}): geen netwerk-IP gevonden.")

    def _run_preflight_checks(self, *, user_initiated: bool = False) -> None:
        ips = self._refresh_ips()
        selected_ip = self.ip_var.get().strip()
        upstream_dns = self.upstream_dns_var.get().strip()
        subnet_cidr = self.subnet_var.get().strip()
        self._detected_gateway = get_default_gateway_ipv4()

        entries: list[tuple[str, str]] = []
        has_error = False
        has_warn = False

        # 1. Admin check (knop alleen zichtbaar tonen wanneer elevation echt nodig is)
        if is_windows_admin():
            self.btn_relaunch_admin.configure(text="✓ Al Administrator", state="disabled")
            self.btn_relaunch_admin.pack_forget()
            entries.append(("ok", "[OK] Windows Administrator-rechten actief (poort UDP/53 binden toegestaan).\n"))
        else:
            self.btn_relaunch_admin.configure(text="Herstart als Administrator", state="normal")
            self.btn_relaunch_admin.pack(side="left", before=self.btn_firewall_fix)
            has_warn = True
            entries.append(
                (
                    "warn",
                    "[LET OP] Niet gestart als Administrator. Klik hieronder op 'Herstart als Administrator' als UDP/53 of firewall wordt geweigerd.\n",
                )
            )

        # 2. Gateway check
        if self._detected_gateway:
            entries.append(("ok", f"[OK] Gedetecteerde standaardgateway (router): {self._detected_gateway}\n"))
        else:
            has_warn = True
            entries.append(("warn", "[LET OP] Geen standaardgateway gedetecteerd.\n"))

        # 3. IPv4 check + virtuele adapter + (alleen indien al aangemaakt) test-VLAN subnet check
        if not ips:
            has_error = True
            entries.append(("err", "[FOUT] Geen lokale IPv4-adressen gedetecteerd. Controleer je netwerkverbinding.\n"))
        else:
            entries.append(("ok", f"[OK] Gevonden lokale IPv4-adressen: {', '.join(ips)}\n"))

        if not selected_ip or not is_valid_ipv4(selected_ip):
            has_error = True
            entries.append(("err", "[FOUT] Geen geldig Laptop IPv4-adres geselecteerd.\n"))
        else:
            if is_likely_virtual_ipv4(selected_ip):
                has_warn = True
                entries.append(
                    (
                        "warn",
                        f"[LET OP] Geselecteerd IP {selected_ip} lijkt op een virtuele/APIPA-adapter (Docker/WSL/Hyper-V). Kies bij voorkeur je Wi-Fi/LAN-IP.\n",
                    )
                )
            has_active_unifi_vlan = bool(
                self.created_network_id or self.created_wifi_id or self.modified_wifi_snapshot
            )
            can_sync_vlan_dns = False
            if self.router_mode_var.get() == "manual":
                entries.append(
                    (
                        "ok",
                        f"[OK] Handmatige router-modus actief: stel op je router {selected_ip} in als Primaire DHCP DNS.\n",
                    )
                )
            elif has_active_unifi_vlan:
                try:
                    validate_subnet_cidr(subnet_cidr)
                    if is_ip_in_subnet(selected_ip, subnet_cidr):
                        vlan_dns = self.vlan_dns_var.get().strip()
                        if self.created_network_id and vlan_dns and selected_ip != vlan_dns:
                            has_warn = True
                            can_sync_vlan_dns = True
                            entries.append(
                                (
                                    "warn",
                                    f"[LET OP] Laptop zit in test-VLAN op {selected_ip}, maar UniFi VLAN DHCP DNS staat nog op {vlan_dns}. "
                                    "Klik op 'Sync UniFi VLAN DNS -> Laptop-IP' of stel vast IP in.\n",
                                )
                            )
                        else:
                            entries.append(
                                ("ok", f"[OK] Laptop IP {selected_ip} valt binnen actief test-VLAN {subnet_cidr}.\n")
                            )
                    else:
                        has_warn = True
                        entries.append(
                            (
                                "warn",
                                f"[LET OP] Er is een test-VLAN ({subnet_cidr}) aangemaakt, maar Laptop IP {selected_ip} valt daarbuiten. "
                                "Verbind je laptop met de test-Wi-Fi en klik 'Ververs IP's'.\n",
                            )
                        )
                except ValueError:
                    pass
            else:
                entries.append(
                    (
                        "info",
                        "[INFO] Nog geen test-VLAN actief — gebruik Stap 2 als je er een wilt aanmaken, of draai direct op dit netwerk.\n",
                    )
                )

            if self.toon_runtime and self.toon_runtime.is_running and selected_ip != self.toon_runtime.laptop_ip:
                has_warn = True
                entries.append(
                    (
                        "warn",
                        f"[LET OP] Draaiende servers staan nog ingesteld op {self.toon_runtime.laptop_ip} (niet {selected_ip}) — stop/herstart servers op Tab 3.\n",
                    )
                )
            if can_sync_vlan_dns and self._unifi_verified:
                self.btn_sync_vlan_dns.configure(state="normal")
                if not self.btn_sync_vlan_dns.winfo_manager():
                    self.btn_sync_vlan_dns.pack(side="left", padx=(6, 0), after=self.btn_firewall_fix)
            else:
                self.btn_sync_vlan_dns.configure(state="disabled")
                self.btn_sync_vlan_dns.pack_forget()

        if self.use_1_1_inject_var.get() or (
            self.payload_port_var.get().strip() not in ("", "80")
        ) or (
            self.upstream_dns_var.get().strip() not in ("", "1.1.1.1")
        ):
            self._toggle_adv_net_panel(force_show=True)

        # 4. Upstream DNS & korte hostmodus
        if not upstream_dns:
            has_warn = True
            entries.append(
                (
                    "warn",
                    "[LET OP] Upstream DNS is leeg — bij starten wordt automatisch 1.1.1.1 gebruikt (werkt ook volledig offline zonder WAN).\n",
                )
            )
        elif not is_valid_ipv4(upstream_dns):
            has_error = True
            entries.append(
                (
                    "err",
                    f"[FOUT] Ongeldig Upstream DNS IPv4-adres: '{upstream_dns}'. Tip: laat dit gewoon op 1.1.1.1 staan (werkt ook offline).\n",
                )
            )
        elif is_self_loop_upstream("0.0.0.0", upstream_dns, selected_ip, local_ips=ips):
            has_error = True
            entries.append(
                (
                    "err",
                    f"[FOUT] Upstream DNS ({upstream_dns}) mag niet verwijzen naar 127.0.0.1 of je Laptop-IP (veroorzaakt DNS-lus). Tip: laat op 1.1.1.1 staan.\n",
                )
            )
        else:
            entries.append(
                (
                    "ok",
                    f"[OK] Upstream DNS-server: {upstream_dns} (alleen voor internetdomeinen; laat op 1.1.1.1 — werkt ook offline zonder WAN)\n",
                )
            )

        if self.use_1_1_inject_var.get():
            has_warn = True
            entries.append(
                (
                    "warn",
                    "[LET OP] '1.1' (1.0.0.1) staat aangevinkt: werkt NIET achter een gewone router/UniFi/GL.iNet Opal zonder static route naar je laptop. "
                    "Vink uit voor veilig gebruik via lokale DNS 'r.t'.\n",
                )
            )

        # 5. Poorten
        if self.dns_server and self.dns_server.is_running:
            entries.append(("ok", f"[OK] DNS-poort UDP/53 is actief in deze app ({self.dns_server.listen_ip}).\n"))
        else:
            ok53, bind_host, msg53 = resolve_dns_bind_ip(selected_ip)
            if ok53:
                entries.append(("ok", f"[OK] DNS-poort: {msg53}\n"))
            else:
                has_error = True
                owners = get_port_owners(53, "udp")
                owner_hint = f" Eigenaar: {'; '.join(owners)}." if owners else ""
                entries.append(
                    (
                        "err",
                        f"[FOUT] DNS-poort: {msg53}.{owner_hint} Gebruik 'Herstart als Administrator' of 'DNS & Poort Hulp' hieronder.\n",
                    )
                )

        if self.toon_runtime and self.toon_runtime.bound_sc_port:
            entries.append(("ok", f"[OK] Service Center TCP/31080 is actief in deze app ({self.toon_runtime.listen_ip}).\n"))
        else:
            ok31080, sc_bind_ip, msg31080 = resolve_bind_ip(31080, "tcp", selected_ip)
            if ok31080:
                entries.append(("ok", f"[OK] Service Center-poort: {msg31080}\n"))
            else:
                has_error = True
                entries.append(("err", f"[FOUT] Service Center-poort: {msg31080}\n"))

        try:
            p_port = parse_payload_port(self.payload_port_var.get())
            if self.toon_runtime and self.toon_runtime.bound_payload_port == p_port:
                entries.append(("ok", f"[OK] Payload-poort TCP/{p_port} is actief in deze app ({self.toon_runtime.payload_listen_ip}).\n"))
            elif p_port == 31080:
                if ok31080:
                    entries.append(("ok", "[OK] Payload-poort: deelt TCP/31080 met Service Center.\n"))
                else:
                    has_error = True
                    entries.append(("err", f"[FOUT] Payload-poort (31080): {msg31080}\n"))
            else:
                okpl, pl_bind_ip, msgpl = resolve_bind_ip(p_port, "tcp", selected_ip)
                if okpl:
                    entries.append(("ok", f"[OK] Payload-poort: {msgpl}\n"))
                    if p_port != 80:
                        has_warn = True
                        entries.append(
                            (
                                "warn",
                                f"[LET OP] Payload-poort staat op {p_port} i.p.v. 80: <Ver>-string wordt >16 tekens. "
                                "Zet op 80 voor maximale compatibiliteit (zeker op Toon 4.9.x).\n",
                            )
                        )
                elif self.auto_payload_port_var.get():
                    fallback_port = 31080 if ok31080 else None
                    if fallback_port is None:
                        found_pl = find_free_port(8081 if p_port == 80 else p_port + 1, "tcp", preferred_ip=selected_ip)
                        fallback_port = found_pl[0] if found_pl else None
                    if fallback_port is not None:
                        has_warn = True
                        entries.append(
                            (
                                "warn",
                                f"[LET OP] Payload-poort TCP/{p_port} is bezet — bij starten wordt automatisch TCP/{fallback_port} gekozen. "
                                f"Hierdoor wordt de <Ver>-string >16 tekens (op 4.9.x firmware kan dat te lang zijn; maak zo mogelijk TCP/80 vrij).\n",
                            )
                        )
                    else:
                        has_error = True
                        entries.append(("err", f"[FOUT] Payload-poort: {msgpl}\n"))
                else:
                    has_error = True
                    entries.append(("err", f"[FOUT] Payload-poort: {msgpl}\n"))
        except ValueError as exc:
            p_port = 80
            has_error = True
            entries.append(("err", f"[FOUT] Payload-poort: {exc}\n"))

        fw_ok, fw_issues = check_windows_firewall_rules(p_port)
        if fw_ok:
            fw_ports_label = "UDP/53 en TCP/31080" if p_port == 31080 else f"UDP/53, TCP/31080 en TCP/{p_port}"
            entries.append(("ok", f"[OK] Windows Firewall-regels voor {fw_ports_label} aanwezig.\n"))
        else:
            has_error = True
            entries.append(
                (
                    "err",
                    f"[FOUT] Windows Firewall: {', '.join(fw_issues)} — hierdoor kan Toon geen verbinding maken (blokkeert het proces). "
                    "Klik hieronder op 'Windows Firewall Openzetten'.\n",
                )
            )

        # 6. Lokale systeemtools op deze pc (geen aannames over geïnstalleerde tools)
        ssh_exe = resolve_ssh_executable()
        if ssh_exe:
            entries.append(("ok", f"[OK] OpenSSH-client gevonden: {ssh_exe}\n"))
        else:
            has_warn = True
            if os.name == "nt":
                ssh_hint = (
                    "Installeer 'OpenSSH Client' via Windows Instellingen -> Apps -> Optionele onderdelen "
                    "(of PowerShell Admin: Add-WindowsCapability -Online -Name OpenSSH.Client~~~~0.0.1.0)."
                )
            else:
                ssh_hint = "Installeer 'openssh-client' (Linux) of Xcode Command Line Tools (macOS)."
            entries.append(
                (
                    "warn",
                    f"[LET OP] Geen SSH-client ('ssh') gevonden: rooten zelf werkt wel, maar 'Test Root (Bewijs)', "
                    f"'Open SSH' en 'Update Toon Firmware' vereisen SSH. {ssh_hint}\n",
                )
            )
        if os.name == "nt":
            if shutil.which("powershell"):
                entries.append(("ok", "[OK] Windows PowerShell beschikbaar voor UAC en interactieve SSH.\n"))
            else:
                has_warn = True
                entries.append(
                    (
                        "warn",
                        "[LET OP] 'powershell' ontbreekt in PATH: automatische UAC-herstart, firewall-regels en PowerShell SSH-vensters werken dan niet.\n",
                    )
                )

        entries.append(
            (
                "info",
                "\nOpmerking: Toon-firmware vereist vast UDP/53 en TCP/31080; Payload-poort 80 geeft de vereiste 16-teken string (7.;curl r.t|sh;;). "
                "Upstream DNS (1.1.1.1) mag altijd blijven staan en de hele tool werkt ook volledig offline zonder internet/WAN "
                "(FreeToon/ReToon gebruiken Windows-internet of de meegeleverde offline bestanden).",
            )
        )

        checked_at = time.strftime("%H:%M:%S")
        summary_header = (
            ("err", f"Controle uitgevoerd om {checked_at} — er zijn nog fouten die eerst opgelost moeten worden.\n\n")
            if has_error
            else (
                ("warn", f"Controle uitgevoerd om {checked_at} — bruikbaar, maar er zijn aandachtspunten (zie [LET OP]).\n\n")
                if has_warn
                else ("ok", f"Controle uitgevoerd om {checked_at} — alles staat goed! Je kunt verder naar Stap 2 of Stap 3.\n\n")
            )
        )

        self.checks_text.delete("1.0", "end")
        self.checks_text.insert("end", summary_header[1], summary_header[0])
        for tag, line in entries:
            self.checks_text.insert("end", line, tag)
        self.checks_text.see("1.0")

        if has_error:
            self._set_step_state("preflight", "error")
            if user_initiated:
                self.set_status(f"Controle ({checked_at}): fouten gevonden — bekijk rode regels in Stap 1.")
        elif has_warn:
            self._set_step_state("preflight", "active")
            if user_initiated:
                self.set_status(f"Controle ({checked_at}): geslaagd met aandachtspunten (oranje regels).")
        else:
            self._set_step_state("preflight", "done")
            if user_initiated:
                self.set_status(f"Controle ({checked_at}): alle preflight checks zijn groen!")

        self._update_exec_summary()

    def _update_extra_app_versions_label(self) -> None:
        prefer = bool(self.prefer_latest_extra_var.get())
        src_labels = {
            "online": "GitHub nieuwste",
            "cache": "nieuwste cache",
            "bundled": "gebundeld",
        }
        parts = []
        sources: list[str] = []
        for app_key, app_label in (("freetoon", "FreeToon"), ("retoon", "ReToon")):
            info = get_extra_app_info(app_key, prefer_latest=prefer)
            src_key = info.get("source", "bundled")
            sources.append(src_key)
            src = src_labels.get(src_key, src_key)
            parts.append(f"{app_label}: v{info['version']} ({info['date']}, {src})")
        self.extra_app_versions_var.set("  |  ".join(parts))
        if self.extra_ui_var.get() == "none":
            self.extra_app_versions_label.configure(fg="#64748b")
        elif all(s == "online" for s in sources):
            self.extra_app_versions_label.configure(fg="#15803d")
        elif prefer and any(s == "bundled" for s in sources) and self._extra_apps_checked_online:
            self.extra_app_versions_label.configure(fg="#b45309")
        else:
            self.extra_app_versions_label.configure(fg="#1e40af")

    def _refresh_extra_app_versions_async(self, *, force: bool = False) -> None:
        if self._extra_fetch_busy:
            return
        if not force and self._extra_apps_checked_online:
            return
        self._extra_fetch_busy = True
        self.btn_refresh_extra_apps.configure(state="disabled", text="Ophalen...")

        def _work() -> list[tuple[bool, dict[str, str], str]]:
            out: list[tuple[bool, dict[str, str], str]] = []
            for app_name in ("freetoon", "retoon"):
                try:
                    out.append(fetch_latest_extra_app(app_name))
                except Exception as exc:
                    fb = get_extra_app_info(app_name, prefer_latest=True)
                    out.append(
                        (False, fb, f"Onverwachte fout bij ophalen {app_name} ({exc}); fallback naar v{fb['version']}")
                    )
            return out

        def _done(results: list[tuple[bool, dict[str, str], str]]) -> None:
            self._extra_fetch_busy = False
            self._extra_apps_checked_online = True
            if self._is_closing:
                return
            try:
                if self.root.winfo_exists():
                    btn_state = "normal" if self.extra_ui_var.get() in ("freetoon", "retoon") else "disabled"
                    self.btn_refresh_extra_apps.configure(state=btn_state, text="Ververs versies")
            except tk.TclError:
                return
            self._update_extra_app_versions_label()
            failed_msgs: list[str] = []
            for ok, _meta, msg in results:
                self._append_log(msg if ok else f"[Fallback] {msg}")
                if not ok:
                    failed_msgs.append(msg)
            if failed_msgs:
                self.set_status("GitHub versiecheck deels mislukt — automatische fallback naar cache/gebundeld actief.")
                if force:
                    messagebox.showwarning(
                        "Kon nieuwste versie niet ophalen",
                        "Het ophalen van de nieuwste FreeToon/ReToon release vanaf GitHub is mislukt:\n\n- "
                        + "\n- ".join(failed_msgs)
                        + "\n\nGeen probleem: de tool valt automatisch terug op de lokaal gecachte of gebundelde versie.",
                    )
            elif force:
                self.set_status("Nieuwste FreeToon & ReToon versies geverifieerd.")

        def _runner() -> None:
            res = _work()
            self._safe_ui(lambda: _done(res))

        threading.Thread(
            target=_runner,
            name="ExtraAppsRefresh",
            daemon=True,
        ).start()

    def _on_extra_ui_auto_switch_changed(self) -> None:
        ui = self.extra_ui_var.get()
        if ui == "retoon" and self.extra_ui_auto_switch_var.get():
            proceed = messagebox.askyesno(
                "ReToon direct downloaden & starten?",
                "Je hebt gekozen om ReToon meteen na het rooten automatisch te downloaden en te starten.\n\n"
                "• ReToon is vooral interessant als je al Home Assistant in huis gebruikt en is volgens de makers nog in testfase (nog niet op een echte cv-ketel getest).\n"
                "• De Toon moet tijdens deze stap werkend internet hebben (download ca. 13 MB op Toon 1 / ca. 29 MB op Toon 2) en herstart naar ReToon OS.\n\n"
                "Wil je direct overschakelen? (Kies 'Nee' om alleen veilig de ReToon-app klaar te zetten op het Toon-scherm.)",
            )
            if not proceed:
                self.extra_ui_auto_switch_var.set(False)
                self._append_log("Direct opstarten van ReToon uitgeschakeld; alleen veilige app-tegel wordt klaargezet.")
        elif ui == "freetoon" and self.extra_ui_auto_switch_var.get():
            self._append_log(
                "FreeToon direct starten ingeschakeld (vereist internet op test-Wi-Fi; bij fout blijft standaard Toon-UI intact)."
            )
        self._on_extra_ui_user_changed()

    def _on_prefer_latest_changed(self) -> None:
        prefer = bool(self.prefer_latest_extra_var.get())
        if self.toon_runtime is not None:
            self.toon_runtime.set_prefer_latest_extra_apps(prefer)
        self._update_extra_app_versions_label()
        self._append_log(
            "FreeToon/ReToon bron ingesteld op: eerst nieuwste versie van GitHub (fallback: gebundeld)."
            if prefer
            else "FreeToon/ReToon bron ingesteld op: alleen lokaal gebundelde versies."
        )
        if prefer and not self._extra_apps_checked_online:
            self._refresh_extra_app_versions_async(force=False)

    def _refresh_extra_ui_controls(self) -> None:
        ui = self.extra_ui_var.get()
        if ui not in EXTRA_UI_INFO:
            ui = "none"
            self.extra_ui_var.set(ui)
        self.extra_ui_hint_var.set(EXTRA_UI_INFO[ui])
        if ui == "none":
            self.extra_ui_auto_switch_var.set(False)
            self.chk_extra_ui_auto.configure(state="disabled")
            self.chk_prefer_latest_extra.configure(state="disabled", fg="#64748b")
            self.btn_refresh_extra_apps.configure(state="disabled")
            self.btn_refresh_extra_apps.pack_forget()
            self._extra_detail_frame.pack_forget()
            self.extra_ui_hint_label.configure(fg="#334155")
        elif ui == "freetoon":
            self.chk_extra_ui_auto.configure(state="normal")
            self.chk_prefer_latest_extra.configure(state="normal", fg="#0f172a")
            if not self._extra_fetch_busy:
                self.btn_refresh_extra_apps.configure(state="normal")
            if not self.btn_refresh_extra_apps.winfo_manager():
                self.btn_refresh_extra_apps.pack(side="right")
            if not self._extra_detail_frame.winfo_manager():
                self._extra_detail_frame.pack(fill="x", pady=(2, 0), before=self.extra_ui_hint_label)
            self.extra_ui_hint_label.configure(fg="#1e40af")
        else:
            self.chk_extra_ui_auto.configure(state="normal")
            self.chk_prefer_latest_extra.configure(state="normal", fg="#0f172a")
            if not self._extra_fetch_busy:
                self.btn_refresh_extra_apps.configure(state="normal")
            if not self.btn_refresh_extra_apps.winfo_manager():
                self.btn_refresh_extra_apps.pack(side="right")
            if not self._extra_detail_frame.winfo_manager():
                self._extra_detail_frame.pack(fill="x", pady=(2, 0), before=self.extra_ui_hint_label)
            self.extra_ui_hint_label.configure(fg="#92400e")
        self._update_extra_app_versions_label()

    def _on_extra_ui_user_changed(self) -> None:
        self._refresh_extra_ui_controls()
        ui = self.extra_ui_var.get()
        cur = self.payload_editor.get("1.0", "end-1c").replace("\r\n", "\n").replace("\r", "\n").strip()
        is_root_now = any(
            cur == build_root_payload(u, sw).strip()
            for u in ("none", "freetoon", "retoon")
            for sw in (False, True)
        )
        # Wanneer iemand FreeToon/ReToon kiest (of al op Root-payload zit), werk het Root-script direct bij
        if ui != "none" or is_root_now:
            self._set_root_payload()
        if ui in ("freetoon", "retoon") and self.prefer_latest_extra_var.get() and not self._extra_apps_checked_online:
            self._refresh_extra_app_versions_async(force=False)

    def _sync_runtime_payload_live(self, *, announce: bool = True) -> None:
        raw = self.payload_editor.get("1.0", "end-1c")
        norm = raw.replace("\r\n", "\n").replace("\r", "\n").strip()
        matched_root: tuple[str, bool] | None = None
        for ui in ("none", "freetoon", "retoon"):
            for sw in (False, True):
                if norm == build_root_payload(ui, sw).strip():
                    matched_root = (ui, sw)
                    break
            if matched_root is not None:
                break

        if matched_root is not None:
            active_preset = "root"
            ui, sw = matched_root
            if ui == "none":
                mode_text = "Actieve payload: ROOT-PAYLOAD (Toon 1 & 2 zelfvoorzienend — installeert Dropbear SSH, ToonStore & instellingen)"
            elif ui == "freetoon":
                mode_text = (
                    "Actieve payload: ROOT-PAYLOAD + FREETOON (root + installeert FreeToon & start direct om)"
                    if sw
                    else "Actieve payload: ROOT-PAYLOAD + FREETOON APP (root + zet FreeToon-app klaar op Toon)"
                )
            else:
                mode_text = (
                    "Actieve payload: ROOT-PAYLOAD + RETOON (root + start ReToon setup voor Home Assistant)"
                    if sw
                    else "Actieve payload: ROOT-PAYLOAD + RETOON APP (root + zet ReToon-app voor Home Assistant klaar)"
                )
            self.payload_mode_var.set(mode_text)
            self.payload_mode_label.configure(bg="#fef2f2", fg="#991b1b", highlightbackground="#fecaca")
        elif norm == DEFAULT_TEST_PAYLOAD.strip():
            active_preset = "test"
            self.payload_mode_var.set(
                "Actieve payload: TEST-PAYLOAD (veilig — toont melding + herstart GUI)"
            )
            self.payload_mode_label.configure(bg="#eff6ff", fg="#1e40af", highlightbackground="#bfdbfe")
        elif norm == SSH_CHECK_PAYLOAD.strip():
            active_preset = "diag"
            self.payload_mode_var.set("Actieve payload: DIAGNOSE-PAYLOAD (alleen ps/id naar /tmp/toon_root_check.txt)")
            self.payload_mode_label.configure(bg="#f8fafc", fg="#334155", highlightbackground="#cbd5e1")
        else:
            active_preset = "custom"
            self.payload_mode_var.set(f"Actieve payload: AANGEPAST SCRIPT ({len(norm)} tekens)")
            self.payload_mode_label.configure(bg="#fefce8", fg="#854d0e", highlightbackground="#fde047")

        preset_buttons = {
            "root": self.btn_root_payload,
            "test": self.btn_test_payload,
            "diag": self.btn_diag_payload,
        }
        for key, btn in preset_buttons.items():
            btn.configure(style="Primary.TButton" if key == active_preset else "TButton")

        if self.toon_runtime is not None and norm:
            prev_norm = self.toon_runtime.payload_cmd.replace("\r\n", "\n").replace("\r", "\n").strip()
            self.toon_runtime.update_payload_cmd(raw.strip())
            if norm != prev_norm and not self._stage_state["payload_done"]:
                self.toon_runtime.reset_payload_tracking()
                self._stage_state["payload"] = False
                self._set_live_check("payload", False, "4. Bootstrap-script opgehaald door Toon")
                self._set_live_check("toon_log", False, "5. Script-uitvoering (/rsrc/log) & live SSH/TSC-bewijs")
                self._stop_toon_log_polling()
            if announce:
                self._append_log("Actieve payload op draaiende Payload-server direct bijgewerkt.")
        self._update_exec_summary()

    def _update_exec_summary(self) -> None:
        if not hasattr(self, "exec_summary_var"):
            return
        ip_txt = self.ip_var.get().strip() or "(geen IP)"
        port_txt = self.payload_port_var.get().strip() or "80"
        host_mode = "1.1 (1.0.0.1)" if self.use_1_1_inject_var.get() else "r.t (DNS)"
        mode_short = (self.payload_mode_var.get() or "").replace("Actieve payload: ", "").split(" (", 1)[0]
        notes: list[str] = []
        if is_valid_ipv4(ip_txt) and is_likely_virtual_ipv4(ip_txt):
            notes.append("virtueel IP")
        if port_txt != "80":
            notes.append("poort != 80 (>16 tekens)")
        if self.use_1_1_inject_var.get():
            notes.append("1.1 vereist route")
        if "TEST-PAYLOAD" in mode_short:
            notes.append("alleen testmelding")

        if notes:
            self.exec_summary_var.set(
                f"Overzicht: Laptop={ip_txt} | Host={host_mode} | Poort={port_txt} | Payload={mode_short}  — LET OP: {', '.join(notes)}"
            )
            self.exec_summary_label.configure(bg="#fef3c7", fg="#92400e")
        else:
            self.exec_summary_var.set(
                f"Klaar om te starten: Laptop={ip_txt} | Host=r.t (16 tekens) | Poort=80 | Payload={mode_short}"
            )
            self.exec_summary_label.configure(bg="#f0fdf4", fg="#166534")

    def _load_payload_file(self) -> None:
        path = filedialog.askopenfilename(title="Kies payload-script")
        if not path:
            return
        if not os.path.isfile(path):
            messagebox.showerror("Bestand niet gevonden", f"Kan bestand niet openen:\n{path}")
            return
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                content = fh.read()
        except OSError as exc:
            messagebox.showerror("Leesfout", f"Kon payloadbestand niet lezen:\n{exc}")
            return
        self.payload_editor.delete("1.0", "end")
        self.payload_editor.insert("1.0", content)
        self._toggle_adv_payload_panel(force_show=True)
        self._sync_runtime_payload_live(announce=True)
        self._append_log(f"Payload geladen uit {path}")

    def _set_root_payload(self) -> None:
        ui = self.extra_ui_var.get()
        sw = bool(self.extra_ui_auto_switch_var.get()) and ui != "none"
        script = build_root_payload(ui, sw)
        self.payload_editor.delete("1.0", "end")
        self.payload_editor.insert("1.0", script)
        self._sync_runtime_payload_live(announce=True)
        extra_note = f" + {ui}{' (direct starten)' if sw else ' app'}" if ui != "none" else ""
        self._append_log(
            f"Zelfvoorzienende Root-payload (Toon 1 & 2{extra_note}) ingesteld — gebruikt lokaal gebundelde pakketten & toon_apply_root.sh."
        )

    def _set_test_payload(self) -> None:
        self.payload_editor.delete("1.0", "end")
        self.payload_editor.insert("1.0", DEFAULT_TEST_PAYLOAD)
        self._sync_runtime_payload_live(announce=True)
        self._append_log("Test-payload ingesteld (Toon-schermmelding + killall -9 qt-gui)")

    def _set_diag_payload(self) -> None:
        self.payload_editor.delete("1.0", "end")
        self.payload_editor.insert("1.0", SSH_CHECK_PAYLOAD)
        self._toggle_adv_payload_panel(force_show=True)
        self._sync_runtime_payload_live(announce=True)
        self._append_log("Diagnose-payload ingesteld (ps/id naar /tmp/toon_root_check.txt)")

    def _ensure_toon_ssh_config_safe(self, toon_ip: str = "", *, log_result: bool = True) -> bool:
        hostnames: list[str] = ["toon"]
        if self.toon_runtime and self.toon_runtime.commonname:
            cn = self.toon_runtime.commonname.strip()
            if cn and cn.lower() not in [h.lower() for h in hostnames]:
                hostnames.append(cn)
        key = tuple(hostnames)
        try:
            cfg_path = ensure_toon_ssh_config(hostnames=key)
        except (OSError, ValueError) as exc:
            if log_result:
                self._append_log(f"[WARN] Kon ~/.ssh/config niet bijwerken: {exc}")
            return False
        key_str = "|".join(key)
        if key_str not in self._ssh_config_saved_ips:
            self._ssh_config_saved_ips.add(key_str)
            if log_result:
                self._append_log(
                    f"SSH-profiel opgeslagen op hostname ({', '.join(key)}) in {cfg_path} — "
                    f"kaal 'ssh root@{key[-1]}' werkt zodra je router lokale hostnamen oplost."
                )
        return True

    def _format_root_proof_report(
        self,
        proof: ToonRootProof,
        *,
        require_internet: bool = False,
        servers_running: bool = False,
        update_mode: str = "upgrade",
    ) -> tuple[bool, list[str], list[str]]:
        """Bouw leesbare bewijsregels en pre-update blockers op basis van ToonRootProof."""
        lines: list[str] = []
        blockers: list[str] = []

        if proof.ssh_reachable:
            lines.append(f"[OK] TCP/22 (SSH) bereikbaar op {proof.toon_ip}: {proof.ssh_banner}")
        else:
            msg = f"[FOUT] Poort 22 (SSH) op {proof.toon_ip} niet bereikbaar: {proof.error or proof.ssh_banner}"
            lines.append(msg)
            blockers.append(msg)

        if proof.root_login_ok:
            lines.append(f"[BEWIJS] Root SSH-login geslaagd! (uid={proof.uid}, wachtwoord 'toon' geaccepteerd)")
        elif proof.ssh_reachable:
            msg = f"[FOUT] Root SSH-login mislukt: {proof.error or 'authenticatie geweigerd'}"
            lines.append(msg)
            blockers.append(msg)

        if proof.root_login_ok:
            lines.append(f"[BEWIJS] Apparaat & Firmware: arch={proof.arch or '?'}, ver={proof.firmware or '?'}")
            lines.append(
                f"[{'OK' if proof.dropbear_running else 'LET OP'}] Dropbear SSH-server: "
                + ("actief" if proof.dropbear_running else "proces niet gedetecteerd")
            )
            lines.append(
                f"[{'OK' if proof.tsc_installed and proof.tsc_running else 'LET OP'}] TSC daemon (/usr/bin/tsc): "
                + (
                    "geïnstalleerd en actief"
                    if (proof.tsc_installed and proof.tsc_running)
                    else ("geïnstalleerd (nog niet actief)" if proof.tsc_installed else "ontbreekt")
                )
            )
            lines.append(
                f"[{'OK' if proof.toonstore_installed else 'INFO'}] ToonStore (/qmf/qml/apps/toonstore): "
                + ("geïnstalleerd" if proof.toonstore_installed else "niet aanwezig")
            )
            lines.append(
                f"[{'OK' if proof.activated_persisted else 'LET OP'}] Activatie-status (config_happ_scsync.xml): "
                + ("activated=1 op flash" if proof.activated_persisted else "activated=1 niet gevonden")
            )
            lines.append(
                f"[{'OK' if proof.iptables_22_persisted else 'LET OP'}] Firewall persistentie (/etc/default/iptables.conf): "
                + ("poort 22 opgeslagen" if proof.iptables_22_persisted else "poort 22 niet in iptables.conf")
            )
            if proof.root_free_kb > 0 or proof.data_free_kb > 0:
                lines.append(
                    f"[INFO] Vrije schijfruimte: / = {proof.root_free_kb / 1024:.1f} MB, "
                    f"/mnt/data = {proof.data_free_kb / 1024:.1f} MB"
                )
                if require_internet and 0 < proof.root_free_kb < 10240:
                    msg = f"[FOUT] Te weinig vrije ruimte op / ({proof.root_free_kb / 1024:.1f} MB < 10 MB) voor firmware-upgrade."
                    lines.append(msg)
                    blockers.append(msg)

            fw_ver = parse_version_tuple(proof.firmware)
            if fw_ver and fw_ver < (4, 16):
                if update_mode == "fix":
                    msg = (
                        f"[FOUT] Optie '-f' is niet geschikt voor herstelfirmware {proof.firmware} (< 4.16): "
                        "update-rooted.sh verwacht 5.x/6.x-bestanden (/HCBv2/etc/qmf_tenant.xml, TenantSettings.json) en voert zelf geen firmware-upgrade uit. "
                        "Kies eerst 'Interactieve firmware-upgrade' naar bijv. 5.49.19 of 6.3.30."
                    )
                    lines.append(msg)
                    blockers.append(msg)
                else:
                    lines.append(
                        f"[INFO] Let op bij {proof.firmware} recovery-firmware: het extra TSC-tabblad in Instellingen verschijnt pas na een firmware-update naar >=4.16 / 5.x / 6.x."
                    )

            if require_internet:
                if servers_running:
                    msg = "[FOUT] Lokale root-servers (DNS :53 / :31080) draaien nog — stop die eerst ('Stop Lokale Servers') zodat Toon normale DNS & internet krijgt."
                    lines.append(msg)
                    blockers.append(msg)
                if proof.internet_ok is True:
                    lines.append("[OK] Internet & DNS vanaf Toon naar GitHub (update-rooted.sh) werken.")
                elif proof.internet_ok is False:
                    msg = (
                        "[FOUT] Toon heeft vanaf het apparaat geen toegang tot GitHub (raw.githubusercontent.com). "
                        "Zet Toon eerst op je thuis-Wi-Fi met werkend internet (en vul het nieuwe IP uit Toon -> Instellingen -> Internet in), "
                        "of zet op je travelrouter DHCP DNS terug naar automatisch als je daarop updatet."
                    )
                    lines.append(msg)
                    blockers.append(msg)

                if proof.tools_checked:
                    hard_missing = [
                        t for t in proof.missing_fw_tools
                        if not (t == "ip" and update_mode == "upgrade" and proof.ip_fallback in ("busybox", "route"))
                    ]
                    if hard_missing:
                        missing_str = ", ".join(hard_missing)
                        msg = (
                            f"[FOUT] Ontbrekende Toon-commando's zonder fallback in PATH: {missing_str}. "
                            f"Hierdoor faalt update-rooted.sh (bijv. '{hard_missing[0]}: not found'). "
                            "Herstel of installeer eerst de ontbrekende systeemtools op Toon voordat je update."
                        )
                        lines.append(msg)
                        blockers.append(msg)
                    elif "ip" in proof.missing_fw_tools and update_mode == "upgrade":
                        lines.append(
                            f"[INFO] 'ip' ontbreekt in PATH op Toon — gebruikt automatisch '{proof.ip_fallback}' als compatibele route-afhandeling tijdens de update."
                        )
                    else:
                        lines.append(
                            "[OK] Vereiste Toon firmware-tools aanwezig (ip, openvpn, iptables, wget, unzip, curl, awk)."
                        )

                if proof.vpn_checked:
                    if proof.vpn_working_ip and proof.vpn_dead_count > 0:
                        lines.append(
                            f"[OK] vpn.eneco.toon.eu: {proof.vpn_working_count}/{proof.vpn_total_ips} AWS-IP's bereikbaar op TCP/443 "
                            f"({proof.vpn_dead_count} dood — pint {proof.vpn_working_ip} vlak voor de update in /etc/hosts)."
                        )
                    elif proof.vpn_working_ip:
                        lines.append(
                            f"[OK] vpn.eneco.toon.eu: alle {proof.vpn_total_ips} AWS-IP's bereikbaar op TCP/443."
                        )
                    elif proof.vpn_total_ips > 0:
                        lines.append(
                            f"[LET OP] vpn.eneco.toon.eu: 0/{proof.vpn_total_ips} AWS-IP's bereikbaar op TCP/443 vanaf deze pc — "
                            "als Eneco's VPN ook vanaf Toon onbereikbaar is, kan OpenVPN in update-rooted.sh blijven hangen."
                        )
                    elif proof.vpn_error:
                        lines.append(
                            f"[INFO] Kon vpn.eneco.toon.eu niet vooraf testen ({proof.vpn_error})."
                        )

        can_proceed = proof.root_login_ok and len(blockers) == 0
        return can_proceed, lines, blockers

    def _show_test_root_dialog(self) -> None:
        dlg = tk.Toplevel(self.root)
        dlg.title("Test Root (Live SSH Bewijs)")
        dlg.geometry("700x500")
        dlg.transient(self.root)

        wrap = ttk.Frame(dlg, padding=14)
        wrap.pack(fill="both", expand=True)

        ttk.Label(
            wrap,
            text="Verifieer live via SSH (root / wachtwoord 'toon') of de Toon echt geroot is:",
            font=("Segoe UI", 10, "bold"),
            wraplength=660,
        ).pack(anchor="w", pady=(0, 8))

        top_row = ttk.Frame(wrap)
        top_row.pack(fill="x", pady=(0, 8))
        ttk.Label(top_row, text="Toon IP-adres:").pack(side="left")
        ip_var = tk.StringVar(value=self._detected_toon_ip)
        ip_entry = ttk.Entry(top_row, textvariable=ip_var, width=22)
        ip_entry.pack(side="left", padx=(8, 8))
        btn_run = ttk.Button(top_row, text="Test Root Nu", style="Primary.TButton")
        btn_run.pack(side="left")

        verdict_var = tk.StringVar(value="Vul het Toon-IP in en klik op 'Test Root Nu'.")
        verdict_lbl = tk.Label(
            wrap,
            textvariable=verdict_var,
            anchor="w",
            bg="#f8fafc",
            fg="#334155",
            font=("Segoe UI", 9, "bold"),
            padx=8,
            pady=6,
            highlightthickness=1,
            highlightbackground="#cbd5e1",
        )
        verdict_lbl.pack(fill="x", pady=(0, 8))

        proof_box = scrolledtext.ScrolledText(
            wrap,
            wrap="word",
            height=15,
            bg="#ffffff",
            fg="#0f172a",
            font=("Consolas", 9),
            padx=8,
            pady=6,
        )
        proof_box.pack(fill="both", expand=True)

        def _render_result(proof: ToonRootProof) -> None:
            btn_run.configure(state="normal")
            ok_root, lines, _blockers = self._format_root_proof_report(proof)
            proof_box.configure(state="normal")
            proof_box.delete("1.0", "end")
            proof_box.insert("1.0", "\n".join(lines))
            if proof.raw_output:
                proof_box.insert("end", "\n\n--- Ruwe apparaat-uitvoer ---\n" + proof.raw_output)
            self._make_text_readonly_copyable(proof_box)

            for ln in lines:
                self._append_log(f"[ROOT BEWIJS] {ln}")

            if ok_root:
                self._detected_toon_ip = proof.toon_ip
                self._ensure_toon_ssh_config_safe(proof.toon_ip)
                self.btn_copy_ssh.configure(state="normal")
                self.btn_open_ssh.configure(state="normal")
                self.toon_ssh_var.set(f"Toon IP: {proof.toon_ip}  |  SSH: ssh root@{proof.toon_ip}  (wachtwoord: toon)")
                btn_open_dlg.configure(state="normal")
                gaps = self._collect_proof_gaps(proof)
                if not gaps:
                    self._set_live_check(
                        "toon_log",
                        True,
                        f"5. Root BEWEZEN op {proof.toon_ip}! (uid=0, {proof.arch or 'toon'} {proof.firmware or ''})".strip(),
                    )
                    self._set_step_state("payload", "done")
                    verdict_var.set(
                        f"BEWEZEN: Toon ({proof.toon_ip}) is geroot en actief (uid=0, {proof.arch or '?'} {proof.firmware or '?'})."
                    )
                    verdict_lbl.configure(bg="#dcfce7", fg="#166534", highlightbackground="#86efac")
                    self.set_status(f"Root bewezen op {proof.toon_ip} (uid=0, SSH + services werken).")
                else:
                    self._set_live_check(
                        "toon_log",
                        False,
                        f"5. SSH (uid=0) werkt op {proof.toon_ip}, maar onderdelen ontbreken ({', '.join(gaps)})",
                        prefix="[!]",
                        fg="#92400e",
                    )
                    self._set_step_state("payload", "active")
                    verdict_var.set(
                        f"GEDEELTELIJK: SSH root (uid=0) werkt op {proof.toon_ip}, maar controleer: {', '.join(gaps)}."
                    )
                    verdict_lbl.configure(bg="#fef3c7", fg="#92400e", highlightbackground="#f59e0b")
                    self.set_status(f"SSH werkt op {proof.toon_ip}, maar nog niet alle services zijn bevestigd.")
            else:
                self._set_live_check(
                    "toon_log",
                    False,
                    f"5. NIET bewezen op {proof.toon_ip}: SSH root-login mislukt",
                    prefix="[X]",
                    fg="#991b1b",
                )
                self._set_step_state("payload", "error")
                verdict_var.set(f"NIET BEWEZEN: {proof.error or 'kon root-toegang via SSH niet bevestigen.'}")
                verdict_lbl.configure(bg="#fee2e2", fg="#991b1b", highlightbackground="#fca5a5")
                self.set_status(f"Root-test mislukt voor {proof.toon_ip}.")

        def _start_probe() -> None:
            ip = ip_var.get().strip()
            if not is_valid_ipv4(ip):
                messagebox.showerror("Ongeldig Toon-IP", "Vul eerst een geldig IPv4-adres van de Toon in.", parent=dlg)
                return
            btn_run.configure(state="disabled")
            verdict_var.set(f"Bezig met live SSH-verificatie op {ip} (poort 22 + uid=0 + services)...")
            verdict_lbl.configure(bg="#eff6ff", fg="#1e40af", highlightbackground="#bfdbfe")

            def _worker() -> None:
                res = run_toon_ssh_probe(ip, check_internet=False)
                self._safe_ui(lambda r=res: _render_result(r) if dlg.winfo_exists() else None)

            threading.Thread(target=_worker, name="ToonRootProbe", daemon=True).start()

        btn_run.configure(command=_start_probe)
        ip_entry.bind("<Return>", lambda _e: _start_probe())
        btn_row = ttk.Frame(wrap)
        btn_row.pack(fill="x", pady=(8, 0))
        ttk.Button(
            btn_row,
            text="Kopieer Bewijs",
            command=lambda: (
                self.root.clipboard_clear(),
                self.root.clipboard_append(proof_box.get("1.0", "end-1c")),
                self.set_status("Root-bewijs gekopieerd naar klembord."),
            ),
        ).pack(side="left")
        btn_open_dlg = ttk.Button(
            btn_row,
            text="Open SSH",
            command=self._open_ssh_terminal,
            state="disabled",
        )
        btn_open_dlg.pack(side="left", padx=(8, 0))
        ttk.Button(btn_row, text="Sluiten", command=dlg.destroy).pack(side="right")

        if is_valid_ipv4(self._detected_toon_ip):
            _start_probe()

    def _copy_ssh_command(self) -> None:
        if not self._detected_toon_ip:
            return
        ip = self._detected_toon_ip
        self._ensure_toon_ssh_config_safe(ip)
        cmd = f"ssh {TOON_SSH_LEGACY_OPTS} root@{ip}"
        self.root.clipboard_clear()
        self.root.clipboard_append(cmd)
        self.set_status(f"SSH-commando gekopieerd (incl. legacy Dropbear opties): {cmd} (wachtwoord: toon)")

    def _launch_windows_powershell_ssh(self, banner: str, ssh_invocation: str) -> None:
        """Open een los voorgrond-PowerShell-venster (ook bij start vanuit CMD/WT/batch)."""
        safe_banner = banner.replace("'", "''")
        subprocess.Popen(
            [
                "powershell",
                "-NoExit",
                "-Command",
                f"Write-Host '{safe_banner}' -ForegroundColor Cyan; {ssh_invocation}",
            ],
            creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0),
        )

    def _open_ssh_terminal(self) -> None:
        if not self._detected_toon_ip:
            return
        ip = self._detected_toon_ip
        self._ensure_toon_ssh_config_safe(ip)
        ssh_exe = resolve_ssh_executable()
        if not ssh_exe:
            messagebox.showerror(
                "SSH-client ontbreekt",
                "Geen SSH-client ('ssh') gevonden in PATH of Windows System32\\OpenSSH.\n\n"
                "Schakel 'OpenSSH Client' in via Windows Instellingen -> Apps -> Optionele onderdelen.",
            )
            return
        if os.name != "nt":
            messagebox.showinfo(
                "SSH",
                f"Verbind handmatig via:\nssh {TOON_SSH_LEGACY_OPTS} root@{ip}\n(wachtwoord: toon)",
            )
            return
        safe_ssh = ssh_exe.replace("'", "''")
        try:
            self._launch_windows_powershell_ssh(
                f"Verbinden met Toon op {ip} (wachtwoord: toon)",
                f"& '{safe_ssh}' -o StrictHostKeyChecking=no -o UserKnownHostsFile=NUL {TOON_SSH_LEGACY_OPTS} root@{ip}",
            )
        except OSError as exc:
            messagebox.showerror("SSH fout", f"Kon PowerShell SSH-venster niet openen: {exc}")

    def _show_firmware_update_dialog(self) -> None:
        dlg = tk.Toplevel(self.root)
        dlg.title("Toon Firmware Updaten (via SSH + Veiligheidschecks)")
        dlg.geometry("740x610")
        dlg.transient(self.root)

        wrap = ttk.Frame(dlg, padding=14)
        wrap.pack(fill="both", expand=True)

        ttk.Label(
            wrap,
            text="Optioneel na rooten (bijv. 4.9.124 recovery -> 5.49.19 / 6.3.30 voor ToonStore & TSC-menu)",
            font=("Segoe UI", 10, "bold"),
            wraplength=700,
        ).pack(anchor="w", pady=(0, 8))

        info_txt = (
            "Veiligheidschecks worden vooraf uitgevoerd (SSH root, vrije ruimte, internet, Toon-commando's, VPN-IP's en lokale servers):\n"
            "1) Zet Toon op normaal internet/Wi-Fi (thuis-Wi-Fi) en vul Toon's IP in (Instellingen -> Internet). "
            "Bij een travelrouter eerst DHCP DNS op automatisch + WAN aan zetten.\n"
            "2) Deze tool test vpn.eneco.toon.eu op TCP/443 en pint vlak voor update-rooted.sh automatisch een werkend IP in /etc/hosts "
            "(zodat OpenVPN niet blijft hangen op dode AWS-IP's; Toon wist /etc/hosts bij elke reboot).\n"
            "3) In PowerShell straks: vraagt hij bij eerdere afbreking om 'resume/restart', kies 'no'. Kies bijv. 6.3.30 of 5.49.19, "
            "antwoord exact 'yes' (geen 'y'/'ja') op de 3 vragen en typ pas na afloop 'reboot' (stroom NIET loshalen!)."
        )
        ttk.Label(wrap, text=info_txt, justify="left", wraplength=700, foreground="#1e293b").pack(
            anchor="w", pady=(0, 8)
        )

        ip_row = ttk.Frame(wrap)
        ip_row.pack(fill="x", pady=(0, 8))
        ttk.Label(ip_row, text="Toon IP-adres:").pack(side="left")
        fw_ip_var = tk.StringVar(value=self._detected_toon_ip)
        fw_ip_entry = ttk.Entry(ip_row, textvariable=fw_ip_var, width=22)
        fw_ip_entry.pack(side="left", padx=(8, 8))
        btn_check = ttk.Button(ip_row, text="1. Controleer Vereisten", style="Primary.TButton")
        btn_check.pack(side="left")
        btn_stop_local = ttk.Button(ip_row, text="Stop Lokale Servers")
        btn_stop_local.pack(side="right")

        mode_var = tk.StringVar(value="upgrade")
        ttk.Radiobutton(
            wrap,
            text="Interactieve firmware-upgrade naar bijv. 5.49.19 of 6.3.30 (aanbevolen)",
            value="upgrade",
            variable=mode_var,
        ).pack(anchor="w", pady=2)
        ttk.Radiobutton(
            wrap,
            text="(Geavanceerd / herstel ná 5.x/6.x-update): alleen TSC/root-bestanden herstellen (-f, niet voor 4.9.x)",
            value="fix",
            variable=mode_var,
        ).pack(anchor="w", pady=(2, 8))

        pre_status_var = tk.StringVar(
            value="Klik eerst op '1. Controleer Vereisten' — de startknop ontgrendelt pas als alles veilig is."
        )
        pre_status_lbl = tk.Label(
            wrap,
            textvariable=pre_status_var,
            anchor="w",
            bg="#fef3c7",
            fg="#92400e",
            font=("Segoe UI", 9, "bold"),
            padx=8,
            pady=5,
            highlightthickness=1,
            highlightbackground="#f59e0b",
        )
        pre_status_lbl.pack(fill="x", pady=(0, 6))

        pre_box = scrolledtext.ScrolledText(
            wrap,
            wrap="word",
            height=11,
            bg="#f8fafc",
            fg="#0f172a",
            font=("Consolas", 9),
            padx=8,
            pady=6,
        )
        pre_box.pack(fill="both", expand=True)

        verified_state: dict[str, object] = {"ok": False, "ip": "", "mode": "", "ip_fallback": "none", "vpn_pin_ip": ""}

        def _build_remote_cmd() -> str:
            is_cur = bool(verified_state.get("ok") and verified_state.get("ip") == fw_ip_var.get().strip())
            fb = str(verified_state.get("ip_fallback") or "none") if is_cur else "none"
            vpn_pin = str(verified_state.get("vpn_pin_ip") or "") if is_cur else ""
            return build_firmware_update_remote_cmd(mode_var.get(), ip_fallback=fb, vpn_pin_ip=vpn_pin)

        def _update_stop_btn_state() -> None:
            running = bool(
                (self.dns_server and self.dns_server.is_running)
                or (self.toon_runtime and self.toon_runtime.is_running)
            )
            btn_stop_local.configure(state="normal" if running else "disabled")

        btn_row = ttk.Frame(wrap)
        btn_row.pack(fill="x", side="bottom", pady=(10, 0))
        btn_copy_fw = ttk.Button(btn_row, text="Kopieer Commando")
        btn_copy_fw.pack(side="left")
        ttk.Button(btn_row, text="Sluiten", command=dlg.destroy).pack(side="right")
        btn_launch = ttk.Button(btn_row, text="2. Start Update in PowerShell SSH", state="disabled")
        btn_launch.pack(side="right", padx=(0, 8))

        def _invalidate_checks(*_args: object) -> None:
            verified_state["ok"] = False
            btn_launch.configure(state="disabled", style="TButton")

        fw_ip_var.trace_add("write", _invalidate_checks)
        mode_var.trace_add("write", _invalidate_checks)

        def _run_preupdate_checks() -> None:
            ip = fw_ip_var.get().strip()
            if not is_valid_ipv4(ip):
                messagebox.showerror("Ongeldig Toon-IP", "Vul eerst een geldig IPv4-adres van de Toon in.", parent=dlg)
                return
            _invalidate_checks()
            _update_stop_btn_state()
            require_inet = True
            servers_running = bool(
                (self.dns_server and self.dns_server.is_running)
                or (self.toon_runtime and self.toon_runtime.is_running)
            )
            btn_check.configure(state="disabled")
            pre_status_var.set(f"Bezig met veiligheidschecks op {ip} (SSH, schijfruimte, internet)...")
            pre_status_lbl.configure(bg="#eff6ff", fg="#1e40af", highlightbackground="#bfdbfe")

            def _apply_precheck(proof: ToonRootProof) -> None:
                if not dlg.winfo_exists():
                    return
                btn_check.configure(state="normal")
                _update_stop_btn_state()
                can_go, lines, blockers = self._format_root_proof_report(
                    proof,
                    require_internet=require_inet,
                    servers_running=servers_running,
                    update_mode=mode_var.get(),
                )
                pre_box.configure(state="normal")
                pre_box.delete("1.0", "end")
                pre_box.insert("1.0", "\n".join(lines))
                self._make_text_readonly_copyable(pre_box)

                if can_go:
                    self._ensure_toon_ssh_config_safe(ip)
                    use_fb = (
                        proof.ip_fallback
                        if ("ip" in proof.missing_fw_tools and mode_var.get() == "upgrade")
                        else "none"
                    )
                    verified_state.update(
                        {
                            "ok": True,
                            "ip": ip,
                            "mode": mode_var.get(),
                            "ip_fallback": use_fb,
                            "vpn_pin_ip": (proof.vpn_working_ip if proof.vpn_dead_count > 0 else ""),
                        }
                    )
                    btn_launch.configure(state="normal", style="Primary.TButton")
                    pre_status_var.set(
                        f"VEILIG OM TE STARTEN ({proof.arch or '?'} {proof.firmware or '?'}, "
                        f"vrije ruimte: {proof.root_free_kb / 1024:.1f} MB) — klik op '2. Start Update in PowerShell SSH'."
                    )
                    pre_status_lbl.configure(bg="#dcfce7", fg="#166534", highlightbackground="#86efac")
                else:
                    btn_launch.configure(state="disabled", style="TButton")
                    pre_status_var.set(
                        f"GEBLOKKEERD ({len(blockers)} punt(en)) — los eerst de [FOUT]-regels op voordat je update."
                    )
                    pre_status_lbl.configure(bg="#fee2e2", fg="#991b1b", highlightbackground="#fca5a5")

            def _worker() -> None:
                res = run_toon_ssh_probe(
                    ip,
                    check_internet=require_inet,
                    check_vpn=(mode_var.get() == "upgrade"),
                )
                self._safe_ui(lambda r=res: _apply_precheck(r))

            threading.Thread(target=_worker, name="ToonPreUpdateCheck", daemon=True).start()

        def _stop_local_servers_here() -> None:
            self.stop_services()
            _update_stop_btn_state()
            _invalidate_checks()
            pre_status_var.set("Lokale servers gestopt. Klik opnieuw op '1. Controleer Vereisten'.")

        def _launch_fw_ssh() -> None:
            ip = fw_ip_var.get().strip()
            if not verified_state.get("ok") or verified_state.get("ip") != ip or verified_state.get("mode") != mode_var.get():
                messagebox.showwarning(
                    "Controle vereist",
                    "Voer eerst stap '1. Controleer Vereisten' uit zodat alle veiligheidschecks slagen.",
                    parent=dlg,
                )
                return
            self._ensure_toon_ssh_config_safe(ip)
            remote_cmd = _build_remote_cmd()
            if os.name != "nt":
                messagebox.showinfo(
                    "SSH Firmware Update",
                    f"Voer uit in terminal (wachtwoord: toon):\nssh {TOON_SSH_LEGACY_OPTS} -t root@{ip} \"{remote_cmd}\"",
                    parent=dlg,
                )
                return
            ssh_exe = resolve_ssh_executable()
            if not ssh_exe:
                messagebox.showerror(
                    "SSH-client ontbreekt",
                    "Geen SSH-client ('ssh') gevonden in PATH of Windows System32\\OpenSSH.",
                    parent=dlg,
                )
                return
            safe_ssh = ssh_exe.replace("'", "''")
            try:
                self._launch_windows_powershell_ssh(
                    f"Toon firmware-update via SSH op {ip} (wachtwoord: toon)",
                    f"& '{safe_ssh}' -t -o StrictHostKeyChecking=no -o UserKnownHostsFile=NUL {TOON_SSH_LEGACY_OPTS} root@{ip} \"{remote_cmd}\"",
                )
                self._append_log(f"Firmware-update SSH gestart voor {ip} (mode={mode_var.get()}, pre-checks OK).")
                dlg.destroy()
            except OSError as exc:
                messagebox.showerror("SSH fout", f"Kon PowerShell niet openen: {exc}", parent=dlg)

        def _copy_fw_cmd() -> None:
            ip = fw_ip_var.get().strip() or "<toon-ip>"
            if is_valid_ipv4(ip):
                self._ensure_toon_ssh_config_safe(ip)
            remote_cmd = _build_remote_cmd()
            full_cmd = f'ssh {TOON_SSH_LEGACY_OPTS} -t root@{ip} "{remote_cmd}"'
            self.root.clipboard_clear()
            self.root.clipboard_append(full_cmd)
            self.set_status(f"Firmware-update SSH-commando gekopieerd voor {ip} (wachtwoord: toon).")

        btn_check.configure(command=_run_preupdate_checks)
        fw_ip_entry.bind("<Return>", lambda _e: _run_preupdate_checks())
        btn_stop_local.configure(command=_stop_local_servers_here)
        btn_launch.configure(command=_launch_fw_ssh)
        btn_copy_fw.configure(command=_copy_fw_cmd)
        _update_stop_btn_state()

    def _show_activation_recovery_help(self) -> None:
        detected_arch = (self.toon_runtime.detected_arch if self.toon_runtime else "").strip().lower()
        dlg = tk.Toplevel(self.root)
        if detected_arch == "qb2":
            dlg.title("Toon 1 (qb2) Activatie & Hulp")
        elif detected_arch == "nxt":
            dlg.title("Toon 2 (nxt) Activatie & Recovery Stappen")
        else:
            dlg.title("Toon 1 & 2 Activatie / Recovery Stappen")
        dlg.geometry("720x540")
        dlg.transient(self.root)

        common_top = (
            "1. Al-geactiveerde Toon\n"
            "• Verbind Toon met de test-Wi-Fi (of herstart Toon via Instellingen -> Software -> Herstart).\n"
            "• Ga op de Toon naar: Menu -> Instellingen -> Software.\n"
            "• Komen er wél DNS-queries binnen op feed.hae.int maar géén verkeer op poort 31080?\n"
            "  Haal tijdelijk internet/WAN van je router los of blokkeer TCP/443 en TCP/8883 voor de Toon.\n\n"
            "2. Niet-geactiveerde Toon (Activatiewizard / Installatie Wizard, ook onder 5.49.16)\n"
            "• Gebruik de ingebouwde DNS van deze tool (geen losse Pi-hole die alleen feed.hae.int doorzet): "
            "deze app isoleert automatisch ook vpn.eneco.toon.eu, eneco.bd.toon.eu en AWS IoT.\n"
            "• Eneco heeft officiële activatie voor oudere firmware (< 5.49.16, zoals 4.17.11) afgesloten, maar ons lokale "
            "Service Center (:31080) handelt de activatiewizard volledig offline af.\n"
            "• Verbind de Toon met het test-Wi-Fi en wacht tot de knop 'Activeren' actief wordt (blijft hij grijs? "
            "Klik op 'Windows Firewall Openzetten', haal evt. WAN/internet van de testrouter los of doe op Toon 2 eerst recovery naar 4.9.x).\n"
            "• Tik op Activeren en vul een willekeurige 10-teken activatiecode in (bijv. 1234567890).\n"
            "  Mislukt het de eerste keer? Probeer opnieuw totdat het lege-instellingen scherm verschijnt.\n"
            "• Accepteer de lege instellingen.\n"
            "• Wacht 10 seconden en haal de stroom van de Toon (of herstart).\n"
            "• Na herstart: tik rechtsboven op 'Klaar' / 'Finish' (of kies Installeren -> Welkom -> Klaar / X).\n"
            "• Ga daarna naar Instellingen -> Software om het rooten te starten.\n\n"
        )
        toon1_section = (
            "3. Specifiek voor Toon 1 (qb2)\n"
            "• Wi-Fi: Toon 1 ondersteunt alleen 2.4 GHz (WPA2), géén 5 GHz.\n"
            "• Zit jouw Toon 1 op firmware 5.xx.100 (AWS IoT-testgroep) en pakt hij GetUpgrade niet? "
            "Dan is voor Toon 1 de klassieke ToonRooter-methode (serieel) nodig.\n\n"
        )
        toon2_section = (
            "3. Specifiek voor Toon 2 (nxt) — Recovery naar 4.9.x\n"
            "• Alleen als jouw Toon 2 op firmware 5.xx.100 (of een geblokkeerde 5.x-versie) zit:\n"
            "  1) Houd de resetknop onderaan het Toon 2-scherm ingedrukt terwijl je de Toon herstart.\n"
            "  2) Houd vast tot het recovery-scherm verschijnt, tik op het scherm om recovery te starten.\n"
            "  3) BLIJF de resetknop vasthouden tot de melding verschijnt dat Toon over 3 seconden herstart.\n"
            "  4) Laat daarna pas los — de Toon staat nu op 4.9.x en kan worden geactiveerd & geroot.\n\n"
        )
        common_bottom = (
            "4. Blijft hangen bij ophalen payload / travelrouter (o.a. GL.iNet Opal) / geen contact meer\n"
            "• Gebruik op Tab 1 Payload-poort 80 (kortste injectie) of 31080 als poort 80 wordt geblokkeerd.\n"
            "• Travelrouter (GL.iNet / OpenWrt): zet 'DNS Rebinding Protection' UIT (Network -> DNS), zet 'AP / Client Isolation' UIT, gebruik geen Guest Wi-Fi en haal WAN/internet los.\n"
            "• Maakt de Toon na proberen helemaal geen contact meer? Haal de Toon 10 sec van de stroom, controleer of je Laptop-IP op Tab 1 en in de router-DNS nog gelijk zijn, en klik daarna op Instellingen -> Software.\n\n"
            "5. Na het rooten (SSH)\n"
            "• Gebruikersnaam: root  |  Wachtwoord: toon\n"
        )
        if detected_arch == "qb2":
            help_body = common_top + toon1_section + common_bottom
        elif detected_arch == "nxt":
            help_body = common_top + toon2_section + common_bottom
        else:
            help_body = common_top + toon1_section + toon2_section + common_bottom

        btns = ttk.Frame(dlg, padding=(10, 6, 10, 10))
        btns.pack(fill="x", side="bottom")
        ttk.Button(
            btns,
            text="Kopieer uitleg",
            command=lambda: (
                self.root.clipboard_clear(),
                self.root.clipboard_append(help_body),
                self.set_status("Activatie/recovery uitleg gekopieerd."),
            ),
        ).pack(side="left")
        ttk.Button(btns, text="Sluiten", command=dlg.destroy, style="Primary.TButton").pack(side="right")

        txt = scrolledtext.ScrolledText(
            dlg,
            wrap="word",
            height=12,
            bg="#ffffff",
            fg="#0f172a",
            font=("Segoe UI", 10),
            padx=12,
            pady=10,
        )
        txt.tag_configure("heading", font=("Segoe UI", 10, "bold"), foreground="#1d4ed8")
        for line in help_body.splitlines(keepends=True):
            if line[:2] in ("1.", "2.", "3.", "4.", "5.") and len(line) > 3 and line[2] == " ":
                txt.insert("end", line, "heading")
            else:
                txt.insert("end", line)
        self._make_text_readonly_copyable(txt)
        txt.pack(fill="both", expand=True, padx=10, pady=(10, 4))

    def _show_credits(self) -> None:
        dlg = tk.Toplevel(self.root)
        dlg.title("Credits & Bronnen")
        dlg.geometry("740x560")
        dlg.transient(self.root)

        wrap = ttk.Frame(dlg, padding=14)
        wrap.pack(fill="both", expand=True)

        ttk.Button(wrap, text="Sluiten", command=dlg.destroy, style="Primary.TButton").pack(
            side="bottom", anchor="e", pady=(6, 0)
        )

        ttk.Label(
            wrap,
            text="Toon 1 & 2 Root Assistent is geïnspireerd op en gebruikt componenten/pakketten uit de volgende community-projecten:",
            wraplength=670,
            font=("Segoe UI", 10, "bold"),
        ).pack(anchor="w", pady=(0, 8))

        for title, url in CREDITS_REPOS:
            card = ttk.LabelFrame(wrap, text=title, padding=8)
            card.pack(fill="x", pady=4)
            ttk.Label(card, text=url, style="Card.TLabel", font=("Consolas", 9)).pack(side="left", fill="x", expand=True)
            ttk.Button(
                card,
                text="Kopieer URL",
                command=lambda u=url: (
                    self.root.clipboard_clear(),
                    self.root.clipboard_append(u),
                    self.set_status(f"Gekopieerd: {u}"),
                ),
            ).pack(side="right", padx=(6, 0))
            ttk.Button(card, text="Open", command=lambda u=url: webbrowser.open(u)).pack(side="right")

        ttk.Label(
            wrap,
            text="Root-scripts in toon_root/assets/ (toon_apply_root.sh & tsc_helper.sh); gebundelde pakketten: dropbear (qb2 & nxt), toonstore, freetoon, retoon en cacert.pem.",
            wraplength=690,
            foreground="#475569",
        ).pack(anchor="w", pady=(8, 4))

    def _on_update_button_clicked(self) -> None:
        info = self._latest_update_info
        if info is not None and info.ok and info.update_available:
            self._show_update_dialog(info)
            return
        self._check_for_updates_async(user_initiated=True)

    def _check_for_updates_async(self, *, user_initiated: bool = False) -> None:
        if self._is_closing or self._update_check_busy:
            return
        self._update_check_busy = True
        if user_initiated:
            self.btn_update_check.configure(state="disabled", text="Controleren...")
            self.set_status("Controleren op nieuwere versie op GitHub...")

        def _work() -> UpdateCheckResult:
            return check_for_app_update(current_version=__version__, timeout=4.0)

        def _done(result: UpdateCheckResult) -> None:
            self._update_check_busy = False
            if self._is_closing:
                return
            try:
                if not self.root.winfo_exists():
                    return
            except tk.TclError:
                return

            if result.ok and result.update_available:
                self._latest_update_info = result
                self.btn_update_check.configure(
                    state="normal",
                    text=f"Update v{result.latest_version}!",
                    style="Primary.TButton",
                )
                self._append_log(
                    f"[UPDATE] Nieuwe versie beschikbaar: v{result.latest_version} (huidige: v{result.current_version}). "
                    "Klik rechtsboven op de Update-knop om bij te werken."
                )
                self.set_status(
                    f"Nieuwe update beschikbaar: v{result.latest_version} — klik op 'Nu Upgraden & Herstarten' of rechtsboven op Update."
                )
                if user_initiated or self._auto_prompted_version != result.latest_version:
                    self._auto_prompted_version = result.latest_version
                    self._show_update_dialog(result)
                return

            self.btn_update_check.configure(
                state="normal",
                text=f"v{__version__} • Check Update",
                style="TButton",
            )
            if not user_initiated:
                return

            if result.ok:
                self.set_status(result.message)
                messagebox.showinfo("Geen update nodig", result.message)
            else:
                self.set_status(result.message)
                if messagebox.askyesno(
                    "Updatecontrole mislukt",
                    f"{result.message}\n\nWil je de GitHub Releases-pagina in de browser openen?",
                ):
                    webbrowser.open(result.release_url or RELEASES_PAGE_URL)

        def _runner() -> None:
            res = _work()
            self._safe_ui(lambda r=res: _done(r))

        threading.Thread(target=_runner, name="AppUpdateCheck", daemon=True).start()

    def _restart_current_app(self) -> None:
        app_root = Path(__file__).resolve().parent.parent
        script_path = app_root / "toon_root_windows.py"
        try:
            subprocess.Popen(
                [sys.executable, "-B", str(script_path)],
                cwd=str(app_root),
            )
        except OSError as exc:
            messagebox.showerror(
                "Herstart mislukt",
                f"Update is geïnstalleerd, maar kon app niet automatisch herstarten:\n{exc}\n\nStart handmatig opnieuw op.",
            )
            return
        self._finalize_close()

    def _show_update_dialog(self, result: UpdateCheckResult) -> None:
        if self._update_dialog is not None:
            try:
                if self._update_dialog.winfo_exists():
                    self._update_dialog.lift()
                    self._update_dialog.focus_force()
                    return
            except tk.TclError:
                pass
            self._update_dialog = None

        dlg = tk.Toplevel(self.root)
        self._update_dialog = dlg
        dlg.title(f"Update beschikbaar: v{result.latest_version}")
        dlg.geometry("680x480")
        dlg.transient(self.root)

        def _close_dlg() -> None:
            self._update_dialog = None
            try:
                dlg.destroy()
            except tk.TclError:
                pass

        dlg.protocol("WM_DELETE_WINDOW", _close_dlg)

        wrap = ttk.Frame(dlg, padding=14)
        wrap.pack(fill="both", expand=True)

        date_tag = f" ({result.published_at})" if result.published_at else ""
        ttk.Label(
            wrap,
            text=f"Toon Root Assistent v{result.latest_version}{date_tag} is beschikbaar (huidige: v{result.current_version}).",
            font=("Segoe UI", 10, "bold"),
            wraplength=630,
        ).pack(anchor="w", pady=(0, 8))

        notes_box = scrolledtext.ScrolledText(
            wrap,
            wrap="word",
            height=14,
            bg="#f8fafc",
            fg="#0f172a",
            font=("Segoe UI", 9),
            padx=8,
            pady=8,
        )
        notes_box.insert("1.0", result.notes or "Bekijk de wijzigingen op GitHub Releases.")
        self._make_text_readonly_copyable(notes_box)
        notes_box.pack(fill="both", expand=True, pady=(0, 8))

        upg_status_var = tk.StringVar(
            value="Klik op 'Nu Upgraden & Herstarten' om automatisch bij te werken."
        )
        ttk.Label(wrap, textvariable=upg_status_var, foreground="#1e3a8a", wraplength=630).pack(
            anchor="w", pady=(0, 8)
        )

        btn_row = ttk.Frame(wrap)
        btn_row.pack(fill="x")

        btn_browser = ttk.Button(
            btn_row,
            text="Open GitHub Releases",
            command=lambda: webbrowser.open(result.release_url or RELEASES_PAGE_URL),
        )
        btn_browser.pack(side="left")

        btn_close = ttk.Button(btn_row, text="Later", command=_close_dlg)
        btn_close.pack(side="right")

        btn_upgrade = ttk.Button(btn_row, text="Nu Upgraden & Herstarten", style="Primary.TButton")
        btn_upgrade.pack(side="right", padx=(0, 8))

        def _do_upgrade() -> None:
            if (self.dns_server and self.dns_server.is_running) or (
                self.toon_runtime and self.toon_runtime.is_running
            ):
                if not messagebox.askyesno(
                    "Servers actief",
                    "Lokale servers draaien nog. De upgrade stopt eerst DNS / Service Center.\n\nDoorgaan?",
                    parent=dlg,
                ):
                    return
                self.stop_services()

            btn_upgrade.configure(state="disabled")
            btn_close.configure(state="disabled")
            upg_status_var.set("Bezig met downloaden en bijwerken van bestanden...")
            app_root = Path(__file__).resolve().parent.parent

            def _worker() -> tuple[bool, str]:
                return perform_app_upgrade(app_root, result.zip_url, expected_tag=result.latest_version)

            def _after(ok: bool, msg: str) -> None:
                if self._is_closing or not dlg.winfo_exists():
                    return
                if ok:
                    self._append_log(f"[UPDATE] {msg}")
                    upg_status_var.set(msg)
                    messagebox.showinfo(
                        "Update geïnstalleerd",
                        f"{msg}\n\nDe applicatie wordt nu opnieuw gestart.",
                        parent=dlg,
                    )
                    dlg.destroy()
                    self._restart_current_app()
                else:
                    btn_upgrade.configure(state="normal")
                    btn_close.configure(state="normal")
                    upg_status_var.set(f"Mislukt: {msg}")
                    self._append_log(f"[UPDATE FOUT] {msg}")
                    messagebox.showerror("Upgrade mislukt", msg, parent=dlg)

            def _runner() -> None:
                ok_u, msg_u = _worker()
                self._safe_ui(lambda o=ok_u, m=msg_u: _after(o, m))

            threading.Thread(target=_runner, name="AppUpgradeInstall", daemon=True).start()

        btn_upgrade.configure(command=_do_upgrade)

    def _selected_console_id(self) -> str | None:
        if self.conn_mode_var.get() != "cloud":
            return None
        return self._console_map.get(self.unifi_console_var.get().strip())

    def _get_unifi_client(self, *, console_id: str | None = None) -> UniFiClient:
        is_cloud = self.conn_mode_var.get() == "cloud"
        url = CLOUD_API_BASE_URL if is_cloud else self.unifi_url_var.get().strip()
        key = self.unifi_key_var.get().strip()
        if not url or not key:
            raise ValueError("Vul zowel de Console/API URL als de X-API-Key in.")
        verify_ssl = True if is_cloud else (not self.unifi_ignore_ssl_var.get())
        cid = console_id if console_id is not None else self._selected_console_id()
        return UniFiClient(url, key, verify_ssl=verify_ssl, console_id=cid)

    def _set_unifi_busy(self, busy: bool) -> None:
        self._unifi_busy = busy
        self.btn_unifi_sites.configure(state="disabled" if busy else "normal")
        if busy:
            for widget, _ in self._step2b_widgets:
                widget.configure(state="disabled")
        else:
            self._set_step2b_unlocked(self._unifi_verified)

    def _run_unifi_bg(
        self,
        busy_label: str,
        worker_fn: Callable[[], object],
        on_success: Callable[[object], None],
        on_error: Callable[[Exception], None] | None = None,
    ) -> None:
        if self._unifi_busy:
            return
        self._set_unifi_busy(True)
        self.set_status(busy_label)

        def _runner() -> None:
            try:
                result = worker_fn()
            except Exception as exc:
                self._safe_ui(lambda err=exc: self._finish_unifi_error(err, on_error))
                return
            self._safe_ui(lambda res=result: self._finish_unifi_success(res, on_success))

        threading.Thread(target=_runner, name="UniFiAPIWorker", daemon=True).start()

    def _finish_unifi_success(self, result: object, on_success: Callable[[object], None]) -> None:
        self._set_unifi_busy(False)
        on_success(result)
        if self._pending_close_cleanup and not self._is_closing:
            self._pending_close_cleanup = False
            self._on_close()

    def _finish_unifi_error(
        self, exc: Exception, on_error: Callable[[Exception], None] | None
    ) -> None:
        self._set_unifi_busy(False)
        self._set_step_state("unifi", "error")
        self.set_status(f"UniFi-fout: {exc}")
        self._append_log(f"UniFi fout: {exc}")
        if on_error is not None:
            on_error(exc)
        else:
            messagebox.showerror("UniFi Fout", str(exc))
        if self._pending_close_cleanup and not self._is_closing:
            self._pending_close_cleanup = False
            self._on_close()

    def _unifi_connect_and_verify(self) -> None:
        is_cloud = self.conn_mode_var.get() == "cloud"
        try:
            client = self._get_unifi_client(console_id="")
        except ValueError as exc:
            messagebox.showerror("Invoerfout", str(exc))
            return

        preferred_site = self.unifi_site_var.get().strip()
        preferred_console_id = self._selected_console_id()
        try:
            vlan_id = parse_port(self.vlan_id_var.get(), 1, 4094)
        except ValueError:
            vlan_id = 99
        vlan_name = self.vlan_name_var.get().strip()
        ssid_name = self.ssid_var.get().strip()

        def _work() -> dict[str, object]:
            try:
                consoles: list[dict] = []
                console_map: dict[str, str] = {}
                selected_cid: str | None = None

                if is_cloud:
                    consoles = client.list_consoles()
                    for host in consoles:
                        cid, label = format_console_label(host)
                        if cid:
                            console_map[label] = cid
                    all_cids = list(console_map.values())
                    if preferred_console_id and preferred_console_id in all_cids:
                        selected_cid = preferred_console_id
                    elif all_cids:
                        # Kies bij voorkeur een console met status 'connected'
                        connected = [
                            str(h.get("id") or "").strip()
                            for h in consoles
                            if str((h.get("reportedState") or {}).get("state") or "").lower() == "connected"
                        ]
                        selected_cid = connected[0] if connected else all_cids[0]
                    client.console_id = selected_cid

                if is_cloud and not selected_cid:
                    return {
                        "consoles": consoles,
                        "console_map": console_map,
                        "selected_cid": None,
                        "sites": [],
                        "site_ids": [],
                        "target_site": "",
                        "wifi_list": [],
                        "conflicts": [],
                    }

                sites = client.list_sites()
                site_ids = [sid for s in sites if (sid := extract_resource_id(s))]
                target_site = preferred_site if preferred_site in site_ids else (site_ids[0] if site_ids else "")
                conflicts: list[str] = []
                wifi_list: list[dict] = []
                if target_site:
                    wifi_list = client.list_wifi_broadcasts(target_site)
                    conflicts = client.find_conflicts(
                        target_site,
                        vlan_id=vlan_id,
                        vlan_name=vlan_name,
                        ssid_name=ssid_name,
                    )
                return {
                    "consoles": consoles,
                    "console_map": console_map,
                    "selected_cid": selected_cid,
                    "sites": sites,
                    "site_ids": site_ids,
                    "target_site": target_site,
                    "wifi_list": wifi_list,
                    "conflicts": conflicts,
                }
            finally:
                client.close()

        def _done(res_obj: object) -> None:
            res = res_obj if isinstance(res_obj, dict) else {}
            consoles = res.get("consoles") if isinstance(res.get("consoles"), list) else []
            console_map = res.get("console_map") if isinstance(res.get("console_map"), dict) else {}
            selected_cid = res.get("selected_cid")
            sites = res.get("sites") if isinstance(res.get("sites"), list) else []
            site_ids = res.get("site_ids") if isinstance(res.get("site_ids"), list) else []
            target_site = str(res.get("target_site") or "")
            wifi_list = res.get("wifi_list") if isinstance(res.get("wifi_list"), list) else []
            conflicts = res.get("conflicts") if isinstance(res.get("conflicts"), list) else []

            if is_cloud:
                self._console_map = {str(k): str(v) for k, v in console_map.items()}
                c_labels = list(self._console_map.keys())
                self.console_combo["values"] = c_labels or ["[Geen consoles gevonden]"]
                if not consoles or not selected_cid:
                    self._set_step2b_unlocked(False)
                    self.unifi_conn_label.configure(
                        text="Status: Verbonden met UniFi Cloud, maar geen beheerde consoles gevonden.",
                        fg="#b71c1c",
                    )
                    self._set_step_state("unifi", "error")
                    messagebox.showinfo("UniFi Cloud", "Geen beheerde consoles gevonden onder deze API-key.")
                    return
                for lbl, cid in self._console_map.items():
                    if cid == selected_cid:
                        self.unifi_console_var.set(lbl)
                        break
            else:
                self._console_map = {}
                self.console_combo["values"] = ["[Lokale Console (direct)]"]
                self.unifi_console_var.set("[Lokale Console (direct)]")

            self._sites_cache = sites
            if not sites or not site_ids:
                self._set_step2b_unlocked(False)
                self.unifi_conn_label.configure(
                    text="Status: Verbonden, maar geen bruikbare UniFi-sites gevonden.",
                    fg="#b71c1c",
                )
                self._set_step_state("unifi", "error")
                messagebox.showinfo("UniFi Sites", "Geen sites gevonden op deze console.")
                return

            self.site_combo["values"] = site_ids
            if target_site:
                self.unifi_site_var.set(target_site)

            self._populate_existing_wifi_dropdown(wifi_list)

            if self.auto_save_key_var.get():
                if not self.profile_var.get().strip():
                    site_name = str(sites[0].get("name") or "").strip() if sites else ""
                    self.profile_var.set("UniFi Cloud" if is_cloud else (site_name or "Standaard"))
                self._save_current_profile(silent=True)

            self._set_step2b_unlocked(True)
            self._set_step_state("unifi", "active")
            wifi_count = len(self._existing_wifi_map)
            console_info = f"{len(consoles)} console(s), " if is_cloud else ""
            self.unifi_conn_label.configure(
                text=f"Status: Verbonden ({console_info}{len(sites)} site(s), {wifi_count} bestaande Wi-Fi('s)) — Stap 2B ontgrendeld.",
                fg="#1b5e20",
            )
            summary = "\n".join(
                f"- {s.get('name', 'site')} (id: {extract_resource_id(s)})" for s in sites
            )
            self._append_log(
                ("UniFi Cloud Connector" if is_cloud else "UniFi-router lokaal")
                + " verbonden & gecontroleerd:\n"
                + summary
            )
            self.set_status("UniFi verbonden — Stap 2B ontgrendeld.")

            if conflicts:
                conflict_msg = " ; ".join(str(c) for c in conflicts)
                self.unifi_feedback_var.set(
                    f"Let op: Er bestaan al test-resources ({conflict_msg}). "
                    "Klik op 'Opruimen', kies een ander VLAN/SSID, of selecteer een bestaand Wi-Fi hierboven."
                )
                self._append_log(f"Bestaande UniFi-configuratie gevonden: {conflict_msg}")
            else:
                self.unifi_feedback_var.set(
                    f"Verbinding OK ({len(wifi_list)} bestaande Wi-Fi's geladen). Kies '[Nieuwe test-Wi-Fi aanmaken]' of selecteer een bestaand Wi-Fi."
                )

        def _err(_exc: Exception) -> None:
            self._set_step2b_unlocked(False)
            self.unifi_conn_label.configure(
                text="Status: Verbinding of API-check mislukt (zie melding/logs).",
                fg="#b71c1c",
            )

        self._set_step_state("unifi", "active")
        self._run_unifi_bg("Verbinden & consoles/sites ophalen...", _work, _done, on_error=_err)

    def _on_console_selected(self, _event: object = None) -> None:
        if not self._unifi_verified or self._unifi_busy or self.conn_mode_var.get() != "cloud":
            return
        try:
            client = self._get_unifi_client()
        except ValueError as exc:
            messagebox.showerror("Invoerfout", str(exc))
            return
        if not client.console_id:
            client.close()
            return

        def _work() -> dict[str, object]:
            try:
                sites = client.list_sites()
                site_ids = [sid for s in sites if (sid := extract_resource_id(s))]
                target_site = site_ids[0] if site_ids else ""
                wifi_list = client.list_wifi_broadcasts(target_site) if target_site else []
                return {"sites": sites, "site_ids": site_ids, "target_site": target_site, "wifi_list": wifi_list}
            finally:
                client.close()

        def _done(res_obj: object) -> None:
            res = res_obj if isinstance(res_obj, dict) else {}
            sites = res.get("sites") if isinstance(res.get("sites"), list) else []
            site_ids = res.get("site_ids") if isinstance(res.get("site_ids"), list) else []
            target_site = str(res.get("target_site") or "")
            wifi_list = res.get("wifi_list") if isinstance(res.get("wifi_list"), list) else []
            self._sites_cache = sites
            self.site_combo["values"] = site_ids
            self.unifi_site_var.set(target_site)
            self._populate_existing_wifi_dropdown(wifi_list)
            self._append_log(
                f"Console gewisseld -> {len(site_ids)} site(s), {len(self._existing_wifi_map)} Wi-Fi('s) geladen."
            )
            self.set_status(f"Console geladen ({len(site_ids)} site(s), {len(self._existing_wifi_map)} Wi-Fi's).")

        self._run_unifi_bg("Sites en Wi-Fi's ophalen van gekozen console...", _work, _done)

    def _on_site_selected(self, _event: object = None) -> None:
        if self._unifi_verified and not self._unifi_busy:
            self._refresh_existing_wifis()

    def _refresh_existing_wifis(self) -> None:
        if not self._unifi_verified:
            return
        try:
            client = self._get_unifi_client()
            site_id = self.unifi_site_var.get().strip()
            if not site_id:
                raise ValueError("Kies eerst een Site ID.")
        except ValueError as exc:
            messagebox.showerror("Invoerfout", str(exc))
            return

        def _work() -> list[dict]:
            try:
                return client.list_wifi_broadcasts(site_id)
            finally:
                client.close()

        def _done(res_obj: object) -> None:
            wifi_list = res_obj if isinstance(res_obj, list) else []
            self._populate_existing_wifi_dropdown(wifi_list)
            cnt = len(self._existing_wifi_map)
            self._append_log(f"Wi-Fi-lijst ververst voor site {site_id}: {cnt} netwerk(en) gevonden.")
            self.set_status(f"{cnt} bestaande Wi-Fi('s) opgehaald voor site {site_id}.")

        self._run_unifi_bg("Bestaande Wi-Fi's ophalen van UniFi...", _work, _done)

    def _populate_existing_wifi_dropdown(self, wifi_list: list[dict]) -> None:
        self._existing_wifi_map = {}
        options = ["[Nieuwe test-Wi-Fi aanmaken]"]
        for wf in wifi_list:
            if not isinstance(wf, dict):
                continue
            wid = extract_resource_id(wf)
            wname = str(wf.get("name") or wf.get("ssid") or "").strip()
            if not wid or not wname:
                continue
            status_txt = "aan" if wf.get("enabled", True) else "uit"
            label = f"{wname} ({status_txt}, id: {wid[:8]}...)"
            self._existing_wifi_map[label] = wf
            options.append(label)
        self.existing_wifi_combo["values"] = options
        if self.existing_wifi_var.get() not in options:
            self.existing_wifi_var.set(options[0])
        self._on_existing_wifi_selected()

    # Alias voor eventuele directe calls
    _unifi_list_sites = _unifi_connect_and_verify

    def _unifi_provision(self) -> None:
        if not self._unifi_verified:
            messagebox.showwarning(
                "Eerst verbinden",
                "Klik eerst in Stap 2A op '1. Verbind & Haal Consoles/Sites Op'.",
            )
            return

        if self.created_network_id or self.created_wifi_id or self.modified_wifi_snapshot:
            proceed_dup = messagebox.askyesno(
                "Al actieve test-omgeving",
                "Er staat in deze sessie al een tijdelijk test-VLAN / Wi-Fi open op UniFi.\n\n"
                "Gebruik bij voorkeur eerst 'Opruimen' voordat je opnieuw aanmaakt (anders raak je de tracking van de vorige kwijt).\n\n"
                "Toch doorgaan zonder eerst op te ruimen?",
            )
            if not proceed_dup:
                return

        selected_existing = self._existing_wifi_map.get(self.existing_wifi_var.get().strip())
        target_wifi_id = extract_resource_id(selected_existing) if selected_existing else None

        try:
            client = self._get_unifi_client()
            site_id = self.unifi_site_var.get().strip()
            vlan_id = parse_port(self.vlan_id_var.get(), 1, 4094)
            net_name = self.vlan_name_var.get().strip()
            subnet = self.subnet_var.get().strip()
            dns_ip = self.vlan_dns_var.get().strip()
            ssid = self.ssid_var.get().strip()
            psk = self.psk_var.get().strip()
            if not site_id:
                raise ValueError("Kies eerst een Site ID in Stap 2B.")
            if not net_name:
                raise ValueError("Vul een tijdelijke VLAN-naam in.")
            if not target_wifi_id:
                if not ssid:
                    raise ValueError("Vul een Wi-Fi SSID in.")
                if len(psk) < 8:
                    raise ValueError("Wi-Fi wachtwoord moet minimaal 8 tekens lang zijn.")
            elif psk and len(psk) < 8:
                raise ValueError("Als je een nieuw Wi-Fi wachtwoord invult, moet dit minimaal 8 tekens lang zijn (of laat leeg).")
            validate_subnet_cidr(subnet)
            if not is_valid_ipv4(dns_ip):
                raise ValueError("Vul een geldig DHCP DNS-IP (IPv4) in voor de Toon.")
        except ValueError as exc:
            messagebox.showerror("Invoerfout", str(exc))
            return

        passphrase_arg: str | None = psk if (not target_wifi_id or psk) else None

        if target_wifi_id:
            orig_name = str(selected_existing.get("name") or selected_existing.get("ssid") or "") if selected_existing else ""
            pw_note = (
                "• Het krijgt tijdelijk het ingevulde wachtwoord."
                if passphrase_arg is not None
                else "• Wachtwoord is leeg gelaten: we proberen het bestaande wachtwoord te behouden."
            )
            confirm_mod = messagebox.askyesno(
                "Bestaande Wi-Fi tijdelijk aanpassen",
                f"Je hebt ervoor gekozen om het bestaande Wi-Fi '{orig_name}' aan te passen.\n\n"
                f"• Het netwerk wordt gekoppeld aan het nieuwe test-VLAN ({vlan_id} / {subnet}).\n"
                f"{pw_note}\n"
                "• Bij 'Opruimen' wordt het test-VLAN verwijderd en wordt deze Wi-Fi hersteld (niet verwijderd).\n\n"
                "Doorgaan?",
            )
            if not confirm_mod:
                client.close()
                return

        if not is_ip_in_subnet(dns_ip, subnet):
            proceed = messagebox.askyesno(
                "Let op: DNS-IP buiten test-VLAN",
                f"Het ingestelde DHCP DNS-IP ({dns_ip}) valt buiten subnet {subnet}.\n\n"
                "Gebruik bij voorkeur een vast IP binnen het test-VLAN (zoals .10) waarop je laptop straks bereikbaar is.\n\n"
                f"Toch doorgaan met DNS = {dns_ip}?",
            )
            if not proceed:
                client.close()
                return

        freqs = (2.4,) if self.wifi_band_var.get() == "2.4" else (2.4, 5.0)

        def _work() -> dict[str, object]:
            created_net_id: str | None = None
            try:
                conflicts = client.find_conflicts(
                    site_id,
                    vlan_id=vlan_id,
                    vlan_name=net_name,
                    ssid_name=ssid,
                    ignore_wifi_id=target_wifi_id,
                )
                if conflicts:
                    raise ValueError(
                        "Kan test-omgeving niet aanmaken vanwege bestaande configuratie op UniFi:\n- "
                        + "\n- ".join(conflicts)
                        + "\n\nGebruik eerst 'Opruimen' of kies een andere VLAN ID / naam."
                    )

                snapshot: dict | None = None
                if target_wifi_id:
                    snapshot = client.get_wifi_broadcast(site_id, target_wifi_id)

                net_res = client.create_vlan_network(site_id, net_name, vlan_id, subnet, dns_ip)
                created_net_id = extract_resource_id(net_res)

                try:
                    if target_wifi_id:
                        wifi_res = client.update_wifi_broadcast(
                            site_id,
                            target_wifi_id,
                            ssid,
                            passphrase=passphrase_arg,
                            network_id=created_net_id,
                            frequencies_ghz=freqs,
                            base_config=snapshot,
                            enabled=True,
                        )
                    else:
                        wifi_res = client.create_wifi_broadcast(
                            site_id,
                            ssid,
                            psk,
                            network_id=created_net_id,
                            frequencies_ghz=freqs,
                        )
                except Exception as wifi_exc:
                    rolled_back = False
                    rollback_err: str | None = None
                    if created_net_id:
                        try:
                            client.delete_network(site_id, created_net_id)
                            rolled_back = True
                        except Exception as rb_exc:
                            rollback_err = str(rb_exc)
                    return {
                        "net_id": None if rolled_back else created_net_id,
                        "wifi_id": None,
                        "modified_snapshot": None,
                        "partial_error": str(wifi_exc),
                        "rolled_back": rolled_back,
                        "rollback_err": rollback_err,
                    }

                wifi_id = None if target_wifi_id else extract_resource_id(wifi_res)
                mod_snap = (target_wifi_id, snapshot or {}) if target_wifi_id else None
                return {
                    "net_id": created_net_id,
                    "wifi_id": wifi_id,
                    "modified_snapshot": mod_snap,
                    "partial_error": None,
                }
            finally:
                client.close()

        def _done(res_obj: object) -> None:
            res = res_obj if isinstance(res_obj, dict) else {}
            net_id = res.get("net_id")
            wifi_id = res.get("wifi_id")
            mod_snap = res.get("modified_snapshot")
            partial_err = res.get("partial_error")

            if isinstance(net_id, str) and net_id:
                self.created_network_id = net_id
                self._append_log(f"UniFi VLAN aangemaakt: {net_name} (VLAN {vlan_id}, id={net_id})")
            self._refresh_cleanup_status()

            if partial_err:
                rolled_back = bool(res.get("rolled_back"))
                rollback_err = res.get("rollback_err")
                self._set_step_state("unifi", "error")
                if rolled_back:
                    self._append_log(
                        f"UniFi Wi-Fi instellen mislukt ({partial_err}) — test-VLAN '{net_name}' automatisch teruggedraaid (rollback)."
                    )
                    self.set_status("Wi-Fi instellen mislukt — test-VLAN automatisch teruggedraaid.")
                    messagebox.showerror(
                        "Aanmaken mislukt (teruggedraaid)",
                        f"Het instellen van Wi-Fi '{ssid}' mislukte:\n\n{partial_err}\n\n"
                        f"Het net aangemaakte test-VLAN '{net_name}' is direct automatisch verwijderd (rollback).",
                    )
                else:
                    rb_note = f"\n\nAutomatisch terugdraaien van VLAN mislukte ook: {rollback_err}" if rollback_err else ""
                    self._append_log(f"UniFi Wi-Fi instellen mislukt (VLAN blijft bewaard voor opruimen): {partial_err}")
                    self.set_status("VLAN aangemaakt, maar Wi-Fi instellen mislukt.")
                    messagebox.showerror(
                        "Gedeeltelijk mislukt",
                        f"Het VLAN '{net_name}' (id={net_id}) is aangemaakt, maar de Wi-Fi '{ssid}' mislukte:\n\n"
                        f"{partial_err}{rb_note}\n\nGebruik 'Opruimen' om het test-VLAN te verwijderen.",
                    )
                return

            if isinstance(wifi_id, str) and wifi_id:
                self.created_wifi_id = wifi_id
                self.modified_wifi_snapshot = None
                self._append_log(f"UniFi Wi-Fi SSID aangemaakt: {ssid} (id={wifi_id})")
            elif isinstance(mod_snap, tuple):
                self.created_wifi_id = None
                self.modified_wifi_snapshot = mod_snap
                self._append_log(f"UniFi bestaande Wi-Fi aangepast: {ssid} (id={mod_snap[0]})")

            self._refresh_cleanup_status()
            self._set_step_state("unifi", "done")
            self._set_step_state("cleanup", "pending")
            self.unifi_feedback_var.set(
                f"Klaar! VLAN {vlan_id} ({net_name}) + Wi-Fi '{ssid}' zijn actief. "
                f"Verbind je laptop met '{ssid}' (stel eventueel vast IP {dns_ip} in) en ga naar Tab 1 'Ververs IP's'."
            )
            self.set_status(f"UniFi VLAN {vlan_id} en Wi-Fi '{ssid}' gereed.")
            messagebox.showinfo(
                "UniFi Gereed",
                f"VLAN {vlan_id} ({net_name}) en Wi-Fi '{ssid}' zijn ingesteld.\n\n"
                "Volgende stappen:\n"
                f"1. Verbind deze laptop met Wi-Fi '{ssid}'.\n"
                f"2. Klik op Tab 1 'Ververs IP's'. Krijgt je laptop via DHCP een ander IP dan {dns_ip} (bijv. .20)? "
                "Klik dan op Tab 1 simpelweg op 'Sync UniFi VLAN DNS -> Laptop-IP' (geen vast IP nodig!).\n"
                "3. Ga daarna naar Tab 3 ('Start DNS + 31080/Payload').\n"
                "4. Vergeet na het rooten niet 'Opruimen' te draaien!",
            )

        self._set_step_state("unifi", "active")
        self._run_unifi_bg("UniFi VLAN en Wi-Fi configureren...", _work, _done)

    def _unifi_cleanup(self, on_complete: Callable[[], None] | None = None) -> None:
        try:
            client = self._get_unifi_client()
            site_id = self.unifi_site_var.get().strip()
            if not site_id:
                raise ValueError("Vul eerst een Site ID in (klik eerst op '1. Verbind & Haal Consoles/Sites Op').")
        except ValueError as exc:
            messagebox.showerror("Invoerfout", str(exc))
            return

        ssid_name = self.ssid_var.get().strip()
        vlan_name = self.vlan_name_var.get().strip()
        wifi_id = self.created_wifi_id
        net_id = self.created_network_id
        restore_snap = self.modified_wifi_snapshot

        if restore_snap is not None:
            orig_name = str(restore_snap[1].get("name") or ssid_name)
            confirm = messagebox.askyesno(
                "Bevestig opruimen & herstellen",
                f"Bestaande Wi-Fi '{orig_name}' terugzetten naar het oorspronkelijke netwerk "
                f"en tijdelijk test-VLAN '{vlan_name}' verwijderen?",
            )
            if not confirm:
                client.close()
                return
        elif not wifi_id and not net_id:
            confirm = messagebox.askyesno(
                "Opruimen op naam",
                "Er zijn in deze sessie geen opgeslagen ID's bekend.\n"
                f"Wil je op de UniFi-router zoeken naar Wi-Fi '{ssid_name}' en netwerk '{vlan_name}' en deze verwijderen?",
            )
            if not confirm:
                client.close()
                return
        else:
            confirm = messagebox.askyesno(
                "Bevestig opruimen",
                f"Test Wi-Fi '{ssid_name}' en test-VLAN '{vlan_name}' verwijderen van UniFi?",
            )
            if not confirm:
                client.close()
                return

        def _work() -> dict[str, list[str]]:
            try:
                return client.cleanup_test_resources(
                    site_id,
                    wifi_id=wifi_id,
                    network_id=net_id,
                    ssid_name=ssid_name,
                    vlan_name=vlan_name,
                    restore_wifi=restore_snap,
                )
            finally:
                client.close()

        def _done(removed_obj: object) -> None:
            removed = removed_obj if isinstance(removed_obj, dict) else {}
            w_ids = removed.get("wifi_ids", [])
            rw_ids = removed.get("restored_wifi_ids", [])
            n_ids = removed.get("network_ids", [])
            errs = [str(e) for e in (removed.get("errors") or [])]
            rem_wifi = bool(removed.get("remaining_wifi"))
            rem_net = bool(removed.get("remaining_network"))

            if not rem_wifi:
                self.created_wifi_id = None
                self.modified_wifi_snapshot = None
            if not rem_net:
                self.created_network_id = None

            self._refresh_cleanup_status()
            self._append_log(f"UniFi opgeruimd: herstelde Wi-Fi={rw_ids}, verwijderde Wi-Fi={w_ids}, Netwerken={n_ids}")
            if errs:
                for err in errs:
                    self._append_log(f"[UniFi Cleanup Waarschuwing] {err}")
                self._set_step_state("cleanup", "error")
                self.set_status("Opruimen gedeeltelijk mislukt — bekijk melding.")
                self.unifi_feedback_var.set("Let op: niet alle UniFi test-resources konden worden opgeruimd.")
                if on_complete is None:
                    messagebox.showwarning(
                        "Gedeeltelijk opgeruimd",
                        f"Herstelde Wi-Fi: {rw_ids or 'geen'}\n"
                        f"Verwijderde Wi-Fi: {w_ids or 'geen'}\n"
                        f"Verwijderde Netwerken: {n_ids or 'geen'}\n\n"
                        "Meldingen:\n- " + "\n- ".join(errs),
                    )
            elif w_ids or rw_ids or n_ids:
                self._set_step_state("unifi", "pending")
                self._set_step_state("cleanup", "done")
                self.set_status("Test VLAN opgeruimd / Wi-Fi hersteld op UniFi.")
                self.unifi_feedback_var.set("Test-resources succesvol opgeruimd op UniFi.")
                if on_complete is None:
                    messagebox.showinfo(
                        "Opgeruimd",
                        f"Resultaat op UniFi:\n- Herstelde Wi-Fi ID's: {rw_ids or 'geen'}\n"
                        f"- Verwijderde Wi-Fi ID's: {w_ids or 'geen'}\n- Verwijderde Netwerk ID's: {n_ids or 'geen'}",
                    )
            else:
                self._set_step_state("unifi", "pending")
                self.set_status("Geen overeenkomende test-resources gevonden om op te ruimen.")
                if on_complete is None:
                    messagebox.showinfo("Niets gevonden", "Geen overeenkomende test-VLAN of Wi-Fi gevonden.")

            if on_complete is not None:
                on_complete()

        self._run_unifi_bg("Test-VLAN opruimen op UniFi...", _work, _done)

    def _finish_and_cleanup(self) -> None:
        self.stop_services()
        if self.created_network_id or self.created_wifi_id or self.modified_wifi_snapshot or self._unifi_verified:
            self._unifi_cleanup()
        else:
            self.set_status("Servers gestopt (geen actieve UniFi test-resources bekend).")
            messagebox.showinfo(
                "Afgerond",
                "Alle lokale servers zijn gestopt.\n"
                "Als je eerder een test-VLAN op je UniFi-router hebt aangemaakt, verbind dan op Tab 2 en klik op 'Opruimen'.",
            )

    def _on_runtime_event(self, event_name: str, detail: str) -> None:
        def _update() -> None:
            if event_name == "token_requested":
                self._stage_state["sc"] = True
                self._set_live_check(
                    "service_center",
                    True,
                    f"2. Service Center actief — token aangevraagd door {detail}",
                )
                if not self._stage_state["upgrade"]:
                    self._set_step_state("toon_contact", "active")
                if not self._stage_state["upgrade"] and not self._stage_state["activation_done"]:
                    self._clear_live_alert()
                    self._schedule_stage_watchdog("upgrade", delay_ms=25000)
            elif event_name in ("activation_info", "register_quby", "boxtalk"):
                self._stage_state["sc"] = True
                if event_name in ("activation_info", "register_quby"):
                    self._stage_state["activation"] = True
                self._set_live_check(
                    "service_center",
                    True,
                    f"2. Service Center actief — Boxtalk/activatie ({detail})",
                )
                if not self._stage_state["upgrade"]:
                    self._set_step_state("toon_contact", "active")
                if event_name == "register_quby" and not self._stage_state["upgrade"]:
                    self._stage_state["activation_done"] = True
                    self._show_live_alert(
                        "Activatie geaccepteerd! Rond nu op de Toon af:\n"
                        "1) Accepteer lege instellingen -> wacht 10 sec -> herstart Toon (stroom eraf/erop).\n"
                        "2) Tik na herstart op 'Klaar'/'Finish' en ga naar Instellingen → Software.",
                        level="info",
                        actions=("recovery",),
                    )
                    self._cancel_payload_watchdog()
                elif not self._stage_state["upgrade"] and not self._stage_state["activation_done"]:
                    self._clear_live_alert()
                    self._schedule_stage_watchdog("upgrade", delay_ms=25000)
            elif event_name == "upgrade_sent":
                self._stage_state["sc"] = True
                self._stage_state["upgrade"] = True
                rt = self.toon_runtime
                fw_label = ""
                if rt is not None and (rt.detected_arch or rt.detected_ver):
                    fw_label = f", {' '.join(p for p in (rt.detected_arch, rt.detected_ver) if p)}"
                self._set_live_check(
                    "upgrade",
                    True,
                    f"3. GetUpgrade injectie verstuurd ({detail}{fw_label})",
                )
                self._set_step_state("toon_contact", "done")
                if not self._stage_state["payload"]:
                    self._set_live_check("payload", False, "4. Payload opgehaald door Toon")
                    self._set_step_state("payload", "active")
                self._clear_live_alert()
                self._schedule_payload_watchdog()
            elif event_name == "firmware_warning":
                arch_v, _, ver_v = detail.partition("|")
                fw_desc = f"{arch_v} {ver_v}".strip() if arch_v else detail
                self._show_live_alert(
                    f"GetUpgrade verstuurd (gedetecteerde firmware: {fw_desc}). "
                    "Even wachten of de Toon de payload alsnog ophaalt (op 5.xx.100 kan hiervoor recovery nodig zijn).",
                    level="info",
                    actions=("recovery",) if arch_v.lower() != "qb2" else (),
                )
                self.set_status(
                    f"GetUpgrade verstuurd ({fw_desc}) — wacht tot Toon payload ophaalt..."
                )
            elif event_name == "payload_delivered":
                if self._stage_state["payload_done"]:
                    self._append_log(
                        f"Payload opnieuw opgevraagd door Toon ({detail}), al geverifieerd in deze sessie — overgeslagen."
                    )
                    return
                self._stage_state["payload"] = True
                self._cancel_payload_watchdog()
                self._clear_live_alert()
                self._detected_toon_ip = detail
                self._set_live_check(
                    "payload",
                    True,
                    f"4. Bootstrap-script opgehaald door Toon ({detail})",
                )
                self.toon_ssh_var.set(f"Toon IP: {detail}  |  SSH na verificatie: ssh root@{detail} (wachtwoord: toon)")
                self.btn_copy_ssh.configure(state="normal")
                self.btn_open_ssh.configure(state="normal")
                self._set_step_state("payload", "active")
                self._start_toon_log_polling(detail)
            elif event_name == "asset_delivered":
                if not self._stage_state["payload_done"]:
                    self._set_step_state("payload", "active")
                self.set_status(f"Toon haalt bestand op: {detail}")

        self._safe_ui(_update)

    @staticmethod
    def _collect_proof_gaps(proof: ToonRootProof) -> list[str]:
        gaps: list[str] = []
        if not proof.dropbear_running:
            gaps.append("Dropbear niet actief")
        if not proof.tsc_installed:
            gaps.append("/usr/bin/tsc ontbreekt")
        if not proof.activated_persisted:
            gaps.append("activated=1 niet gevonden")
        return gaps

    def _apply_live_root_verification(
        self,
        toon_ip: str,
        proof: ToonRootProof,
        log_warns: list[str],
        *,
        timed_out: bool = False,
        saw_log: bool = True,
    ) -> None:
        _, lines, _ = self._format_root_proof_report(proof)
        for ln in lines:
            self._append_log(f"[ROOT BEWIJS] {ln}")

        if not proof.root_login_ok:
            self._set_step_state("payload", "error")
            self._set_live_check(
                "toon_log",
                False,
                f"5. NIET bewezen op {toon_ip}: live SSH root-check mislukt ({proof.error or 'geen uid=0'})",
                prefix="[X]",
                fg="#991b1b",
            )
            reason = (
                "polling van /rsrc/log liep na 180s uit en live SSH reageerde niet"
                if timed_out
                else f"live SSH root-login (uid=0) mislukt: {proof.error or 'onbekende fout'}"
            )
            warn_hint = f"\nLog-meldingen: {' | '.join(log_warns[:2])}" if log_warns else ""
            log_hint = "" if saw_log else "\n(/rsrc/log was helemaal niet bereikbaar op poort 80.)"
            self._show_live_alert(
                f"NIET BEWEZEN op Toon ({toon_ip}): {reason}.{log_hint}{warn_hint}\n"
                "De Toon is dus nog NIET aantoonbaar via SSH bereikbaar — bekijk Tab 4 (Live Logs) en probeer 'Test Root (Bewijs)'.",
                level="err",
            )
            self.set_status(f"Root NIET bewezen op {toon_ip} — live SSH-verificatie mislukt.")
            return

        self._detected_toon_ip = proof.toon_ip
        self._ensure_toon_ssh_config_safe(proof.toon_ip)
        self.toon_ssh_var.set(f"Toon IP: {proof.toon_ip}  |  SSH: ssh root@{proof.toon_ip} (wachtwoord: toon)")
        self.btn_copy_ssh.configure(state="normal")
        self.btn_open_ssh.configure(state="normal")

        gaps = self._collect_proof_gaps(proof)
        fw_note = (
            "\nOp 4.9.x recovery-firmware verschijnt het TSC-menu in Instellingen pas na 'Update Toon Firmware (SSH)' naar 5.x."
            if proof.firmware.startswith("4.9.")
            else ""
        )
        if gaps or log_warns:
            issues = gaps + [w.strip() for w in log_warns[:2]]
            self._set_step_state("payload", "active")
            self._set_live_check(
                "toon_log",
                False,
                f"5. SSH (uid=0) werkt op {proof.toon_ip}, maar waarschuwing(en): {'; '.join(issues)}",
                prefix="[!]",
                fg="#92400e",
            )
            self._show_live_alert(
                f"LET OP op Toon ({proof.toon_ip}): live SSH als root (uid=0) werkt, maar niet alle checks waren schoon:\n- "
                + "\n- ".join(issues)
                + fw_note,
                level="warn",
            )
            self.set_status(f"SSH werkt op {proof.toon_ip} (uid=0), maar controleer waarschuwingen in het rapport.")
            return

        self._stage_state["payload_done"] = True
        extra_ui_note = ""
        if self.extra_ui_var.get() in ("freetoon", "retoon") and self.extra_ui_auto_switch_var.get():
            extra_ui_note = (
                f"\nLet op: {self.extra_ui_var.get().upper()} downloadt/start nu op de achtergrond op Toon — "
                "wacht ~30-60s met 'Stop Alles' / opruimen van test-Wi-Fi (zet Toon voor ReToon bij voorkeur op thuis-Wi-Fi)."
            )
        self._set_step_state("payload", "done")
        self._set_live_check(
            "toon_log",
            True,
            f"5. Root BEWEZEN op {proof.toon_ip}! (uid=0, Dropbear + TSC + activated=1)",
        )
        self._show_live_alert(
            f"BEWEZEN! Live SSH als root (uid=0), Dropbear en /usr/bin/tsc draaien op {proof.toon_ip} "
            f"({proof.arch or '?'} {proof.firmware or '?'}). Je kunt nu op 'Stop Alles' klikken."
            + fw_note
            + extra_ui_note,
            level="info",
        )
        self.set_status(f"Root bewezen op {proof.toon_ip} (uid=0, SSH + TSC geverifieerd).")

    def _stop_toon_log_polling(self) -> None:
        if self._log_poll_stop is not None:
            self._log_poll_stop.set()
            self._log_poll_stop = None
        self._log_poll_thread = None
        self._log_poll_ip = ""

    def _start_toon_log_polling(self, toon_ip: str) -> None:
        if not is_valid_ipv4(toon_ip) or self._is_closing:
            return
        if self._log_poll_thread is not None and self._log_poll_thread.is_alive() and self._log_poll_ip == toon_ip:
            return
        self._stop_toon_log_polling()
        stop_evt = threading.Event()
        self._log_poll_stop = stop_evt
        self._log_poll_ip = toon_ip

        expect_root = "toon_apply_root.sh" in self.payload_editor.get("1.0", "end-1c")

        def _poll() -> None:
            seen_lines = list(self._log_poll_seen_lines)
            saw_log = False
            conn_err_logged = False
            url = f"http://{toon_ip}/rsrc/log"
            self._append_log(f"Start live polling van Toon root-log op {url} (max ~180s) ...")
            for idx in range(120):
                if stop_evt.is_set() or self._is_closing:
                    return
                try:
                    resp = requests.get(url, timeout=1.5)
                    if stop_evt.is_set() or self._is_closing:
                        return
                    if resp.status_code == 200 and resp.text:
                        joined = resp.text
                        is_root_log = (
                            "Downloading toon_apply_root.sh" in joined
                            or "Rooting your Toon" in joined
                            or "Local root script checks passed" in joined
                            or "Finished fixing files" in joined
                        )
                        if expect_root and not is_root_log and idx < 10:
                            stop_evt.wait(1.0)
                            continue
                        saw_log = True
                        lines = [ln for ln in joined.splitlines() if ln.strip()]
                        if len(lines) < len(seen_lines) or lines[: len(seen_lines)] != seen_lines:
                            seen_lines = []
                        new_lines = lines[len(seen_lines) :]
                        for ln in new_lines:
                            self._append_log(f"[TOON /rsrc/log] {ln}")
                        seen_lines = lines
                        self._log_poll_seen_lines = lines
                        if "Finished fixing files" in joined or "### Reached End Of Job ###" in joined:
                            is_rooted = (
                                "Finished fixing files" in joined
                                or "Local root script checks passed" in joined
                                or "Your Toon is rooted" in joined
                            )
                            is_diag = "Diagnose gestart" in joined
                            warn_lines = [ln for ln in lines if "[WARN]" in ln or "[FAIL]" in ln]

                            if is_rooted or expect_root:
                                def _pending_probe_ui() -> None:
                                    if stop_evt.is_set() or self._is_closing:
                                        return
                                    self._set_live_check(
                                        "toon_log",
                                        False,
                                        f"5. Root-script klaar op {toon_ip} — voer nu verplichte live SSH-check uit...",
                                        prefix="[~]",
                                        fg="#1e40af",
                                    )
                                    self.set_status(
                                        f"Script afgerond op {toon_ip} — live SSH-bewijs (uid=0) controleren..."
                                    )

                                self._safe_ui(_pending_probe_ui)
                                if stop_evt.wait(1.0) or self._is_closing:
                                    return
                                proof = run_toon_ssh_probe(toon_ip, check_internet=False, timeout=10.0)
                                if stop_evt.is_set() or self._is_closing:
                                    return

                                def _apply_probe_ui(p=proof, w=warn_lines) -> None:
                                    if stop_evt.is_set() or self._is_closing:
                                        return
                                    self._apply_live_root_verification(
                                        toon_ip,
                                        p,
                                        w,
                                        timed_out=False,
                                        saw_log=True,
                                    )

                                self._safe_ui(_apply_probe_ui)
                                return

                            def _done_nonroot_ui() -> None:
                                if stop_evt.is_set() or self._is_closing:
                                    return
                                self._stage_state["payload_done"] = False
                                self._set_step_state("payload", "active")
                                if is_diag:
                                    self._set_live_check(
                                        "toon_log",
                                        True,
                                        f"5. Diagnose-payload afgerond ({toon_ip}) — bekijk Live Logs",
                                    )
                                    self._show_live_alert(
                                        f"Diagnose-payload uitgevoerd op {toon_ip}! Bekijk Tab 4 (Live Logs) voor de uitvoer.",
                                        level="info",
                                    )
                                    self.set_status(f"Diagnose-payload afgerond op {toon_ip}.")
                                else:
                                    self._set_live_check(
                                        "toon_log",
                                        True,
                                        f"5. Test-payload uitgevoerd op {toon_ip} — kies nu Root-payload",
                                    )
                                    self._show_live_alert(
                                        f"Test-payload uitgevoerd op Toon ({toon_ip}).\n"
                                        "Klik nu hieronder op 'Root-payload (Toon 1 & 2, zelfvoorzienend)' en ga op Toon opnieuw naar Instellingen -> Software om echt te rooten.",
                                        level="info",
                                    )
                                    self.set_status(
                                        f"Test-payload afgerond ({toon_ip}) — kies nu 'Root-payload' en herhaal Instellingen -> Software."
                                    )

                            self._safe_ui(_done_nonroot_ui)
                            return

                        phase_text = ""
                        if "Installed " in joined:
                            phase_text = "5. Toon bezig — apps / ToonStore installeren..."
                        elif "SSH (dropbear) started" in joined:
                            phase_text = "5. Toon bezig — SSH actief, instellingen & certificaten bijwerken..."
                        elif "Detected device:" in joined:
                            phase_text = "5. Toon bezig — apparaat herkend, SSH (dropbear) installeren..."
                        if phase_text:
                            self._safe_ui(
                                lambda txt=phase_text: (
                                    None
                                    if (stop_evt.is_set() or self._is_closing)
                                    else self._set_live_check("toon_log", False, txt)
                                )
                            )
                except Exception as exc:
                    if not conn_err_logged and idx >= 3 and not saw_log:
                        conn_err_logged = True
                        self._append_log(f"[INFO] Wacht tot Toon-webserver op {url} reageert ({exc})...")
                stop_evt.wait(1.5)

            if not stop_evt.is_set() and not self._is_closing:
                warn_lines = [ln for ln in seen_lines if "[WARN]" in ln or "[FAIL]" in ln]
                self._append_log(
                    f"[LET OP] {url} bereikte binnen 180s geen eindmarkering — voer live SSH-controle uit op {toon_ip}..."
                )
                proof = run_toon_ssh_probe(toon_ip, check_internet=False, timeout=8.0)
                if stop_evt.is_set() or self._is_closing:
                    return
                def _apply_timeout_probe_ui(p=proof, w=warn_lines, sl=saw_log) -> None:
                    if stop_evt.is_set() or self._is_closing:
                        return
                    self._apply_live_root_verification(
                        toon_ip,
                        p,
                        w,
                        timed_out=True,
                        saw_log=sl,
                    )

                self._safe_ui(_apply_timeout_probe_ui)

        thr = threading.Thread(target=_poll, name="ToonLogPoller", daemon=True)
        self._log_poll_thread = thr
        thr.start()

    def _is_selftest_dns_client(self, client_ip: str) -> bool:
        return bool(
            self._selftest_busy
            and (
                client_ip == "127.0.0.1"
                or (self.dns_server is not None and client_ip == self.dns_server.target_ip)
            )
        )

    def _register_detected_toon_ip(self, client_ip: str, *, overwrite: bool = False) -> None:
        if (overwrite or not self._detected_toon_ip) and is_valid_ipv4(client_ip):
            self._detected_toon_ip = client_ip
            self.toon_ssh_var.set(f"Toon IP: {client_ip}  |  SSH na root: ssh root@{client_ip} (wachtwoord: toon)")
            self.btn_copy_ssh.configure(state="normal")
            self.btn_open_ssh.configure(state="normal")

    def _on_dns_toon_ip(self, client_ip: str) -> None:
        if self._is_selftest_dns_client(client_ip):
            return
        self._append_log(f"Gedetecteerd Toon/client IP via DNS: {client_ip}")

        def _update() -> None:
            had_other_only = (not self._stage_state["dns"]) and (self._toon_other_dns_hit is not None)
            self._stage_state["dns"] = True
            self._toon_other_dns_hit = None
            self._register_detected_toon_ip(client_ip, overwrite=had_other_only)
            self._set_live_check(
                "dns",
                True,
                f"1. DNS feed.hae.int opgevraagd door {client_ip}",
            )
            if not self._stage_state["upgrade"]:
                self._set_step_state("toon_contact", "active")
            if not self._stage_state["sc"]:
                self._clear_live_alert()
                self._schedule_stage_watchdog("sc", delay_ms=25000)

        self._safe_ui(_update)

    def _on_dns_aws_iot(self, client_ip: str, domain: str) -> None:
        if self._is_selftest_dns_client(client_ip):
            return

        def _update() -> None:
            if self._stage_state["dns"] or self._stage_state["sc"]:
                return
            self._stage_state["dns"] = True
            self._register_detected_toon_ip(client_ip)
            self._set_live_check(
                "dns",
                True,
                f"1. Toon gebruikt jouw DNS ({client_ip} -> AWS IoT {domain} geblokkeerd)",
            )
            self._set_step_state("toon_contact", "active")
            self._show_live_alert(
                f"Toon ({client_ip}) gebruikt jouw DNS, maar zoekt AWS IoT ({domain}) i.p.v. feed.hae.int — dit wijst meestal op 5.xx.100 firmware.\n"
                "• Ga op Toon naar Instellingen -> Software om te kijken of hij toch contact opneemt.\n"
                "• Blijft :31080 uit? Zet Toon 2 dan terug naar 4.9.x recovery (of gebruik ToonRooter op Toon 1).",
                level="info",
                actions=("recovery",),
            )
            self._schedule_stage_watchdog("sc", delay_ms=25000)

        self._safe_ui(_update)

    def _on_dns_toon_other(self, client_ip: str, domain: str) -> None:
        """Detecteer Toon die wel DNS gebruikt (bijv. vpn.eneco.toon.eu), maar nog geen feed.hae.int opvraagt."""
        if self._is_selftest_dns_client(client_ip):
            return

        def _update() -> None:
            if self._stage_state["dns"] or self._stage_state["sc"]:
                return
            first_seen = self._toon_other_dns_hit is None
            if is_valid_ipv4(client_ip):
                self._register_detected_toon_ip(client_ip)
                self._toon_other_dns_hit = (client_ip, domain)
            self._live_checks["dns"].configure(
                text=f"[~] 1. Toon ({client_ip}) gebruikt jouw DNS ({domain}), wacht nog op feed.hae.int...",
                fg="#b45309",
                font=("Segoe UI", 10, "bold"),
            )
            self._set_step_state("toon_contact", "active")
            if first_seen:
                self._append_log(
                    f"Let op: Toon ({client_ip}) vraagt wel '{domain}' via jouw DNS, maar nog geen 'feed.hae.int' ontvangen "
                    "(mogelijk oude DNS-cache op router/Toon omdat Toon al op Wi-Fi zat, of Activeren na reset nog open)."
                )
                self._show_live_alert(
                    f"Toon ({client_ip}) gebruikt jouw DNS ({domain}), maar vroeg het Service Center (feed.hae.int) nog niet op.\n"
                    "Zie je op Toon 'Service Center niet bereikbaar'? Laat deze app AAN staan, herstart zonodig je testrouter "
                    "en haal Toon 10 seconden van de stroom (of rond eerst Activeren af na een reset).",
                    level="info",
                    actions=("recovery", "router"),
                )
                self._schedule_stage_watchdog("dns", delay_ms=20000)

        self._safe_ui(_update)

    def start_services(self) -> None:
        laptop_ip = self.ip_var.get().strip()
        upstream_dns = self.upstream_dns_var.get().strip() or "1.1.1.1"
        payload_cmd = self.payload_editor.get("1.0", "end").strip()
        subnet_cidr = self.subnet_var.get().strip()

        if not is_valid_ipv4(laptop_ip):
            messagebox.showerror("Ongeldig IP", "Kies eerst een geldig Laptop IPv4-adres op Tab 1.")
            self.notebook.select(0)
            return
        if not is_valid_ipv4(upstream_dns):
            messagebox.showerror("Ongeldige DNS", "Upstream DNS moet een geldig IPv4-adres zijn (bijv. 1.1.1.1).")
            self.notebook.select(0)
            return
        if is_self_loop_upstream("0.0.0.0", upstream_dns, laptop_ip, local_ips=get_local_ipv4_addresses()):
            messagebox.showerror(
                "Ongeldige Upstream DNS",
                f"Upstream DNS ({upstream_dns}) mag niet verwijzen naar 127.0.0.1 of het geselecteerde Laptop-IP ({laptop_ip}), omdat dit een DNS-lus veroorzaakt.\n\nGebruik bijv. 1.1.1.1 of 8.8.8.8.",
            )
            self.notebook.select(0)
            return
        try:
            payload_port = parse_payload_port(self.payload_port_var.get())
        except ValueError as exc:
            messagebox.showerror("Ongeldige poort", str(exc))
            self.notebook.select(0)
            return
        if not payload_cmd:
            messagebox.showerror("Lege payload", "Payload-script mag niet leeg zijn.")
            self.notebook.select(2)
            return

        if is_likely_virtual_ipv4(laptop_ip):
            if not messagebox.askyesno(
                "Virtuele netwerkadapter gekozen?",
                f"Het gekozen Laptop-IP ({laptop_ip}) lijkt op een virtuele adapter (Docker / WSL / Hyper-V / APIPA).\n\n"
                "De Toon kan meestal geen verbinding maken met een virtueel IP. Kies op Tab 1 bij voorkeur je Wi-Fi- of LAN-IP.\n\n"
                "Toch doorgaan met dit IP?",
            ):
                self.notebook.select(0)
                return

        if self.use_1_1_inject_var.get():
            if not messagebox.askyesno(
                "Klassieke '1.1' modus actief",
                "Op Tab 1 staat het vinkje voor '1.1' (1.0.0.1) aan.\n\n"
                "Dit werkt NIET achter een normale router, UniFi of GL.iNet Opal zonder handmatige static route voor 1.0.0.1 -> laptop.\n\n"
                "Toch starten met '1.1'? (Kies 'Nee' om terug te gaan naar Tab 1)",
            ):
                self.notebook.select(0)
                return

        if payload_port != 80:
            if not messagebox.askyesno(
                f"Payload-poort {payload_port} i.p.v. 80",
                f"Payload-poort staat op {payload_port} in plaats van 80.\n"
                "Daardoor wordt de <Ver>-string langer dan 16 tekens, wat op Toon 4.9.x firmware vaak mislukt.\n\n"
                f"Toch starten met poort {payload_port}?",
            ):
                self.notebook.select(0)
                return

        if (self.created_network_id or self.created_wifi_id or self.modified_wifi_snapshot) and not is_ip_in_subnet(laptop_ip, subnet_cidr):
            proceed = messagebox.askyesno(
                "Laptop-IP buiten test-VLAN",
                f"Je hebt een test-VLAN ({subnet_cidr}) aangemaakt, maar je geselecteerde Laptop-IP ({laptop_ip}) valt daarbuiten.\n\n"
                "Verbind bij voorkeur eerst je laptop met de test-Wi-Fi en klik op Tab 1 'Ververs IP's'.\n\n"
                "Toch de servers starten op dit IP?",
            )
            if not proceed:
                self.notebook.select(0)
                return
        elif (
            self.created_network_id
            and self._unifi_verified
            and is_ip_in_subnet(laptop_ip, subnet_cidr)
            and self.vlan_dns_var.get().strip()
            and laptop_ip != self.vlan_dns_var.get().strip()
        ):
            vlan_dns = self.vlan_dns_var.get().strip()
            sync_now = messagebox.askyesno(
                "UniFi VLAN DNS aanpassen?",
                f"Je laptop zit in het test-VLAN op {laptop_ip}, maar de UniFi DHCP DNS staat nog op {vlan_dns}.\n\n"
                f"Zal ik UniFi VLAN DNS eerst automatisch bijwerken naar {laptop_ip} voordat de servers starten?",
            )
            if sync_now:
                self._sync_unifi_dns_to_laptop_ip(
                    on_complete=lambda ok: self.start_services() if ok else None
                )
                return

        self.stop_services()

        ok53, dns_bind_ip, msg53 = resolve_dns_bind_ip(laptop_ip)
        ok31080, sc_bind_ip, msg31080 = resolve_bind_ip(31080, "tcp", laptop_ip)
        if payload_port == 31080:
            okpl, pl_bind_ip, msgpl = ok31080, sc_bind_ip, msg31080
        else:
            okpl, pl_bind_ip, msgpl = resolve_bind_ip(payload_port, "tcp", laptop_ip)

        if not okpl and self.auto_payload_port_var.get() and payload_port != 31080:
            if ok31080:
                old_port = payload_port
                payload_port, pl_bind_ip = 31080, sc_bind_ip
                okpl = True
                self.payload_port_var.set("31080")
                self._append_log(
                    f"Payload-poort {old_port} was bezet -> valt automatisch terug op gedeelde Service Center-poort 31080 ({pl_bind_ip})"
                )
            else:
                found_pl = find_free_port(8081 if payload_port == 80 else payload_port + 1, "tcp", preferred_ip=laptop_ip)
                if found_pl is not None:
                    old_port = payload_port
                    payload_port, pl_bind_ip = found_pl
                    okpl = True
                    self.payload_port_var.set(str(payload_port))
                    self._append_log(
                        f"Payload-poort {old_port} was bezet -> automatisch gekozen: {payload_port} ({pl_bind_ip})"
                    )

        if not (ok53 and ok31080 and okpl):
            self._run_preflight_checks()
            messagebox.showerror(
                "Poortconflict",
                f"Niet alle benodigde poorten zijn vrij:\n- {msg53}\n- {msg31080}\n- {msgpl}\n\n"
                "Tip: Gebruik op Tab 1 de knoppen 'Herstart als Administrator' of 'DNS & Poort Hulp'.",
            )
            return

        def _finish_start() -> None:
            if (
                self.extra_ui_var.get() in ("freetoon", "retoon")
                and self.prefer_latest_extra_var.get()
                and not self._extra_apps_checked_online
            ):
                self._refresh_extra_app_versions_async(force=False)

            self._reset_live_checks()

            self.dns_server = LocalDNSServer(
                listen_ip=dns_bind_ip,
                target_ip=laptop_ip,
                upstream_dns=upstream_dns,
                log_fn=self._append_log,
                on_toon_ip_fn=self._on_dns_toon_ip,
                on_aws_iot_fn=self._on_dns_aws_iot,
                on_toon_other_dns_fn=self._on_dns_toon_other,
                local_ips=tuple(get_local_ipv4_addresses()),
            )
            self.toon_runtime = ToonRootRuntime(
                laptop_ip=laptop_ip,
                payload_port=payload_port,
                payload_cmd=payload_cmd,
                log_fn=self._append_log,
                status_fn=self.set_status,
                on_event_fn=self._on_runtime_event,
                listen_ip=sc_bind_ip,
                payload_listen_ip=pl_bind_ip,
                prefer_latest_extra_apps=bool(self.prefer_latest_extra_var.get()),
                inject_host=("1.1" if self.use_1_1_inject_var.get() else SHORT_PAYLOAD_DOMAIN),
            )

            try:
                self.dns_server.start()
                self.toon_runtime.start()
            except Exception as exc:
                self.stop_services()
                self._run_preflight_checks()
                messagebox.showerror(
                    "Startfout",
                    f"Kon servers niet starten:\n{exc}\n\nTip: Start via start_toon_root.bat (als Administrator) als UDP/53 wordt geweigerd.",
                )
                return

            self.btn_start.configure(state="disabled")
            self.btn_stop.configure(state="normal")
            self.btn_selftest.configure(state="normal")
            self._set_step_state("servers", "done")
            self._schedule_stage_watchdog("dns", delay_ms=35000)
            if payload_port != 80:
                inj_len = len(f"7.;curl {self.toon_runtime.inject_host}:{payload_port}|sh;;")
                self._append_log(
                    f"[LET OP] Payload-poort staat op {payload_port} i.p.v. 80: <Ver>-commando wordt {inj_len} tekens (>16). "
                    "Op buffer-beperkte Toon 4.9.x firmware werkt alleen poort 80 (16 tekens) betrouwbaar."
                )
            self.set_status(
                f"Actief op {laptop_ip} (DNS :53, Service Center :31080, Payload :{payload_port}) — verbind Toon met test-Wi-Fi."
            )
            self._refresh_cleanup_status()
            self._run_preflight_checks()

        if os.name == "nt":
            fw_ok, fw_issues = check_windows_firewall_rules(payload_port)
            if not fw_ok:
                fw_ports_desc = (
                    "UDP/53 en TCP/31080"
                    if payload_port == 31080
                    else f"UDP/53, TCP/31080 en TCP/{payload_port}"
                )

                def _on_fw_ready(fw_applied: bool) -> None:
                    if self._is_closing:
                        return
                    if fw_applied:
                        _finish_start()
                        return
                    self.btn_start.configure(state="normal")
                    if messagebox.askyesno(
                        "Firewall niet bijgewerkt",
                        "De Windows Firewall-regels zijn nog niet volledig toegevoegd.\n\n"
                        "Toch doorgaan met het starten van de servers?",
                    ):
                        _finish_start()

                if is_windows_admin():
                    self._append_log(
                        f"Windows Firewall bijwerken voor {fw_ports_desc} ({'; '.join(fw_issues)})..."
                    )
                    self.btn_start.configure(state="disabled")
                    self._add_firewall_rules(
                        ask_confirm=False,
                        refresh_after=False,
                        on_complete=_on_fw_ready,
                    )
                    return

                add_fw = messagebox.askyesno(
                    "Windows Firewall-regels vereist",
                    f"Windows Firewall blokkeert anders het proces:\n- "
                    + "\n- ".join(fw_issues)
                    + f"\n\nZonder regels voor {fw_ports_desc} kan de Toon geen verbinding maken.\n\n"
                    "Nu automatisch toevoegen voordat de servers starten?",
                )
                if add_fw:
                    self.btn_start.configure(state="disabled")
                    self._add_firewall_rules(
                        ask_confirm=False,
                        refresh_after=False,
                        on_complete=_on_fw_ready,
                    )
                    return
                if not messagebox.askyesno(
                    "Starten geblokkeerd door ontbrekende firewallregels",
                    "De servers zijn niet gestart omdat vereiste Windows Firewall-regels ontbreken.\n\n"
                    "Alleen toch doorgaan als je een aparte firewall gebruikt (bijv. Bitdefender/Norton) waarin deze poorten al openstaan?",
                ):
                    self.notebook.select(0)
                    return

        _finish_start()

    def _run_selftest(self) -> None:
        if self._selftest_busy or not self.dns_server or not self.toon_runtime:
            return
        laptop_ip = self.toon_runtime.laptop_ip
        dns_port = self.dns_server.bound_port or 53
        dns_host = self.dns_server.listen_ip if self.dns_server.listen_ip != "0.0.0.0" else (laptop_ip or "127.0.0.1")
        sc_host = self.toon_runtime.listen_ip if self.toon_runtime.listen_ip != "0.0.0.0" else (laptop_ip or "127.0.0.1")
        pl_host = (
            self.toon_runtime.payload_listen_ip
            if self.toon_runtime.payload_listen_ip != "0.0.0.0"
            else (laptop_ip or "127.0.0.1")
        )
        sc_port = self.toon_runtime.bound_sc_port or 31080
        pl_port = self.toon_runtime.bound_payload_port or sc_port
        inj_host = self.toon_runtime.inject_host

        self._selftest_busy = True
        self.btn_selftest.configure(state="disabled")
        self.set_status("Lokale zelftest uitvoeren...")

        def _work() -> list[tuple[bool, str]]:
            return run_local_self_test(
                laptop_ip,
                dns_port,
                sc_port,
                pl_port,
                dns_host=dns_host,
                sc_host=sc_host,
                payload_host=pl_host,
                inject_host=inj_host,
            )

        def _done(results: list[tuple[bool, str]]) -> None:
            self._selftest_busy = False
            if self.toon_runtime is not None:
                self.btn_selftest.configure(state="normal")
            all_ok = all(ok for ok, _ in results)
            lines = "\n".join(("✓ " if ok else "✗ ") + msg for ok, msg in results)
            self._append_log("Lokale zelftest resultaat:\n" + lines)
            if all_ok:
                self.set_status("Lokale zelftest geslaagd! Klaar voor de Toon.")
                messagebox.showinfo("Zelftest Geslaagd", lines)
            else:
                self.set_status("Lokale zelftest heeft fouten gevonden.")
                messagebox.showerror("Zelftest Mislukt", lines)

        def _runner() -> None:
            res = _work()
            self._safe_ui(lambda: _done(res))

        threading.Thread(target=_runner, name="LocalSelfTest", daemon=True).start()

    def stop_services(self) -> None:
        self._cancel_payload_watchdog()
        self._stop_toon_log_polling()
        if self.dns_server is not None:
            self.dns_server.stop()
            self.dns_server = None
        if self.toon_runtime is not None:
            self.toon_runtime.stop()
            self.toon_runtime = None

        if not self._is_closing:
            self.btn_start.configure(state="normal")
            self.btn_stop.configure(state="disabled")
            self.btn_selftest.configure(state="disabled")
            self._set_step_state("servers", "pending")
            self._refresh_cleanup_status()
            self.set_status("Gestopt.")

    def _load_settings(self) -> None:
        """Laad niet-geheime UI-instellingen uit het gebruikersprofiel."""
        try:
            with open(self._settings_path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        self._loading_settings = True
        try:
            mapping = {
                "upstream_dns": self.upstream_dns_var,
                "payload_port": self.payload_port_var,
                "unifi_url": self.unifi_url_var,
                "unifi_site": self.unifi_site_var,
                "vlan_id": self.vlan_id_var,
                "vlan_name": self.vlan_name_var,
                "subnet": self.subnet_var,
                "vlan_dns": self.vlan_dns_var,
                "ssid": self.ssid_var,
                "wifi_band": self.wifi_band_var,
            }
            for key, var in mapping.items():
                val = data.get(key)
                if isinstance(val, str) and val.strip():
                    var.set(val.strip())
            if data.get("settings_version", 1) < 3 and self.payload_port_var.get().strip() in ("8081", "31080"):
                self.payload_port_var.set("80")
            if isinstance(data.get("auto_save_key"), bool):
                self.auto_save_key_var.set(data["auto_save_key"])
            if data.get("router_mode") in ("unifi", "manual"):
                self.router_mode_var.set(data["router_mode"])
            if data.get("extra_ui") in ("none", "freetoon", "retoon"):
                self.extra_ui_var.set(data["extra_ui"])
            if isinstance(data.get("prefer_latest_extra_apps"), bool):
                self.prefer_latest_extra_var.set(data["prefer_latest_extra_apps"])
            if isinstance(data.get("extra_ui_auto_switch"), bool):
                self.extra_ui_auto_switch_var.set(data["extra_ui_auto_switch"])
            if isinstance(data.get("use_1_1_inject"), bool):
                self.use_1_1_inject_var.set(data["use_1_1_inject"])
            self._refresh_extra_ui_controls()
            if self.extra_ui_var.get() in ("freetoon", "retoon"):
                self._set_root_payload()
        finally:
            self._loading_settings = False

    def _init_profiles_ui(self) -> None:
        names = self.profile_store.list_profile_names()
        self.profile_combo["values"] = names
        target = self.profile_store.last_profile
        if target and target in names:
            self.profile_var.set(target)
            self._apply_profile(target)
        elif names:
            self.profile_var.set(names[0])
            self._apply_profile(names[0])
        else:
            self._update_profile_key_status()

    def _update_profile_key_status(self) -> None:
        prof = self.profile_store.get_profile(self.profile_var.get().strip())
        if prof is not None and prof.has_saved_key:
            self.profile_key_status_var.set("Key status: Versleutelde API-key opgeslagen (DPAPI).")
        else:
            self.profile_key_status_var.set("Key status: Geen opgeslagen API-key voor dit profiel.")

    def _apply_profile(self, name: str) -> None:
        prof = self.profile_store.get_profile(name)
        if prof is None:
            self._update_profile_key_status()
            return
        self._loading_settings = True
        try:
            self.conn_mode_var.set("cloud" if prof.connection_mode == "cloud" else "local")
            self.unifi_url_var.set(CLOUD_API_BASE_URL if prof.connection_mode == "cloud" else prof.unifi_url)
            if prof.connection_mode != "cloud" and prof.unifi_url:
                self._last_local_url = prof.unifi_url
            if prof.console_id:
                self._console_map = {prof.console_id: prof.console_id}
                self.console_combo["values"] = [prof.console_id]
                self.unifi_console_var.set(prof.console_id)
            else:
                self._console_map = {}
                self.console_combo["values"] = ["[Lokale Console (direct)]"]
                self.unifi_console_var.set("[Lokale Console (direct)]")
            self.unifi_site_var.set(prof.site_id)
            self.vlan_id_var.set(prof.vlan_id)
            self.vlan_name_var.set(prof.vlan_name)
            self.subnet_var.set(prof.subnet)
            self.vlan_dns_var.set(prof.vlan_dns)
            self.ssid_var.set(prof.ssid)
            self.wifi_band_var.set(prof.wifi_band)
            self.unifi_ignore_ssl_var.set(prof.ignore_ssl)
            self.unifi_key_var.set(self.profile_store.get_api_key(prof.name))
        finally:
            self._loading_settings = False

        self._sync_mode_widgets()
        self._set_step2b_unlocked(False)
        self.unifi_conn_label.configure(
            text=f"Status: Profiel '{prof.name}' geladen — klik op '1. Verbind & Haal Consoles/Sites Op'.",
            fg="#555555",
        )
        self._update_profile_key_status()
        self._refresh_ips()
        self._run_preflight_checks()

    def _on_profile_selected(self, _event: object = None) -> None:
        self._apply_profile(self.profile_var.get().strip())

    def _save_current_profile(self, silent: bool = False) -> bool:
        name = self.profile_var.get().strip()
        if not name:
            if not silent:
                messagebox.showerror("Profielnaam vereist", "Vul een profielnaam in (bijv. 'Klant X').")
            return False
        url = self.unifi_url_var.get().strip()
        if not url:
            if not silent:
                messagebox.showerror("URL vereist", "Vul een geldige UniFi Console URL of IP in.")
            return False

        key = self.unifi_key_var.get().strip()
        prof = SiteProfile(
            name=name,
            connection_mode=self.conn_mode_var.get(),
            unifi_url=url,
            console_id=self._selected_console_id() or "",
            site_id=self.unifi_site_var.get().strip(),
            vlan_id=self.vlan_id_var.get().strip(),
            vlan_name=self.vlan_name_var.get().strip(),
            subnet=self.subnet_var.get().strip(),
            vlan_dns=self.vlan_dns_var.get().strip(),
            ssid=self.ssid_var.get().strip(),
            wifi_band=self.wifi_band_var.get().strip(),
            ignore_ssl=bool(self.unifi_ignore_ssl_var.get()),
        )
        try:
            self.profile_store.upsert_profile(prof, api_key=key)
        except Exception as exc:
            if not silent:
                messagebox.showerror("Opslaan mislukt", f"Kon profiel/API-key niet opslaan: {exc}")
            self._append_log(f"Fout bij opslaan profiel '{name}': {exc}")
            return False

        self.profile_combo["values"] = self.profile_store.list_profile_names()
        self._update_profile_key_status()
        self._append_log(
            f"Profiel '{name}' opgeslagen ({'met versleutelde API-key' if key else 'zonder API-key'})."
        )
        if not silent:
            self.set_status(f"Profiel '{name}' opgeslagen.")
            messagebox.showinfo(
                "Profiel opgeslagen",
                f"Profiel '{name}' is opgeslagen"
                + (" (API-key versleuteld via Windows DPAPI)." if key else " (zonder API-key)."),
            )
        return True

    def _save_profile_manual(self) -> None:
        self._save_current_profile(silent=False)

    def _delete_saved_api_key(self) -> None:
        name = self.profile_var.get().strip()
        if not name:
            return
        prof = self.profile_store.get_profile(name)
        has_stored = prof is not None and prof.has_saved_key
        if not has_stored and not self.unifi_key_var.get().strip():
            messagebox.showinfo("Geen key", f"Er is geen opgeslagen API-key voor profiel '{name}'.")
            return
        if not messagebox.askyesno(
            "API-key verwijderen",
            f"Opgeslagen API-key voor profiel '{name}' verwijderen?",
        ):
            return
        self.profile_store.delete_api_key(name)
        self.unifi_key_var.set("")
        self._update_profile_key_status()
        self._append_log(f"Opgeslagen API-key verwijderd voor profiel '{name}'.")
        self.set_status(f"API-key voor '{name}' verwijderd.")

    def _delete_profile(self) -> None:
        name = self.profile_var.get().strip()
        if not name or self.profile_store.get_profile(name) is None:
            messagebox.showinfo("Onbekend profiel", f"Profiel '{name}' is niet opgeslagen.")
            return
        if not messagebox.askyesno(
            "Profiel verwijderen",
            f"Profiel '{name}' (inclusief eventueel opgeslagen API-key) volledig verwijderen?",
        ):
            return
        self.profile_store.delete_profile(name)
        names = self.profile_store.list_profile_names()
        self.profile_combo["values"] = names
        self.unifi_key_var.set("")
        if names:
            self.profile_var.set(names[0])
            self._apply_profile(names[0])
        else:
            self.profile_var.set("Standaard")
            self._update_profile_key_status()
        self._append_log(f"Profiel '{name}' verwijderd.")
        self.set_status(f"Profiel '{name}' verwijderd.")

    def _save_settings(self) -> None:
        """Sla niet-geheime UI-instellingen op (zonder API-key of Wi-Fi wachtwoord)."""
        data = {
            "settings_version": 3,
            "upstream_dns": self.upstream_dns_var.get().strip(),
            "payload_port": self.payload_port_var.get().strip(),
            "unifi_url": self.unifi_url_var.get().strip(),
            "unifi_site": self.unifi_site_var.get().strip(),
            "vlan_id": self.vlan_id_var.get().strip(),
            "vlan_name": self.vlan_name_var.get().strip(),
            "subnet": self.subnet_var.get().strip(),
            "vlan_dns": self.vlan_dns_var.get().strip(),
            "ssid": self.ssid_var.get().strip(),
            "wifi_band": self.wifi_band_var.get().strip(),
            "auto_save_key": bool(self.auto_save_key_var.get()),
            "router_mode": self.router_mode_var.get(),
            "extra_ui": self.extra_ui_var.get(),
            "prefer_latest_extra_apps": bool(self.prefer_latest_extra_var.get()),
            "extra_ui_auto_switch": bool(self.extra_ui_auto_switch_var.get()),
            "use_1_1_inject": bool(self.use_1_1_inject_var.get()),
        }
        try:
            with open(self._settings_path, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=2)
        except OSError:
            pass

    def _finalize_close(self) -> None:
        self._is_closing = True
        if self._update_check_after_id is not None:
            try:
                self.root.after_cancel(self._update_check_after_id)
            except (tk.TclError, RuntimeError):
                pass
            self._update_check_after_id = None
        if self._ui_pump_id is not None:
            try:
                self.root.after_cancel(self._ui_pump_id)
            except (tk.TclError, RuntimeError):
                pass
            self._ui_pump_id = None
        self._save_settings()
        self.stop_services()
        if self.root.winfo_exists():
            self.root.destroy()

    def _on_close(self) -> None:
        if self.created_network_id or self.created_wifi_id or self.modified_wifi_snapshot:
            choice = messagebox.askyesnocancel(
                "Test-VLAN nog actief",
                f"Het test-VLAN ('{self.vlan_name_var.get().strip()}') / test-Wi-Fi ('{self.ssid_var.get().strip()}') staat nog actief op UniFi.\n\n"
                "Wil je dit eerst opruimen voordat je afsluit?",
            )
            if choice is None:
                return
            if choice is True:
                if self._unifi_busy:
                    self._pending_close_cleanup = True
                    self.set_status("Wacht op lopende UniFi-taak en ruimt daarna test-VLAN/Wi-Fi op...")
                    return
                self._unifi_cleanup(on_complete=self._finalize_close)
                return

        self._finalize_close()


def main() -> None:
    if os.name == "nt":
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
    root = tk.Tk()
    ToonRootGUI(root)
    root.mainloop()
