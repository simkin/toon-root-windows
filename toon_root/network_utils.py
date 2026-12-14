"""Netwerk-, gateway-, validatie- en preflight-hulpfuncties voor Windows."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import ctypes
import ipaddress
import os
from pathlib import Path
import re
import shutil
import socket
import struct
import subprocess
import tempfile
import time


def is_valid_ipv4(value: str) -> bool:
    """Controleer of de opgegeven string een geldig IPv4-adres is."""
    try:
        ipaddress.IPv4Address(value.strip())
        return True
    except (ipaddress.AddressValueError, AttributeError):
        return False


def parse_port(value: str | int, min_port: int = 1, max_port: int = 65535) -> int:
    """Parse en valideer een TCP/UDP-poortnummer binnen [min_port, max_port]."""
    raw = str(value).strip()
    if not raw:
        raise ValueError("Poortnummer mag niet leeg zijn.")
    try:
        port = int(raw)
    except ValueError as exc:
        raise ValueError(f"Ongeldig poortnummer: {value!r}") from exc
    if not (min_port <= port <= max_port):
        raise ValueError(f"Poortnummer moet tussen {min_port} en {max_port} liggen.")
    return port


def parse_payload_port(value: str | int) -> int:
    """Parse payload-poort: staat poort 80 (kortste Toon-injectie) of 1024..65535 toe."""
    port = parse_port(value, 1, 65535)
    if port != 80 and port < 1024:
        raise ValueError("Payload-poort moet 80 zijn of tussen 1024 en 65535 liggen.")
    return port


def validate_subnet_cidr(cidr: str) -> tuple[ipaddress.IPv4Interface, ipaddress.IPv4Network]:
    """Valideer een CIDR-subnet zoals '192.168.99.1/24' voor een VLAN-gateway + DHCP."""
    raw = (cidr or "").strip()
    if "/" not in raw:
        raise ValueError("Subnet moet in CIDR-notatie staan, bijvoorbeeld 192.168.99.1/24.")
    try:
        iface = ipaddress.IPv4Interface(raw)
    except (ipaddress.AddressValueError, ipaddress.NetmaskValueError) as exc:
        raise ValueError(f"Ongeldig IPv4 CIDR-subnet '{raw}': {exc}") from exc

    network = iface.network
    if network.prefixlen > 29:
        raise ValueError("Subnetmasker is te klein voor DHCP (gebruik minimaal /29, bijv. /24).")
    if iface.ip == network.network_address or iface.ip == network.broadcast_address:
        gateway_ip = ipaddress.IPv4Address(int(network.network_address) + 1)
        iface = ipaddress.IPv4Interface(f"{gateway_ip}/{network.prefixlen}")
    return iface, network


def is_ip_in_subnet(ip: str, cidr: str) -> bool:
    """Controleer of een IPv4-adres binnen het opgegeven CIDR-subnet valt."""
    if not is_valid_ipv4(ip):
        return False
    try:
        _, network = validate_subnet_cidr(cidr)
        return ipaddress.IPv4Address(ip.strip()) in network
    except ValueError:
        return False


def suggest_static_ip_in_subnet(cidr: str, host_offset: int = 10) -> str | None:
    """Stel een vrij statisch host-IP voor binnen een subnet (standaard .10)."""
    try:
        iface, network = validate_subnet_cidr(cidr)
    except ValueError:
        return None
    candidate = ipaddress.IPv4Address(int(network.network_address) + host_offset)
    if candidate in network and candidate != iface.ip and candidate != network.broadcast_address:
        return str(candidate)
    for host in network.hosts():
        if host != iface.ip:
            return str(host)
    return None


def is_likely_virtual_ipv4(ip: str) -> bool:
    """Herken APIPA (169.254.x.x) of typische Docker/WSL/Hyper-V-reeksen (172.16-31.x.x)."""
    try:
        addr = ipaddress.IPv4Address(ip.strip())
    except (ipaddress.AddressValueError, AttributeError):
        return False
    if addr.is_link_local:
        return True
    first, second = addr.packed[0], addr.packed[1]
    return first == 172 and 16 <= second <= 31


def _ip_sort_key(addr: str, preferred_subnet: str | None = None) -> tuple[int, int, str]:
    in_pref = 0 if (preferred_subnet and is_ip_in_subnet(addr, preferred_subnet)) else 1
    if addr.startswith("169.254."):
        tier = 3
    elif is_likely_virtual_ipv4(addr):
        tier = 2
    elif addr.startswith(("192.168.", "10.")):
        tier = 0
    else:
        tier = 1
    return (in_pref, tier, addr)


def get_local_ipv4_addresses(preferred_subnet: str | None = None) -> list[str]:
    """Geef lokale niet-loopback IPv4-adressen terug, voorkeursadressen eerst."""
    ips: set[str] = set()
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("127.") and ip != "0.0.0.0":
                ips.add(ip)
    except OSError:
        pass

    sock = None
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(0.5)
        sock.connect(("8.8.8.8", 80))
        ip = sock.getsockname()[0]
        if ip and not ip.startswith("127.") and ip != "0.0.0.0":
            ips.add(ip)
    except OSError:
        pass
    finally:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass

    return sorted(ips, key=lambda addr: _ip_sort_key(addr, preferred_subnet))


def get_default_gateway_ipv4() -> str | None:
    """Detecteer het IPv4-adres van de standaardgateway (router) onder Windows."""
    if os.name == "nt":
        try:
            from ctypes import wintypes

            class _MibIpForwardRow(ctypes.Structure):
                _fields_ = [
                    ("dwForwardDest", wintypes.DWORD),
                    ("dwForwardMask", wintypes.DWORD),
                    ("dwForwardPolicy", wintypes.DWORD),
                    ("dwForwardNextHop", wintypes.DWORD),
                    ("dwForwardIfIndex", wintypes.DWORD),
                    ("dwForwardType", wintypes.DWORD),
                    ("dwForwardProto", wintypes.DWORD),
                    ("dwForwardAge", wintypes.DWORD),
                    ("dwForwardNextHopAS", wintypes.DWORD),
                    ("dwForwardMetric1", wintypes.DWORD),
                    ("dwForwardMetric2", wintypes.DWORD),
                    ("dwForwardMetric3", wintypes.DWORD),
                    ("dwForwardMetric4", wintypes.DWORD),
                    ("dwForwardMetric5", wintypes.DWORD),
                ]

            row = _MibIpForwardRow()
            dest = struct.unpack("<I", socket.inet_aton("8.8.8.8"))[0]
            rc = ctypes.windll.iphlpapi.GetBestRoute(dest, 0, ctypes.byref(row))
            if rc == 0:
                gw = socket.inet_ntoa(struct.pack("<I", row.dwForwardNextHop))
                if gw and gw != "0.0.0.0" and not gw.startswith("127."):
                    return gw
        except Exception:
            pass

        try:
            proc = subprocess.run(
                ["route", "print", "-4", "0.0.0.0"],
                capture_output=True,
                text=True,
                timeout=2.0,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            match = re.search(
                r"0\.0\.0\.0\s+0\.0\.0\.0\s+(\d{1,3}(?:\.\d{1,3}){3})",
                proc.stdout or "",
            )
            if match and is_valid_ipv4(match.group(1)):
                gw = match.group(1)
                if gw != "0.0.0.0" and not gw.startswith("127."):
                    return gw
        except (OSError, subprocess.SubprocessError):
            pass

    return None


def is_port_free(port: int, proto: str = "tcp", host: str = "0.0.0.0") -> tuple[bool, str]:
    """Controleer of een lokale TCP- of UDP-poort vrij is om op te binden."""
    proto_norm = (proto or "tcp").lower()
    if proto_norm not in ("tcp", "udp"):
        raise ValueError(f"Onbekend protocol: {proto}")
    if not (1 <= int(port) <= 65535):
        return False, f"{proto_norm.upper()}/{port} ongeldig poortnummer"

    sock_type = socket.SOCK_DGRAM if proto_norm == "udp" else socket.SOCK_STREAM
    try:
        with socket.socket(socket.AF_INET, sock_type) as sock:
            if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            sock.bind((host, int(port)))
        return True, f"{proto_norm.upper()}/{port} vrij ({host})"
    except OSError as exc:
        winerr = getattr(exc, "winerror", None)
        if winerr == 10013:
            reason = "toegang geweigerd — Administrator-rechten of gereserveerde poort"
        elif winerr == 10048:
            reason = "poort is al in gebruik door een ander proces/service"
        else:
            reason = str(exc)
        return False, f"{proto_norm.upper()}/{port} op {host} geblokkeerd: {reason} ({exc})"


def resolve_bind_ip(port: int, proto: str = "tcp", preferred_ip: str = "") -> tuple[bool, str, str]:
    """Bepaal op welk lokaal IP een poort gebonden kan worden (0.0.0.0 of specifiek laptop-IP)."""
    proto_norm = (proto or "tcp").lower()
    ok_all, msg_all = is_port_free(port, proto_norm, host="0.0.0.0")
    if ok_all:
        return True, "0.0.0.0", f"{proto_norm.upper()}/{port} vrij op alle interfaces (0.0.0.0)"

    if is_valid_ipv4(preferred_ip):
        clean_ip = preferred_ip.strip()
        ok_ip, msg_ip = is_port_free(port, proto_norm, host=clean_ip)
        if ok_ip:
            return (
                True,
                clean_ip,
                f"{proto_norm.upper()}/{port} vrij op gekozen Laptop-IP {clean_ip} (0.0.0.0 bezet door andere adapter, bijv. WSL/ICS)",
            )
        return False, clean_ip, msg_ip

    return False, "0.0.0.0", msg_all


def resolve_dns_bind_ip(preferred_ip: str) -> tuple[bool, str, str]:
    """Bepaal op welk lokaal IP UDP/53 gebonden kan worden (0.0.0.0 of specifiek laptop-IP)."""
    return resolve_bind_ip(53, "udp", preferred_ip)


def find_free_port(
    preferred_port: int = 8081,
    proto: str = "tcp",
    preferred_ip: str = "",
    max_tries: int = 100,
) -> tuple[int, str] | None:
    """Zoek vanaf preferred_port de eerstvolgende vrije poort + bijbehorend bind-IP."""
    start = max(1024, min(65535, int(preferred_port)))
    end = min(65535, start + max(1, int(max_tries)))
    for candidate in range(start, end + 1):
        ok, bind_ip, _ = resolve_bind_ip(candidate, proto, preferred_ip)
        if ok:
            return candidate, bind_ip
    return None


def get_port_owners(port: int, proto: str = "udp") -> list[str]:
    """Probeer via netstat/tasklist processen te vinden die op een lokale poort luisteren."""
    if os.name != "nt":
        return []
    proto_norm = (proto or "udp").lower()
    if proto_norm not in ("tcp", "udp"):
        return []
    try:
        proc = subprocess.run(
            ["netstat", "-ano", "-p", proto_norm],
            capture_output=True,
            text=True,
            timeout=3.0,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return []

    pids: dict[str, list[str]] = {}
    pattern = re.compile(rf"^\s*{proto_norm.upper()}\s+(\S+:{int(port)})\s+\S+(?:\s+\S+)?\s+(\d+)\s*$", re.IGNORECASE)
    for line in (proc.stdout or "").splitlines():
        m = pattern.match(line)
        if m:
            addr, pid = m.group(1), m.group(2)
            pids.setdefault(pid, []).append(addr)

    owners: list[str] = []
    for pid, addrs in pids.items():
        proc_name = ""
        try:
            tl = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                capture_output=True,
                text=True,
                timeout=2.0,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            first_line = (tl.stdout or "").strip().splitlines()[0] if (tl.stdout or "").strip() else ""
            if first_line.startswith('"'):
                proc_name = first_line.split('","')[0].strip('"')
        except (OSError, subprocess.SubprocessError, IndexError):
            pass
        label = f"{proc_name} (PID {pid})" if proc_name else f"PID {pid}"
        owners.append(f"{', '.join(addrs)} -> {label}")
    return owners


def _parse_netsh_rule_fields(output: str) -> dict[str, str]:
    """Parse key: value velden uit spatie-opgevulde `netsh advfirewall` regeluitvoer."""
    fields: dict[str, str] = {}
    for line in (output or "").splitlines():
        m = re.match(r"^\s*([^:]+?)\s*:\s*(.+?)\s*$", line)
        if m:
            fields[m.group(1).strip().lower()] = m.group(2).strip()
    return fields


def check_windows_firewall_rules(payload_port: int) -> tuple[bool, list[str]]:
    """Controleer of de ToonRoot Windows Firewall-regels bestaan en de actieve payload-poort dekken."""
    if os.name != "nt":
        return True, []

    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    expected: list[tuple[str, str]] = [
        ("ToonRoot-DNS", "53"),
        ("ToonRoot-ServiceCenter", "31080"),
    ]
    if int(payload_port) != 31080:
        expected.append(("ToonRoot-Payload", str(int(payload_port))))
    issues: list[str] = []
    for rule_name, expected_port in expected:
        try:
            proc = subprocess.run(
                ["netsh", "advfirewall", "firewall", "show", "rule", f"name={rule_name}"],
                capture_output=True,
                text=True,
                timeout=2.0,
                check=False,
                creationflags=creationflags,
            )
        except (OSError, subprocess.SubprocessError):
            continue

        out = proc.stdout or ""
        if proc.returncode != 0 or not out.strip():
            issues.append(f"{rule_name} (poort {expected_port}) ontbreekt")
            continue

        fields = _parse_netsh_rule_fields(out)
        enabled_val = (fields.get("enabled") or fields.get("ingeschakeld") or "").lower()
        if enabled_val in ("no", "nee"):
            issues.append(f"{rule_name} staat uitgeschakeld")
            continue

        dir_val = (fields.get("direction") or fields.get("richting") or "").lower()
        if dir_val and dir_val not in ("in", "inkomend", "inbound"):
            issues.append(f"{rule_name} staat niet op inkomend verkeer ({dir_val})")
            continue

        action_val = (fields.get("action") or fields.get("actie") or "").lower()
        if action_val and action_val not in ("allow", "toestaan"):
            issues.append(f"{rule_name} blokkeert verkeer ({action_val})")
            continue

        if rule_name == "ToonRoot-Payload":
            port_field = (
                fields.get("localport")
                or fields.get("lokale poort")
                or fields.get("local port")
                or ""
            )
            port_haystack = port_field or out
            if port_field.lower() not in ("any", "alle") and not re.search(
                rf"\b{re.escape(expected_port)}\b", port_haystack
            ):
                issues.append(f"{rule_name} dekt huidige poort {expected_port} niet")

    return len(issues) == 0, issues


def is_windows_admin() -> bool:
    """Controleer of het huidige proces onder Windows met Administrator-rechten draait."""
    if os.name != "nt":
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


TOON_SSH_LEGACY_OPTIONS: tuple[tuple[str, str], ...] = (
    ("HostKeyAlgorithms", "+ssh-rsa"),
    ("KexAlgorithms", "+diffie-hellman-group14-sha1,diffie-hellman-group1-sha1"),
    ("MACs", "+hmac-sha1,hmac-md5"),
    ("Ciphers", "+aes128-cbc,3des-cbc"),
)
TOON_SSH_LEGACY_OPTS = " ".join(f"-o {k}={v}" for k, v in TOON_SSH_LEGACY_OPTIONS)


def _upsert_ssh_config_block(
    existing: str,
    begin_marker: str,
    end_marker: str,
    block_lines: list[str],
) -> str:
    block_text = "\n".join([begin_marker, *block_lines, end_marker])
    pattern = re.compile(
        rf"^{re.escape(begin_marker)}\r?\n.*?^{re.escape(end_marker)}\r?\n?",
        flags=re.MULTILINE | re.DOTALL,
    )
    if pattern.search(existing):
        return pattern.sub(block_text + "\n", existing, count=1)
    trimmed = existing.rstrip("\r\n")
    return f"{trimmed}\n\n{block_text}\n" if trimmed else f"{block_text}\n"


def _sanitize_ssh_host_tokens(hostnames: tuple[str, ...] | list[str]) -> list[str]:
    tokens: list[str] = []
    seen: set[str] = set()
    for raw in hostnames:
        h = (raw or "").strip()
        if not h or not re.match(r"^[A-Za-z0-9._-]+$", h):
            continue
        for candidate in (h, f"{h}.*") if "." not in h else (h,):
            low = candidate.lower()
            if low not in seen:
                seen.add(low)
                tokens.append(candidate)
    return tokens


def ensure_toon_ssh_config(
    hostnames: tuple[str, ...] | list[str] = ("toon",),
    ssh_dir: str | Path | None = None,
) -> Path:
    """Schrijf of ververs alleen een hostname-blok (zonder IP) voor Toon in ~/.ssh/config."""
    host_tokens = _sanitize_ssh_host_tokens(hostnames)
    if not host_tokens:
        raise ValueError("Geen geldige Toon-hostname opgegeven voor SSH-configuratie.")

    target_dir = Path(ssh_dir) if ssh_dir is not None else (Path(os.path.expanduser("~")) / ".ssh")
    target_dir.mkdir(parents=True, exist_ok=True)
    cfg_path = target_dir / "config"

    existing = cfg_path.read_text(encoding="utf-8", errors="replace") if cfg_path.is_file() else ""
    # Ruim eventuele oudere IP-gebonden blokken op zodat SSH-config uitsluitend op hostnamen werkt
    cleaned = re.sub(
        r"^# BEGIN TOON-ROOT \d+\.\d+\.\d+\.\d+\r?\n.*?^# END TOON-ROOT \d+\.\d+\.\d+\.\d+\r?\n*",
        "",
        existing,
        flags=re.MULTILINE | re.DOTALL,
    )
    legacy_lines = [f"    {k} {v}" for k, v in TOON_SSH_LEGACY_OPTIONS]
    updated = _upsert_ssh_config_block(
        cleaned,
        "# BEGIN TOON-ROOT-HOSTS",
        "# END TOON-ROOT-HOSTS",
        [f"Host {' '.join(host_tokens)}", "    User root", *legacy_lines],
    )

    tmp_path = cfg_path.with_name("config.tmp")
    tmp_path.write_text(updated, encoding="utf-8")
    tmp_path.replace(cfg_path)
    return cfg_path


@dataclass(frozen=True)
class ToonRootProof:
    """Gestructureerd bewijs uit live SSH-verificatie en pre-update veiligheidschecks."""

    toon_ip: str
    ssh_reachable: bool = False
    ssh_banner: str = ""
    root_login_ok: bool = False
    uid: str = ""
    arch: str = ""
    firmware: str = ""
    dropbear_running: bool = False
    tsc_installed: bool = False
    tsc_running: bool = False
    toonstore_installed: bool = False
    activated_persisted: bool = False
    iptables_22_persisted: bool = False
    root_free_kb: int = 0
    data_free_kb: int = 0
    internet_ok: bool | None = None
    tools_checked: bool = False
    missing_fw_tools: tuple[str, ...] = ()
    ip_fallback: str = "none"
    vpn_checked: bool = False
    vpn_total_ips: int = 0
    vpn_working_ip: str = ""
    vpn_working_count: int = 0
    vpn_dead_count: int = 0
    vpn_error: str = ""
    raw_output: str = ""
    error: str = ""


@dataclass(frozen=True)
class VpnEndpointProbeResult:
    """Resultaat van DNS-resolutie en TCP/443-bereikbaarheid van vpn.eneco.toon.eu."""

    checked: bool = False
    total_ips: int = 0
    working_ips: tuple[str, ...] = ()
    dead_ips: tuple[str, ...] = ()
    fastest_ip: str = ""
    error: str = ""


def probe_vpn_eneco_endpoints(
    host: str = "vpn.eneco.toon.eu",
    port: int = 443,
    timeout: float = 1.5,
    max_ips: int = 32,
) -> VpnEndpointProbeResult:
    """Resolveer vpn.eneco.toon.eu en test welke IP's echt op TCP/443 reageren."""
    try:
        infos = socket.getaddrinfo(host, int(port), socket.AF_INET, socket.SOCK_STREAM)
    except OSError as exc:
        return VpnEndpointProbeResult(checked=True, error=str(exc))

    unique_ips: list[str] = []
    seen: set[str] = set()
    for info in infos:
        sockaddr = info[4] if len(info) > 4 else ()
        ip = sockaddr[0] if sockaddr else ""
        if ip and is_valid_ipv4(ip) and ip not in seen:
            seen.add(ip)
            unique_ips.append(ip)
            if len(unique_ips) >= max(1, int(max_ips)):
                break

    if not unique_ips:
        return VpnEndpointProbeResult(checked=True, error=f"Geen IPv4-adressen gevonden voor {host}")

    def _test_ip(candidate_ip: str) -> tuple[str, bool, float]:
        t0 = time.monotonic()
        try:
            with socket.create_connection((candidate_ip, int(port)), timeout=float(timeout)):
                return candidate_ip, True, time.monotonic() - t0
        except OSError:
            return candidate_ip, False, float("inf")

    working: list[tuple[str, float]] = []
    dead: list[str] = []
    with ThreadPoolExecutor(max_workers=min(12, len(unique_ips)), thread_name_prefix="ToonVpnProbe") as pool:
        for ip_addr, ok, elapsed in pool.map(_test_ip, unique_ips):
            if ok:
                working.append((ip_addr, elapsed))
            else:
                dead.append(ip_addr)

    working.sort(key=lambda item: item[1])
    working_ips = tuple(ip_addr for ip_addr, _ in working)
    return VpnEndpointProbeResult(
        checked=True,
        total_ips=len(unique_ips),
        working_ips=working_ips,
        dead_ips=tuple(dead),
        fastest_ip=working_ips[0] if working_ips else "",
    )


def resolve_ssh_executable() -> str | None:
    """Zoek een bruikbare SSH-client op PATH of in standaard Windows OpenSSH-mappen."""
    found = shutil.which("ssh")
    if found:
        return found
    if os.name == "nt":
        sys_root = Path(os.environ.get("SystemRoot") or r"C:\Windows")
        for sub in ("System32", "Sysnative"):
            candidate = sys_root / sub / "OpenSSH" / "ssh.exe"
            if candidate.is_file():
                return str(candidate)
    return None


def probe_ssh_banner(toon_ip: str, port: int = 22, timeout: float = 3.0) -> tuple[bool, str]:
    """Controleer of TCP-poort 22 openstaat op Toon en lees de SSH-banner."""
    ip = (toon_ip or "").strip()
    if not is_valid_ipv4(ip):
        return False, "Ongeldig IPv4-adres"
    try:
        with socket.create_connection((ip, int(port)), timeout=float(timeout)) as sock:
            sock.settimeout(float(timeout))
            raw = sock.recv(256)
        banner = raw.decode("utf-8", errors="replace").strip()
        if not banner:
            return True, "TCP/22 open (lege SSH-banner)"
        return True, banner.splitlines()[0]
    except OSError as exc:
        return False, str(exc)


def _build_toon_probe_script(*, check_internet: bool = False) -> str:
    # Dropbear 2014.66 wijst exec-commando's > 1024 bytes af (MAX_CMD_LEN), houd ruim onder 960 bytes.
    lines = [
        "echo UID=$(id -u)",
        "grep -q nxt /etc/opkg/arch.conf 2>/dev/null&&A=nxt||A=qb2;echo ARCH=$A",
        "V=$(opkg list-installed \"base-$A-*\" 2>/dev/null|awk '/ - [0-9]/{split($3,a,\"-\");print a[1];exit}')",
        "[ \"$V\" ]||V=$(awk -F'[<>]' '/<version>/{print $3;exit}' /HCBv2/etc/qmf_release.xml 2>/dev/null)",
        "echo VER=${V:-unknown}",
        "ps|awk '/[d]ropbear/&&!d{print \"DROPBEAR=\"$0;d=1}/[t]sc/&&!t{print \"TSC_PROC=\"$0;t=1}'",
        "y(){ \"$@\">/dev/null 2>&1&&echo yes||echo no;}",
        "echo TSC_BIN=$(y test -x /usr/bin/tsc)",
        "echo TOONSTORE=$(y test -e /qmf/qml/apps/toonstore)",
        "echo ACTIVATED=$(y grep -q '<activated> *1' /qmf/config/config_happ_scsync.xml)",
        "echo IPTABLES_22=$(y grep -q 'dport 22 -j ACCEPT' /etc/default/iptables.conf)",
        "df -Pk / /mnt/data 2>/dev/null|awk 'NR==2{r=$4}NR==3{d=$4}END{print \"ROOT_FREE_KB=\"r\"\\nDATA_FREE_KB=\"(d?d:r)}'",
    ]
    if check_internet:
        lines.append(
            "curl -fNks -m6 -I https://raw.githubusercontent.com/ToonSoftwareCollective/update-rooted/main/update-rooted.sh>/dev/null&&echo INET=ok||echo INET=fail"
        )
    return ";".join(lines)


def _build_toon_fw_tools_probe_script() -> str:
    """Controleer apart (<<1024B) welke update-rooted.sh-commando's (en ip-fallback) op Toon aanwezig zijn."""
    return (
        "export PATH=/usr/local/sbin:/usr/sbin:/sbin:/usr/local/bin:/usr/bin:/bin;"
        "M=\"\";for c in ip openvpn iptables wget unzip curl awk;do "
        "type $c>/dev/null 2>&1||M=\"$M $c\";done;echo MISSING_TOOLS=${M# };"
        "F=none;if busybox ip route>/dev/null 2>&1;then F=busybox;"
        "elif type route>/dev/null 2>&1;then F=route;fi;echo IP_FALLBACK=$F"
    )


def _safe_int(raw: str) -> int:
    try:
        return int((raw or "").strip())
    except ValueError:
        return 0


def _to_windows_short_path(path: Path) -> str:
    """Converteer Windows-pad naar spatievrij 8.3-kort pad indien beschikbaar."""
    raw = str(path)
    if os.name != "nt":
        return raw
    try:
        get_short = ctypes.windll.kernel32.GetShortPathNameW
        buf = ctypes.create_unicode_buffer(max(260, len(raw) + 32))
        rc = get_short(raw, buf, len(buf))
        if 0 < rc < len(buf) and buf.value:
            return buf.value
    except Exception:
        pass
    return raw


def run_toon_ssh_probe(
    toon_ip: str,
    *,
    check_internet: bool = False,
    check_vpn: bool = False,
    timeout: float = 10.0,
) -> ToonRootProof:
    """Log niet-interactief als root in op Toon (met wachtwoord 'toon') en verzamel bewijs."""
    ip = (toon_ip or "").strip()
    if not is_valid_ipv4(ip):
        return ToonRootProof(toon_ip=ip, error=f"Ongeldig Toon IPv4-adres: '{toon_ip}'")

    banner_ok, banner = probe_ssh_banner(ip, port=22, timeout=min(3.5, float(timeout)))
    if not banner_ok:
        return ToonRootProof(
            toon_ip=ip,
            ssh_reachable=False,
            ssh_banner=banner,
            error=f"Poort 22 (SSH) op {ip} niet bereikbaar: {banner}",
        )

    ssh_exe = resolve_ssh_executable()
    if not ssh_exe:
        return ToonRootProof(
            toon_ip=ip,
            ssh_reachable=True,
            ssh_banner=banner,
            error=(
                "Geen SSH-client ('ssh') gevonden in PATH of Windows System32\\OpenSSH. "
                "Schakel 'OpenSSH Client' in via Windows Instellingen -> Apps -> Optionele onderdelen."
            ),
        )

    remote_script = _build_toon_probe_script(check_internet=check_internet)
    null_known_hosts = "NUL" if os.name == "nt" else "/dev/null"
    base_ssh_cmd = [
        ssh_exe,
        "-o",
        "StrictHostKeyChecking=no",
        "-o",
        f"UserKnownHostsFile={null_known_hosts}",
        "-o",
        "BatchMode=no",
        "-o",
        "ConnectTimeout=5",
        "-o",
        "NumberOfPasswordPrompts=1",
    ]
    for opt_k, opt_v in TOON_SSH_LEGACY_OPTIONS:
        base_ssh_cmd.extend(["-o", f"{opt_k}={opt_v}"])
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    tools_checked = False
    missing_fw_tools: tuple[str, ...] = ()
    ip_fallback = "none"

    def _run_ssh_command(env_map: dict[str, str], script_text: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [*base_ssh_cmd, f"root@{ip}", script_text],
            env=env_map,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=float(timeout),
            check=False,
            creationflags=creationflags,
        )

    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            if os.name == "nt":
                askpass = Path(tmpdir) / "askpass.bat"
                askpass.write_text("@echo off\r\necho toon\r\n", encoding="ascii")
                askpass_env = _to_windows_short_path(askpass)
            else:
                askpass = Path(tmpdir) / "askpass.sh"
                askpass.write_text("#!/bin/sh\necho toon\n", encoding="utf-8")
                os.chmod(askpass, 0o700)
                askpass_env = str(askpass)

            env = dict(
                os.environ,
                SSH_ASKPASS=askpass_env,
                SSH_ASKPASS_REQUIRE="force",
                DISPLAY="dummy:0",
            )
            proc = _run_ssh_command(env, remote_script)
            stdout = proc.stdout or ""
            stderr = (proc.stderr or "").strip()
            kv: dict[str, str] = {}
            for line in stdout.splitlines():
                if "=" in line:
                    k, v = line.split("=", 1)
                    kv[k.strip()] = v.strip()

            uid_val = kv.get("UID", "")
            root_ok = proc.returncode == 0 and uid_val == "0"
            if root_ok and check_internet:
                tools_proc = _run_ssh_command(env, _build_toon_fw_tools_probe_script())
                if tools_proc.returncode == 0 and tools_proc.stdout:
                    for line in tools_proc.stdout.splitlines():
                        if line.startswith("MISSING_TOOLS="):
                            tools_checked = True
                            raw_missing = line.split("=", 1)[1].strip()
                            missing_fw_tools = tuple(tok for tok in raw_missing.split() if tok)
                        elif line.startswith("IP_FALLBACK="):
                            fb_val = line.split("=", 1)[1].strip()
                            if fb_val in ("none", "busybox", "route"):
                                ip_fallback = fb_val
    except (OSError, subprocess.SubprocessError) as exc:
        return ToonRootProof(
            toon_ip=ip,
            ssh_reachable=True,
            ssh_banner=banner,
            error=f"Kon Windows ssh niet uitvoeren: {exc}",
        )

    err_msg = ""
    if not root_ok:
        err_msg = stderr or f"SSH gaf code {proc.returncode} (uid={uid_val or '?'})"

    inet_val = kv.get("INET")
    inet_bool = None if inet_val is None else (inet_val == "ok")

    vpn_res = VpnEndpointProbeResult()
    if root_ok and check_internet and check_vpn:
        vpn_res = probe_vpn_eneco_endpoints()

    return ToonRootProof(
        toon_ip=ip,
        ssh_reachable=True,
        ssh_banner=banner,
        root_login_ok=root_ok,
        uid=uid_val,
        arch=kv.get("ARCH", ""),
        firmware=kv.get("VER", ""),
        dropbear_running=bool(kv.get("DROPBEAR")),
        tsc_installed=(kv.get("TSC_BIN") == "yes"),
        tsc_running=bool(kv.get("TSC_PROC")),
        toonstore_installed=(kv.get("TOONSTORE") == "yes"),
        activated_persisted=(kv.get("ACTIVATED") == "yes"),
        iptables_22_persisted=(kv.get("IPTABLES_22") == "yes"),
        root_free_kb=_safe_int(kv.get("ROOT_FREE_KB", "")),
        data_free_kb=_safe_int(kv.get("DATA_FREE_KB", "")),
        internet_ok=inet_bool,
        tools_checked=tools_checked,
        missing_fw_tools=missing_fw_tools,
        ip_fallback=ip_fallback,
        vpn_checked=vpn_res.checked,
        vpn_total_ips=vpn_res.total_ips,
        vpn_working_ip=vpn_res.fastest_ip,
        vpn_working_count=len(vpn_res.working_ips),
        vpn_dead_count=len(vpn_res.dead_ips),
        vpn_error=vpn_res.error,
        raw_output=stdout.strip(),
        error=err_msg,
    )
