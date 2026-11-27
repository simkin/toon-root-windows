"""HTTP-servers voor het fake Service Center (31080) en payload-distributie."""

from __future__ import annotations

import os
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable

import requests

from toon_root.protocol import (
    make_activation_info_response,
    make_check_firmware,
    make_register_response,
    make_token_body,
    make_upgrade_response,
    parse_boxtalk_xml,
)

MAX_REQUEST_BODY_BYTES = 1_048_576  # 1 MiB
PAYLOAD_BASE_URL_TOKEN = "__PAYLOAD_BASE_URL__"
ASSETS_DIR = Path(__file__).resolve().parent / "assets"
CACHE_DIR = Path(os.path.expanduser("~")) / ".toon_root_cache"
RESOURCE_ZIP_RE = re.compile(r"^resources-(qb2|nxt)-\d+\.\d+\.\d+\.zip$")
RESOURCE_UPSTREAM_BASE = "https://raw.githubusercontent.com/ToonSoftwareCollective/resourcefiles/main"
BUNDLED_ASSETS: dict[str, str] = {
    "dropbear_2014.66-r0_cortexa9hf-vfp-neon.ipk": "application/octet-stream",
    "dropbear_2015.71-r0_qb2.ipk": "application/octet-stream",
    "toon_apply_root.sh": "text/x-shellscript; charset=utf-8",
    "tsc_helper.sh": "text/x-shellscript; charset=utf-8",
    "toonstore.tar.gz": "application/gzip",
    "toonstore-version.txt": "text/plain; charset=utf-8",
    "freetoon.tar.gz": "application/gzip",
    "freetoon-version.txt": "text/plain; charset=utf-8",
    "retoon.tar.gz": "application/gzip",
    "retoon-version.txt": "text/plain; charset=utf-8",
    "cacert.pem": "application/x-pem-file",
}


class _ReusableDaemonHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


class ToonRootRuntime:
    """Beheert de fake Service Center HTTP-server (31080) en payload HTTP-server."""

    def __init__(
        self,
        laptop_ip: str,
        payload_port: int,
        payload_cmd: str,
        log_fn: Callable[[str], None],
        status_fn: Callable[[str], None],
        on_event_fn: Callable[[str, str], None] | None = None,
        listen_ip: str = "0.0.0.0",
        service_center_port: int = 31080,
        payload_listen_ip: str | None = None,
    ):
        self.laptop_ip = laptop_ip
        self.payload_port = int(payload_port)
        self.payload_cmd = payload_cmd
        self.listen_ip = listen_ip
        self.payload_listen_ip = payload_listen_ip or listen_ip
        self.service_center_port = int(service_center_port)
        self.log = log_fn
        self.set_status = status_fn
        self.on_event = on_event_fn

        self._lock = threading.Lock()
        self._commonname = ""
        self._payload_delivered = False
        self._upgrade_sent = False
        self._sc_server: ThreadingHTTPServer | None = None
        self._pl_server: ThreadingHTTPServer | None = None
        self._sc_thread: threading.Thread | None = None
        self._pl_thread: threading.Thread | None = None

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._sc_server is not None and self._pl_server is not None

    def update_payload_cmd(self, payload_cmd: str) -> None:
        """Werk het payload-script live bij terwijl de server draait."""
        with self._lock:
            self.payload_cmd = payload_cmd

    @property
    def commonname(self) -> str:
        with self._lock:
            return self._commonname

    @property
    def payload_delivered(self) -> bool:
        with self._lock:
            return self._payload_delivered

    @property
    def upgrade_sent(self) -> bool:
        with self._lock:
            return self._upgrade_sent

    @property
    def bound_sc_port(self) -> int | None:
        with self._lock:
            return self._sc_server.server_port if self._sc_server else None

    @property
    def bound_payload_port(self) -> int | None:
        with self._lock:
            return self._pl_server.server_port if self._pl_server else None

    def _emit_event(self, event_name: str, detail: str = "") -> None:
        if self.on_event is not None:
            self.on_event(event_name, detail)

    def _update_commonname(self, cn: str) -> str:
        with self._lock:
            if cn:
                self._commonname = cn
            return self._commonname

    def _mark_upgrade_sent(self) -> None:
        with self._lock:
            self._upgrade_sent = True

    def _mark_payload_delivered(self) -> None:
        with self._lock:
            self._payload_delivered = True

    def dispatch_service_center(
        self,
        method: str,
        path: str,
        body: str,
        client_ip: str,
        is_selftest: bool = False,
    ) -> tuple[int, str, bytes]:
        """Verwerk een Service Center HTTP-request en retourneer (status_code, content_type, body)."""
        if method == "GET":
            if "device-token-service" in path:
                if not is_selftest:
                    self.log(f"31080 GET {path} -> fake JWT")
                    self._emit_event("token_requested", client_ip)
                return 200, "application/json", make_token_body().encode("utf-8")
            if not is_selftest:
                self.log(f"31080 GET {path} -> 200 {{}}")
            return 200, "application/json", b"{}"

        if method == "PUT":
            if not is_selftest:
                self.log(f"31080 PUT {path} -> 200 {{}}")
            return 200, "application/json", b"{}"

        if method == "DELETE":
            if not is_selftest:
                self.log(f"31080 DELETE {path} -> 200")
            return 200, "application/octet-stream", b""

        # POST
        if "device-token-service" in path:
            if not is_selftest:
                self.log(f"31080 POST {path} -> token refresh")
                self._emit_event("token_requested", client_ip)
            return 200, "application/json", make_token_body().encode("utf-8")

        parsed_cn, rid, action = parse_boxtalk_xml(body)
        cn = parsed_cn if is_selftest else self._update_commonname(parsed_cn)
        effective_payload_port = self.bound_payload_port or self.payload_port

        if "getInformationForActivationCode" in body:
            resp = make_activation_info_response(cn, rid).encode("utf-8")
            if not is_selftest:
                self.log("31080 ACTIVATIE: getInformationForActivationCode -> Success")
                self._emit_event("activation_info", cn or client_ip)
            return 200, "application/xml; charset=utf-8", resp

        if "RegisterQuby" in body:
            resp = make_register_response(cn, rid).encode("utf-8")
            if not is_selftest:
                self.log("31080 ACTIVATIE: RegisterQuby -> Success (herstart Toon indien nodig)")
                self._emit_event("register_quby", cn or client_ip)
            return 200, "application/xml; charset=utf-8", resp

        if "GetUpgrade" in body:
            resp = make_upgrade_response(cn, rid, self.laptop_ip, effective_payload_port).encode("utf-8")
            if not is_selftest:
                self._mark_upgrade_sent()
                self.log(
                    f"31080 >>> GetUpgrade ontvangen! Payload-URL: "
                    f"http://{self.laptop_ip}:{effective_payload_port}/payload.sh"
                )
                self.set_status("GetUpgrade verstuurd — wacht tot Toon payload ophaalt...")
                self._emit_event("upgrade_sent", cn or client_ip)
            return 200, "application/xml; charset=utf-8", resp

        if "action class" in body or "<u:" in body or action != "unknown":
            resp = make_check_firmware(cn).encode("utf-8")
            if not is_selftest:
                self.log(f"31080 Boxtalk ({action}) -> CheckFirmwareUpdate 99.99.99")
                self._emit_event("boxtalk", action)
            return 200, "application/xml; charset=utf-8", resp

        if not is_selftest:
            self.log(f"31080 POST {path} -> 200 {{}}")
        return 200, "application/json", b"{}"

    def render_payload_script(self) -> str:
        """Normaliseer regeleindes naar Unix LF en vul de actieve payload-URL in."""
        with self._lock:
            raw_cmd = self.payload_cmd
            port_used = self._pl_server.server_port if self._pl_server else self.payload_port
            host = self.laptop_ip
        base_url = f"http://{host}:{port_used}"
        normalized = raw_cmd.replace("\r\n", "\n").replace("\r", "\n").rstrip()
        return normalized.replace(PAYLOAD_BASE_URL_TOKEN, base_url) + "\n"

    def _resolve_or_cache_resource_zip(self, asset_name: str) -> bytes | None:
        """Zoek resources-<arch>-<ver>.zip lokaal (assets/cache) of haal eenmalig op via laptop."""
        for base_dir in (ASSETS_DIR, CACHE_DIR):
            candidate = base_dir / asset_name
            if candidate.is_file():
                try:
                    return candidate.read_bytes()
                except OSError:
                    pass

        try:
            resp = requests.get(f"{RESOURCE_UPSTREAM_BASE}/{asset_name}", timeout=15.0)
            if resp.status_code == 200 and resp.content.startswith(b"PK"):
                try:
                    CACHE_DIR.mkdir(parents=True, exist_ok=True)
                    tmp_path = CACHE_DIR / f"{asset_name}.tmp"
                    tmp_path.write_bytes(resp.content)
                    tmp_path.replace(CACHE_DIR / asset_name)
                except OSError:
                    pass
                self.log(f"Firmware-resource lokaal gecachet op laptop: {asset_name}")
                return resp.content
        except requests.RequestException:
            pass
        return None

    def build_payload_response(self, path: str) -> tuple[int, str, bytes, str | None]:
        """Bouw HTTP-response voor /payload.sh of lokaal gebundelde /assets/* bestanden."""
        clean_path = (path or "/").split("?", 1)[0]
        if clean_path.startswith("/assets/"):
            asset_name = clean_path[len("/assets/") :]
            if RESOURCE_ZIP_RE.match(asset_name):
                zip_bytes = self._resolve_or_cache_resource_zip(asset_name)
                if zip_bytes is None:
                    return 404, "text/plain; charset=utf-8", b"Resource ZIP Not Found", asset_name
                return 200, "application/zip", zip_bytes, asset_name

            ctype = BUNDLED_ASSETS.get(asset_name)
            asset_path = ASSETS_DIR / asset_name
            if not ctype or not asset_path.is_file():
                return 404, "text/plain; charset=utf-8", b"Asset Not Found", asset_name
            try:
                data = asset_path.read_bytes()
            except OSError:
                return 500, "text/plain; charset=utf-8", b"Asset Read Error", asset_name
            if asset_name.endswith(".sh"):
                text = data.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
                data = text.encode("utf-8")
            return 200, ctype, data, asset_name

        script_body = self.render_payload_script().encode("utf-8")
        return 200, "text/x-shellscript; charset=utf-8", script_body, None

    def record_payload_delivery(
        self,
        path: str,
        client_ip: str,
        asset_name: str | None,
        status_code: int,
        is_selftest: bool = False,
    ) -> None:
        """Log payload- of asset-download en werk runtime-events bij."""
        if is_selftest:
            return
        port_used = self.bound_payload_port or self.payload_port
        if asset_name is not None:
            if status_code == 200:
                self.log(f"PAYLOAD-ASSET ({port_used}) geleverd aan {client_ip}: {asset_name}")
                self._emit_event("asset_delivered", f"{client_ip}|{asset_name}")
            else:
                self.log(f"PAYLOAD-ASSET ({port_used}) onbekend verzoek ({status_code}) van {client_ip}: {path}")
            return

        self._mark_payload_delivered()
        self.log(f"PAYLOAD ({port_used}) geleverd aan {client_ip} op {path}!")
        self.set_status(f"Payload geleverd aan {client_ip}! Wacht op /rsrc/log of verbind met SSH.")
        self._emit_event("payload_delivered", client_ip)

    def dispatch_payload(
        self,
        path: str,
        client_ip: str,
        is_selftest: bool = False,
    ) -> tuple[int, str, bytes]:
        """Retourneer de payload- of asset-response en registreer de levering."""
        code, ctype, data, asset_name = self.build_payload_response(path)
        self.record_payload_delivery(path, client_ip, asset_name, code, is_selftest=is_selftest)
        return code, ctype, data

    @staticmethod
    def validate_content_length(raw_len: str | None) -> tuple[bool, int, int, bytes]:
        """Valideer HTTP Content-Length. Retourneert (ok, length, error_code, error_msg)."""
        if raw_len is None or not raw_len.strip():
            return True, 0, 200, b""
        try:
            length = int(raw_len.strip())
        except ValueError:
            return False, 0, 400, b"Invalid Content-Length"
        if length < 0:
            return False, 0, 400, b"Negative Content-Length"
        if length > MAX_REQUEST_BODY_BYTES:
            return False, 0, 413, b"Payload Too Large"
        return True, length, 200, b""

    def start(self) -> None:
        with self._lock:
            if self._sc_server is not None or self._pl_server is not None:
                return

        runtime = self

        class ServiceCenterHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format, *args):
                pass

            def setup(self):
                super().setup()
                self.connection.settimeout(10.0)

            def _read_body(self) -> tuple[bool, str]:
                ok, length, err_code, err_msg = runtime.validate_content_length(
                    self.headers.get("Content-Length")
                )
                if not ok:
                    self._send_bytes(err_code, "text/plain; charset=utf-8", err_msg)
                    return False, ""
                if length == 0:
                    return True, ""
                data = self.rfile.read(length)
                return True, data.decode("utf-8", errors="replace")

            def _send_bytes(self, code: int, ctype: str, data: bytes) -> None:
                try:
                    self.send_response(code)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Content-Length", str(len(data)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    if data:
                        self.wfile.write(data)
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass

            def do_GET(self):
                is_selftest = self.headers.get("X-Toon-SelfTest") == "1"
                code, ctype, data = runtime.dispatch_service_center(
                    "GET", self.path, "", self.client_address[0], is_selftest=is_selftest
                )
                self._send_bytes(code, ctype, data)

            def do_PUT(self):
                is_selftest = self.headers.get("X-Toon-SelfTest") == "1"
                ok, body = self._read_body()
                if not ok:
                    return
                code, ctype, data = runtime.dispatch_service_center(
                    "PUT", self.path, body, self.client_address[0], is_selftest=is_selftest
                )
                self._send_bytes(code, ctype, data)

            def do_DELETE(self):
                is_selftest = self.headers.get("X-Toon-SelfTest") == "1"
                code, ctype, data = runtime.dispatch_service_center(
                    "DELETE", self.path, "", self.client_address[0], is_selftest=is_selftest
                )
                self._send_bytes(code, ctype, data)

            def do_POST(self):
                is_selftest = self.headers.get("X-Toon-SelfTest") == "1"
                ok, body = self._read_body()
                if not ok:
                    return
                code, ctype, data = runtime.dispatch_service_center(
                    "POST", self.path, body, self.client_address[0], is_selftest=is_selftest
                )
                self._send_bytes(code, ctype, data)

        class PayloadHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format, *args):
                pass

            def setup(self):
                super().setup()
                self.connection.settimeout(10.0)

            def do_GET(self):
                is_selftest = self.headers.get("X-Toon-SelfTest") == "1"
                code, ctype, data, asset_name = runtime.build_payload_response(self.path)
                try:
                    self.send_response(code)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Content-Length", str(len(data)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(data)
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError) as exc:
                    runtime.log(f"PAYLOAD verzendfout naar {self.client_address[0]}: {exc}")
                    return

                runtime.record_payload_delivery(
                    self.path,
                    self.client_address[0],
                    asset_name,
                    code,
                    is_selftest=is_selftest,
                )

        sc_server: ThreadingHTTPServer | None = None
        pl_server: ThreadingHTTPServer | None = None
        try:
            sc_server = _ReusableDaemonHTTPServer(
                (self.listen_ip, self.service_center_port), ServiceCenterHandler
            )
            pl_server = _ReusableDaemonHTTPServer(
                (self.payload_listen_ip, self.payload_port), PayloadHandler
            )
        except OSError:
            if sc_server is not None:
                try:
                    sc_server.server_close()
                except OSError:
                    pass
            if pl_server is not None:
                try:
                    pl_server.server_close()
                except OSError:
                    pass
            raise

        sc_thread = threading.Thread(
            target=sc_server.serve_forever, name="ToonServiceCenterHTTP", daemon=True
        )
        pl_thread = threading.Thread(
            target=pl_server.serve_forever, name="ToonPayloadHTTP", daemon=True
        )

        with self._lock:
            self._sc_server = sc_server
            self._pl_server = pl_server
            self._sc_thread = sc_thread
            self._pl_thread = pl_thread

        sc_thread.start()
        pl_thread.start()
        self.log(f"Fake Service Center actief op {self.listen_ip}:{sc_server.server_port}")
        self.log(f"Payload-server actief op {self.payload_listen_ip}:{pl_server.server_port}")

    def stop(self) -> None:
        with self._lock:
            sc_server = self._sc_server
            pl_server = self._pl_server
            sc_thread = self._sc_thread
            pl_thread = self._pl_thread
            self._sc_server = None
            self._pl_server = None
            self._sc_thread = None
            self._pl_thread = None

        for srv in (sc_server, pl_server):
            if srv is not None:
                try:
                    srv.shutdown()
                    srv.server_close()
                except OSError as exc:
                    self.log(f"Waarschuwing bij stoppen HTTP-server: {exc}")

        for thr in (sc_thread, pl_thread):
            if thr is not None and thr.is_alive() and threading.current_thread() is not thr:
                thr.join(timeout=2.0)

        self.log("HTTP-servers gestopt.")
