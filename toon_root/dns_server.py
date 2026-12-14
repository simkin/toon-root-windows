"""Lichtgewicht lokale UDP DNS-server met RFC 1035 codec (geen externe dependencies)."""

from __future__ import annotations

import ipaddress
import socket
import struct
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Callable

QTYPE_A = 1
QTYPE_AAAA = 28
QTYPE_ANY = 255
QCLASS_IN = 1

RCODE_NOERROR = 0
RCODE_SERVFAIL = 2
RCODE_NXDOMAIN = 3

BLOCKED_DOMAINS = frozenset({"iot.eu-west-1.amazonaws.com", "iot.amazonaws.com"})
INTERCEPT_DOMAIN = "feed.hae.int"
SHORT_PAYLOAD_DOMAIN = "r.t"
INTERCEPT_DOMAINS = frozenset({INTERCEPT_DOMAIN, SHORT_PAYLOAD_DOMAIN})
TOON_TELEMETRY_DOMAINS = frozenset({"toon.eu", "quby.nl", "hae.int", "quby.io"})
ISOLATED_TOON_CLOUD_DOMAINS = frozenset(
    {
        "vpn.eneco.toon.eu",
        "eneco.bd.toon.eu",
        "bd.toon.eu",
        "datalab.toon.eu",
        "api.quby.io",
        "quby.count.ly",
    }
)


def _strip_local_search_suffix(host: str) -> str:
    clean = (host or "").rstrip(".").lower()
    for suffix in (".lan", ".local", ".home"):
        if clean.endswith(suffix):
            return clean[: -len(suffix)]
    return clean


def is_intercept_domain(qname: str) -> bool:
    """Controleer of een domeinnaam feed.hae.int of r.t (incl. lokale search-suffix zoals .lan) is."""
    host = _strip_local_search_suffix(qname)
    return host in INTERCEPT_DOMAINS or host.startswith(f"{SHORT_PAYLOAD_DOMAIN}.")


def is_blocked_domain(qname: str) -> bool:
    """Controleer of een domeinnaam exact of als subdomein onder BLOCKED_DOMAINS valt."""
    host = (qname or "").rstrip(".").lower()
    return any(host == dom or host.endswith(f".{dom}") for dom in BLOCKED_DOMAINS)


def is_toon_telemetry_domain(qname: str) -> bool:
    """Controleer of een domeinnaam bij Toon/Quby hoort (bijv. vpn.eneco.toon.eu of ping.quby.nl)."""
    host = _strip_local_search_suffix(qname)
    if not host:
        return False
    return any(host == dom or host.endswith(f".{dom}") for dom in TOON_TELEMETRY_DOMAINS)


def is_isolated_toon_cloud_domain(qname: str) -> bool:
    """Controleer of een domeinnaam een Toon-VPN/cloud-endpoint is dat lokaal geïsoleerd moet worden."""
    host = _strip_local_search_suffix(qname)
    if not host:
        return False
    return any(host == dom or host.endswith(f".{dom}") for dom in ISOLATED_TOON_CLOUD_DOMAINS)


def is_self_loop_upstream(
    listen_ip: str,
    upstream_dns: str,
    target_ip: str = "",
    local_ips: tuple[str, ...] | list[str] | None = None,
) -> bool:
    """Detecteer of doorsturen naar upstream_dns een DNS-lus naar deze server zelf oplevert."""
    up = (upstream_dns or "").strip()
    listen = (listen_ip or "").strip()
    target = (target_ip or "").strip()
    if not up:
        return True
    if up == listen:
        return True
    if listen == "0.0.0.0":
        candidates = {"127.0.0.1"}
        if target:
            candidates.add(target)
        if local_ips:
            candidates.update(ip.strip() for ip in local_ips if ip and ip.strip())
        return up in candidates
    return False


@dataclass(frozen=True)
class DnsQuery:
    """Geparste DNS-vraag uit een UDP-pakket."""

    tx_id: int
    flags: int
    qname: str
    qtype: int
    qclass: int
    question_end: int


def _qtype_label(qtype: int) -> str:
    return {
        QTYPE_A: "A",
        QTYPE_AAAA: "AAAA",
        2: "NS",
        5: "CNAME",
        12: "PTR",
        15: "MX",
        16: "TXT",
        QTYPE_ANY: "ANY",
    }.get(qtype, f"TYPE{qtype}")


def parse_dns_query(packet: bytes) -> DnsQuery:
    """Parse een standaard DNS-querypakket volgens RFC 1035."""
    if len(packet) < 12:
        raise ValueError("DNS-pakket is korter dan 12 bytes.")

    tx_id, flags, qdcount, _, _, _ = struct.unpack("!HHHHHH", packet[:12])
    if qdcount < 1:
        raise ValueError("DNS-pakket bevat geen vraagsectie.")

    labels: list[str] = []
    offset = 12
    visited_limit = len(packet)
    while True:
        if offset >= visited_limit:
            raise ValueError("DNS-qname is afgekapt.")
        length = packet[offset]
        offset += 1
        if length == 0:
            break
        if length >= 64:
            raise ValueError("Onverwachte DNS-compressiepointer in query-vraag.")
        if offset + length > visited_limit:
            raise ValueError("DNS-label overschrijdt pakketlengte.")
        labels.append(packet[offset : offset + length].decode("ascii", errors="replace"))
        offset += length

    if offset + 4 > len(packet):
        raise ValueError("DNS-vraagtype/klasse ontbreekt.")
    qtype, qclass = struct.unpack("!HH", packet[offset : offset + 4])
    offset += 4

    qname = ".".join(labels).lower()
    return DnsQuery(
        tx_id=tx_id,
        flags=flags,
        qname=qname,
        qtype=qtype,
        qclass=qclass,
        question_end=offset,
    )


def _response_flags(request_flags: int, rcode: int, authoritative: bool = True) -> int:
    rd = request_flags & 0x0100
    aa = 0x0400 if authoritative else 0
    ra = 0x0080
    return 0x8000 | aa | rd | ra | (rcode & 0x000F)


def build_a_reply(packet: bytes, query: DnsQuery, target_ip: str, ttl: int = 30) -> bytes:
    """Bouw een DNS-antwoordpakket met één IPv4 A-record."""
    rdata = ipaddress.IPv4Address(target_ip).packed
    header = struct.pack(
        "!HHHHHH",
        query.tx_id,
        _response_flags(query.flags, RCODE_NOERROR, authoritative=True),
        1,
        1,
        0,
        0,
    )
    question = packet[12 : query.question_end]
    answer = struct.pack("!HHHIH", 0xC00C, QTYPE_A, QCLASS_IN, ttl, 4) + rdata
    return header + question + answer


def build_empty_reply(packet: bytes, query: DnsQuery, rcode: int = RCODE_NOERROR) -> bytes:
    """Bouw een DNS-antwoordpakket zonder answer-records (bijv. NOERROR of SERVFAIL)."""
    header = struct.pack(
        "!HHHHHH",
        query.tx_id,
        _response_flags(query.flags, rcode, authoritative=(rcode == RCODE_NOERROR)),
        1,
        0,
        0,
        0,
    )
    question = packet[12 : query.question_end]
    return header + question


class LocalDNSServer:
    """UDP DNS-server: stuurt feed.hae.int/r.t naar target_ip, isoleert AWS IoT & Toon-cloud, forwardt overige queries."""

    def __init__(
        self,
        listen_ip: str,
        target_ip: str,
        upstream_dns: str,
        log_fn: Callable[[str], None],
        on_toon_ip_fn: Callable[[str], None],
        listen_port: int = 53,
        upstream_timeout: float = 2.0,
        on_feed_hit_fn: Callable[[str], None] | None = None,
        on_aws_iot_fn: Callable[[str, str], None] | None = None,
        on_toon_other_dns_fn: Callable[[str, str], None] | None = None,
        local_ips: tuple[str, ...] | list[str] | None = None,
        isolate_toon_cloud: bool = True,
    ):
        self.listen_ip = listen_ip
        self.listen_port = int(listen_port)
        self.target_ip = target_ip
        self.upstream_dns = upstream_dns
        self.upstream_timeout = float(upstream_timeout)
        self.isolate_toon_cloud = bool(isolate_toon_cloud)
        self.log = log_fn
        self.on_toon_ip = on_toon_ip_fn
        self.on_feed_hit = on_feed_hit_fn
        self.on_aws_iot = on_aws_iot_fn
        self.on_toon_other_dns = on_toon_other_dns_fn
        if local_ips is not None:
            self.local_ips = tuple(ip for ip in local_ips if ip)
        elif listen_ip == "0.0.0.0":
            try:
                host_ips = {
                    info[4][0]
                    for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
                    if info and info[4]
                }
                self.local_ips = tuple(sorted(host_ips))
            except OSError:
                self.local_ips = ()
        else:
            self.local_ips = ()

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._forward_pool: ThreadPoolExecutor | None = None
        self._bound_port: int | None = None
        self._seen_clients: set[str] = set()
        self._logged_fwd: dict[tuple[str, str, int, str], float] = {}
        self._stats = {"total": 0, "feed": 0, "blocked": 0, "forwarded": 0, "errors": 0}

    @property
    def bound_port(self) -> int | None:
        with self._lock:
            return self._bound_port

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    def get_stats(self) -> dict[str, int]:
        with self._lock:
            return dict(self._stats)

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._seen_clients.clear()
            self._logged_fwd.clear()
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                sock.settimeout(0.5)
                sock.bind((self.listen_ip, self.listen_port))
                self._bound_port = sock.getsockname()[1]
            except OSError:
                sock.close()
                raise

            self._sock = sock
            self._forward_pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="ToonDnsFwd")
            self._thread = threading.Thread(
                target=self._serve,
                name="ToonLocalDNSServer",
                daemon=True,
            )
            self._thread.start()

        self.log(
            f"DNS gestart op {self.listen_ip}:{self._bound_port} -> {INTERCEPT_DOMAIN} en {SHORT_PAYLOAD_DOMAIN} wijzen naar {self.target_ip}"
        )

    def stop(self) -> None:
        with self._lock:
            self._stop_event.set()
            sock = self._sock
            thread = self._thread
            pool = self._forward_pool
            self._sock = None
            self._thread = None
            self._forward_pool = None
            self._bound_port = None

        if sock is not None:
            try:
                sock.close()
            except OSError as exc:
                self.log(f"Waarschuwing bij sluiten DNS-socket: {exc}")

        if pool is not None:
            try:
                pool.shutdown(wait=False, cancel_futures=True)
            except Exception:
                pass

        if thread is not None and thread.is_alive() and threading.current_thread() is not thread:
            thread.join(timeout=2.0)

        self.log("DNS-server gestopt.")

    def _forward_query(self, raw_data: bytes) -> bytes | None:
        if is_self_loop_upstream(self.listen_ip, self.upstream_dns, self.target_ip, local_ips=self.local_ips):
            self.log(
                f"DNS upstream geblokkeerd ({self.upstream_dns}): zou naar deze DNS-server zelf doorsturen."
            )
            return None
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as fwd:
                fwd.settimeout(self.upstream_timeout)
                fwd.sendto(raw_data, (self.upstream_dns, 53))
                resp, _ = fwd.recvfrom(4096)
                return resp
        except OSError as exc:
            self.log(f"DNS upstream-fout ({self.upstream_dns}): {exc}")
            return None

    def _safe_sendto(self, payload: bytes, addr: tuple[str, int]) -> None:
        sock = self._sock
        if sock is None or self._stop_event.is_set():
            return
        try:
            sock.sendto(payload, addr)
        except OSError as exc:
            if not self._stop_event.is_set():
                self.log(f"DNS verzendfout naar {addr[0]}:{addr[1]}: {exc}")

    def _inc_stat(self, key: str) -> None:
        with self._lock:
            self._stats[key] = self._stats.get(key, 0) + 1

    def _should_log_throttled(self, client_ip: str, qname: str, qtype: int, tag: str) -> bool:
        if client_ip in ("127.0.0.1", self.target_ip):
            return False
        now = time.monotonic()
        key = (client_ip, qname, qtype, tag)
        with self._lock:
            last_ts = self._logged_fwd.get(key, 0.0)
            if now - last_ts >= 30.0:
                self._logged_fwd[key] = now
                return True
        return False

    def _notify_toon_other_dns(self, client_ip: str, qname: str) -> None:
        if self.on_toon_other_dns is None:
            return
        try:
            self.on_toon_other_dns(client_ip, qname)
        except Exception:
            pass

    def _process_packet(self, data: bytes, client_ip: str) -> bytes | None:
        self._inc_stat("total")
        try:
            query = parse_dns_query(data)
            qname = query.qname
            qtype_str = _qtype_label(query.qtype)

            if is_intercept_domain(qname):
                self._inc_stat("feed")
                is_new_client = False
                with self._lock:
                    if client_ip not in self._seen_clients:
                        self._seen_clients.add(client_ip)
                        is_new_client = True
                if is_new_client:
                    self.on_toon_ip(client_ip)
                if qname == INTERCEPT_DOMAIN and self.on_feed_hit is not None:
                    self.on_feed_hit(client_ip)

                if query.qtype in (QTYPE_A, QTYPE_ANY):
                    self.log(f"DNS {client_ip} -> {qname} ({qtype_str}) => {self.target_ip}")
                    return build_a_reply(data, query, self.target_ip, ttl=30)
                self.log(f"DNS {client_ip} -> {qname} ({qtype_str}) => leeg NOERROR")
                return build_empty_reply(data, query, rcode=RCODE_NOERROR)

            if is_blocked_domain(qname):
                self._inc_stat("blocked")
                if self.on_aws_iot is not None:
                    try:
                        self.on_aws_iot(client_ip, qname)
                    except Exception:
                        pass
                if query.qtype in (QTYPE_A, QTYPE_ANY):
                    self.log(f"DNS {client_ip} -> {qname} ({qtype_str}) => 0.0.0.0 (geblokkeerd)")
                    return build_a_reply(data, query, "0.0.0.0", ttl=30)
                self.log(f"DNS {client_ip} -> {qname} ({qtype_str}) => leeg NOERROR (geblokkeerd)")
                return build_empty_reply(data, query, rcode=RCODE_NOERROR)

            if self.isolate_toon_cloud and is_isolated_toon_cloud_domain(qname):
                self._inc_stat("blocked")
                should_log_iso = self._should_log_throttled(client_ip, qname, query.qtype, "isolated")
                if should_log_iso:
                    self._notify_toon_other_dns(client_ip, qname)
                if query.qtype in (QTYPE_A, QTYPE_ANY):
                    if should_log_iso:
                        self.log(f"DNS {client_ip} -> {qname} ({qtype_str}) => 0.0.0.0 (Toon-cloud/VPN geïsoleerd)")
                    return build_a_reply(data, query, "0.0.0.0", ttl=30)
                if should_log_iso:
                    self.log(f"DNS {client_ip} -> {qname} ({qtype_str}) => leeg NOERROR (Toon-cloud/VPN geïsoleerd)")
                return build_empty_reply(data, query, rcode=RCODE_NOERROR)

            forwarded = self._forward_query(data)
            outcome = "ok" if forwarded is not None else "fail"
            should_log_fwd = self._should_log_throttled(client_ip, qname, query.qtype, outcome)
            if should_log_fwd and is_toon_telemetry_domain(qname):
                self._notify_toon_other_dns(client_ip, qname)

            if forwarded is not None:
                self._inc_stat("forwarded")
                if should_log_fwd:
                    self.log(f"DNS {client_ip} -> {qname} ({qtype_str}) => doorgestuurd naar {self.upstream_dns}")
                return forwarded

            self._inc_stat("errors")
            if should_log_fwd:
                self.log(f"DNS {client_ip} -> {qname} ({qtype_str}) => SERVFAIL (upstream {self.upstream_dns} onbereikbaar)")
            return build_empty_reply(data, query, rcode=RCODE_SERVFAIL)
        except Exception as exc:
            self._inc_stat("errors")
            self.log(f"DNS parse-fout van {client_ip}: {exc}")
            return None

    def _handle_and_reply(self, data: bytes, addr: tuple[str, int]) -> None:
        reply = self._process_packet(data, addr[0])
        if reply is not None:
            self._safe_sendto(reply, addr)

    def _serve(self) -> None:
        while not self._stop_event.is_set():
            sock = self._sock
            if sock is None:
                break
            try:
                data, addr = sock.recvfrom(4096)
            except socket.timeout:
                continue
            except ConnectionResetError:
                # Op Windows kan ICMP Port Unreachable WSAECONNRESET veroorzaken op een UDP-socket.
                continue
            except OSError as exc:
                if not self._stop_event.is_set():
                    self.log(f"DNS-socket gestopt door fout: {exc}")
                break

            needs_forward = False
            try:
                q = parse_dns_query(data)
                needs_forward = (
                    not is_intercept_domain(q.qname)
                    and not is_blocked_domain(q.qname)
                    and not (self.isolate_toon_cloud and is_isolated_toon_cloud_domain(q.qname))
                )
            except Exception:
                needs_forward = False

            pool = self._forward_pool
            if needs_forward and pool is not None:
                try:
                    pool.submit(self._handle_and_reply, data, addr)
                    continue
                except RuntimeError:
                    pass

            self._handle_and_reply(data, addr)
