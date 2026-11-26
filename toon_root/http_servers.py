"""HTTP-servers voor het fake Service Center (31080) en payload-distributie."""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable

from toon_root.protocol import (
    make_activation_info_response,
    make_check_firmware,
    make_register_response,
    make_token_body,
    make_upgrade_response,
    parse_boxtalk_xml,
)

MAX_REQUEST_BODY_BYTES = 1_048_576  # 1 MiB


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

    def dispatch_payload(
        self,
        path: str,
        client_ip: str,
        is_selftest: bool = False,
    ) -> tuple[int, str, bytes]:
        """Retourneer de payload-scriptresponse voor de Toon."""
        script_body = (self.payload_cmd.rstrip() + "\n").encode("utf-8")
        if not is_selftest:
            self._mark_payload_delivered()
            port_used = self.bound_payload_port or self.payload_port
            self.log(f"PAYLOAD ({port_used}) geleverd aan {client_ip} op {path}!")
            self.set_status("Payload geleverd aan Toon! Controleer SSH/resultaat op de Toon.")
            self._emit_event("payload_delivered", client_ip)
        return 200, "text/x-shellscript; charset=utf-8", script_body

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
                script_body = (runtime.payload_cmd.rstrip() + "\n").encode("utf-8")
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/x-shellscript; charset=utf-8")
                    self.send_header("Content-Length", str(len(script_body)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(script_body)
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError) as exc:
                    runtime.log(f"PAYLOAD verzendfout naar {self.client_address[0]}: {exc}")
                    return

                runtime.dispatch_payload(self.path, self.client_address[0], is_selftest=is_selftest)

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
