"""UniFi Network Integration API v1 client voor lokale UniFi OS-routers en Cloud Connector."""

from __future__ import annotations

import ipaddress
import warnings
from typing import Any, Iterable

import requests
import urllib3

from toon_root.network_utils import is_valid_ipv4, validate_subnet_cidr


class UniFiAPIError(RuntimeError):
    """Fout vanuit de UniFi API inclusief statuscode en response-details."""

    def __init__(
        self,
        message: str,
        status_code: int | None = None,
        method: str = "",
        url: str = "",
        details: str = "",
    ):
        super().__init__(message)
        self.status_code = status_code
        self.method = method
        self.url = url
        self.details = details


def extract_resource_id(obj: dict[str, Any] | None) -> str | None:
    """Haal het ID uit uiteenlopende UniFi API response-structuren."""
    if not isinstance(obj, dict):
        return None
    for key in ("id", "_id"):
        val = obj.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    nested = obj.get("data")
    if isinstance(nested, dict):
        return extract_resource_id(nested)
    if isinstance(nested, list) and nested and isinstance(nested[0], dict):
        return extract_resource_id(nested[0])
    return None


def _parse_error_details(resp: requests.Response) -> str:
    try:
        payload = resp.json()
    except ValueError:
        text = (resp.text or "").strip()
        return text[:400]

    if isinstance(payload, dict):
        parts: list[str] = []
        for key in ("message", "error", "detail", "statusName", "code"):
            val = payload.get(key)
            if val:
                parts.append(f"{key}: {val}")
        errors = payload.get("errors")
        if isinstance(errors, list) and errors:
            parts.append("errors: " + "; ".join(str(item) for item in errors[:5]))
        if parts:
            return " | ".join(parts)
        return str(payload)[:400]
    return str(payload)[:400]


def _dhcp_range_for_network(
    gateway_iface: ipaddress.IPv4Interface, network: ipaddress.IPv4Network
) -> tuple[str, str]:
    hosts = [ip for ip in network.hosts() if ip != gateway_iface.ip]
    if len(hosts) >= 30 and network.prefixlen <= 24:
        # Standaard /24: .20 t/m .250 (laat .1-.19 vrij voor gateway en vast laptop/DNS-IP zoals .10)
        start_ip = hosts[18]
        stop_ip = hosts[-4]
        return str(start_ip), str(stop_ip)
    if len(hosts) >= 2:
        return str(hosts[0]), str(hosts[-1])
    raise ValueError(f"Netwerk {network} heeft te weinig bruikbare host-IP's voor DHCP.")


CLOUD_API_BASE_URL = "https://api.ui.com"


def format_console_label(host: dict[str, Any]) -> tuple[str, str]:
    """Maak (console_id, leesbaar label) uit een Site Manager /v1/hosts item."""
    console_id = str(host.get("id") or "").strip()
    reported = host.get("reportedState") if isinstance(host.get("reportedState"), dict) else {}
    user_data = host.get("userData") if isinstance(host.get("userData"), dict) else {}
    name = (
        str(reported.get("hostname") or "").strip()
        or str(reported.get("name") or "").strip()
        or str(user_data.get("name") or "").strip()
        or str(host.get("ipAddress") or "").strip()
        or console_id
    )
    state = str(reported.get("state") or "onbekend").strip()
    ip_addr = str(host.get("ipAddress") or "").strip()
    extra = f"{state}, {ip_addr}" if ip_addr else state
    short_id = f"{console_id[:12]}..." if len(console_id) > 12 else console_id
    return console_id, f"{name} ({extra}) [{short_id}]"


class UniFiClient:
    """Client voor UniFi Network Integration API v1 (lokaal en via Cloud Connector)."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        verify_ssl: bool | str = False,
        session: requests.Session | None = None,
        console_id: str | None = None,
    ):
        clean_url = (base_url or "").strip().rstrip("/")
        if not clean_url.startswith(("http://", "https://")):
            clean_url = f"https://{clean_url}"
        self.base_url = clean_url
        self.api_key = (api_key or "").strip()
        self.console_id = (console_id or "").strip() or None
        self.verify_ssl = True if self.is_cloud and verify_ssl is False else verify_ssl
        self.session = session or requests.Session()
        self.headers = {
            "X-API-Key": self.api_key,
            "Accept": "application/json",
            "Content-Type": "application/json",
        }

    @property
    def is_cloud(self) -> bool:
        return self.base_url.rstrip("/").lower() == CLOUD_API_BASE_URL or self.console_id is not None

    def close(self) -> None:
        self.session.close()

    def _url(self, path: str) -> str:
        if self.console_id:
            return f"{self.base_url}/v1/connector/consoles/{self.console_id}/proxy/network/integration/v1{path}"
        return f"{self.base_url}/proxy/network/integration/v1{path}"

    def _request_raw(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        timeout: float = 15.0,
    ) -> requests.Response:
        effective_timeout = max(timeout, 25.0) if self.is_cloud else timeout
        try:
            with warnings.catch_warnings():
                if self.verify_ssl is False:
                    warnings.simplefilter("ignore", urllib3.exceptions.InsecureRequestWarning)
                resp = self.session.request(
                    method=method,
                    url=url,
                    headers=self.headers,
                    params=params,
                    json=json_body,
                    verify=self.verify_ssl,
                    timeout=effective_timeout,
                )
        except requests.exceptions.SSLError as exc:
            raise UniFiAPIError(
                f"TLS/SSL-fout bij verbinden met {self.base_url}: {exc}",
                method=method,
                url=url,
            ) from exc
        except requests.exceptions.ConnectTimeout as exc:
            raise UniFiAPIError(
                f"Time-out bij verbinden met {self.base_url}. Controleer het IP-adres en je netwerkverbinding.",
                method=method,
                url=url,
            ) from exc
        except requests.exceptions.RequestException as exc:
            raise UniFiAPIError(
                f"Netwerkfout bij UniFi-verzoek ({method} {url}): {exc}",
                method=method,
                url=url,
            ) from exc

        if not resp.ok:
            details = _parse_error_details(resp)
            hint = ""
            if resp.status_code in (401, 403):
                hint = (
                    " Controleer of de X-API-Key geldig is en voldoende rechten heeft "
                    "(Site Manager API Key voor Cloud of lokale API Key voor console)."
                )
            elif resp.status_code == 404:
                hint = " Endpoint of console niet gevonden: controleer URL/Console ID en UniFi Network versie."
            msg = f"UniFi API fout HTTP {resp.status_code} bij {method} {url}.{hint}"
            if details:
                msg += f" Details: {details}"
            raise UniFiAPIError(
                msg,
                status_code=resp.status_code,
                method=method,
                url=url,
                details=details,
            )

        return resp

    def _json_or_error(self, resp: requests.Response, method: str, path: str) -> Any:
        try:
            return resp.json()
        except ValueError as exc:
            raise UniFiAPIError(
                f"Ongeldig JSON-antwoord van UniFi API bij {method} {path}: {exc}",
                status_code=resp.status_code,
                method=method,
                url=self._url(path),
                details=(resp.text or "")[:300],
            ) from exc

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        timeout: float = 15.0,
    ) -> requests.Response:
        return self._request_raw(
            method,
            self._url(path),
            params=params,
            json_body=json_body,
            timeout=timeout,
        )

    def list_consoles(self, page_size: int = 50) -> list[dict[str, Any]]:
        """Haal alle gekoppelde UniFi-consoles op via Site Manager API (/v1/hosts)."""
        hosts: list[dict[str, Any]] = []
        next_token: str | None = None
        seen_tokens: set[str] = set()
        while True:
            params: dict[str, Any] = {"pageSize": page_size}
            if next_token:
                params["nextToken"] = next_token
            resp = self._request_raw(
                "GET",
                f"{self.base_url}/v1/hosts",
                params=params,
                timeout=20.0,
            )
            payload = self._json_or_error(resp, "GET", "/v1/hosts")
            if isinstance(payload, dict):
                items = payload.get("data", [])
                if isinstance(items, list):
                    hosts.extend(item for item in items if isinstance(item, dict))
                token = payload.get("nextToken")
                if not isinstance(token, str) or not token or token in seen_tokens:
                    break
                seen_tokens.add(token)
                next_token = token
            elif isinstance(payload, list):
                hosts.extend(item for item in payload if isinstance(item, dict))
                break
            else:
                break
        return hosts

    def _get_paginated(self, path: str, limit: int = 100) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        offset = 0
        while True:
            resp = self._request(
                "GET",
                path,
                params={"offset": offset, "limit": limit},
                timeout=10.0,
            )
            data = self._json_or_error(resp, "GET", path)
            if isinstance(data, list):
                results.extend(item for item in data if isinstance(item, dict))
                break
            if not isinstance(data, dict):
                break

            page_items = data.get("data", [])
            if not isinstance(page_items, list):
                break
            results.extend(item for item in page_items if isinstance(item, dict))

            total = data.get("totalCount")
            count = len(page_items)
            if count == 0 or total is None or (offset + count) >= int(total):
                break
            offset += count
        return results

    def list_sites(self) -> list[dict[str, Any]]:
        return self._get_paginated("/sites")

    def list_networks(self, site_id: str) -> list[dict[str, Any]]:
        return self._get_paginated(f"/sites/{site_id}/networks")

    def list_wifi_broadcasts(self, site_id: str) -> list[dict[str, Any]]:
        return self._get_paginated(f"/sites/{site_id}/wifi/broadcasts")

    def find_conflicts(
        self,
        site_id: str,
        *,
        vlan_id: int | None = None,
        vlan_name: str | None = None,
        ssid_name: str | None = None,
        ignore_wifi_id: str | None = None,
    ) -> list[str]:
        """Controleer of het opgegeven VLAN ID, de netwerknaam of SSID al bestaat."""
        conflicts: list[str] = []
        for net in self.list_networks(site_id):
            net_name = str(net.get("name") or "")
            net_vlan = net.get("vlanId")
            if vlan_id is not None and net_vlan is not None and int(net_vlan) == int(vlan_id):
                conflicts.append(f"VLAN ID {vlan_id} is al in gebruik door netwerk '{net_name}'.")
            elif vlan_name and net_name == vlan_name:
                conflicts.append(f"Netwerknaam '{vlan_name}' bestaat al op deze site.")

        if ssid_name:
            for wifi in self.list_wifi_broadcasts(site_id):
                wid = extract_resource_id(wifi)
                if ignore_wifi_id and wid == ignore_wifi_id:
                    continue
                if str(wifi.get("name") or "") == ssid_name:
                    conflicts.append(f"Wi-Fi SSID '{ssid_name}' bestaat al op deze site.")
        return conflicts

    def get_wifi_broadcast(self, site_id: str, broadcast_id: str) -> dict[str, Any]:
        """Haal de volledige configuratie van een bestaande Wi-Fi broadcast op."""
        resp = self._request(
            "GET",
            f"/sites/{site_id}/wifi/broadcasts/{broadcast_id}",
            timeout=10.0,
        )
        data = resp.json()
        if isinstance(data, dict) and isinstance(data.get("data"), dict):
            return data["data"]
        return data if isinstance(data, dict) else {}

    def create_vlan_network(
        self,
        site_id: str,
        name: str,
        vlan_id: int,
        subnet_cidr: str,
        dns_server_ip: str,
    ) -> dict[str, Any]:
        """Maak een VLAN-netwerk aan op een UniFi-router met fallback voor v1-schemavarianten."""
        gateway_iface, network = validate_subnet_cidr(subnet_cidr)
        start_ip, stop_ip = _dhcp_range_for_network(gateway_iface, network)
        vlan_num = int(vlan_id)
        if not (1 <= vlan_num <= 4094):
            raise ValueError("VLAN ID moet tussen 1 en 4094 liggen.")

        # Variant 1: Standaard UniFi Network Integration API v1 (UniFi OS)
        payload_primary = {
            "enabled": True,
            "management": "GATEWAY",
            "name": name,
            "vlanId": vlan_num,
            "internetAccessEnabled": True,
            "isolationEnabled": False,
            "ipv4Configuration": {
                "subnet": f"{gateway_iface.ip}/{network.prefixlen}",
                "dhcpConfiguration": {
                    "enabled": True,
                    "startIp": start_ip,
                    "stopIp": stop_ip,
                    "leaseTime": 86400,
                    "dnsServerIpAddresses": [dns_server_ip],
                },
            },
        }
        # Variant 2: Alternatieve Integration API v1 veldnamen (dnsServerIps zonder extra DHCP-velden)
        payload_alt_dns_key = {
            "enabled": True,
            "management": "GATEWAY",
            "name": name,
            "vlanId": vlan_num,
            "internetAccessEnabled": True,
            "isolationEnabled": False,
            "ipv4Configuration": {
                "subnet": f"{gateway_iface.ip}/{network.prefixlen}",
                "dhcpConfiguration": {
                    "enabled": True,
                    "dnsServerIps": [dns_server_ip],
                },
            },
        }
        # Variant 3: hostIpAddress + prefixLength + dhcpServerConfiguration
        payload_alt_static = {
            "enabled": True,
            "management": "GATEWAY",
            "name": name,
            "vlanId": vlan_num,
            "ipv4Configuration": {
                "hostIpAddress": str(gateway_iface.ip),
                "prefixLength": network.prefixlen,
                "dhcpConfiguration": {
                    "enabled": True,
                    "startIp": start_ip,
                    "stopIp": stop_ip,
                    "dnsServerIpAddresses": [dns_server_ip],
                },
            },
        }

        last_err: UniFiAPIError | None = None
        for payload in (payload_primary, payload_alt_dns_key, payload_alt_static):
            try:
                resp = self._request(
                    "POST",
                    f"/sites/{site_id}/networks",
                    json_body=payload,
                    timeout=15.0,
                )
                return resp.json()
            except UniFiAPIError as exc:
                last_err = exc
                if exc.status_code not in (400, 422):
                    raise
        assert last_err is not None
        raise last_err

    def create_wifi_broadcast(
        self,
        site_id: str,
        ssid_name: str,
        passphrase: str,
        network_id: str | None = None,
        frequencies_ghz: Iterable[float] = (2.4,),
    ) -> dict[str, Any]:
        """Maak een Wi-Fi SSID aan op een UniFi-router met fallback voor v1-schemavarianten."""
        freqs = [float(f) for f in frequencies_ghz] or [2.4]

        network_ref = (
            {"type": "SPECIFIC", "networkId": network_id}
            if network_id
            else {"type": "NATIVE"}
        )

        # Variant 1: Officieel UniFi Network Integration API v1 schema
        payload_primary: dict[str, Any] = {
            "type": "STANDARD",
            "name": ssid_name,
            "enabled": True,
            "hideName": False,
            "clientIsolationEnabled": False,
            "multicastToUnicastConversionEnabled": False,
            "uapsdEnabled": False,
            "broadcastingFrequenciesGHz": freqs,
            "network": network_ref,
            "securityConfiguration": {
                "type": "WPA2_PERSONAL",
                "passphrase": passphrase,
            },
        }
        # Variant 2: Zonder optionele flags / met preSharedKey / WPA2
        payload_alt_psk: dict[str, Any] = {
            "type": "STANDARD",
            "name": ssid_name,
            "enabled": True,
            "network": {"networkId": network_id} if network_id else {"type": "NATIVE"},
            "securityConfiguration": {
                "type": "WPA2",
                "preSharedKey": passphrase,
            },
        }
        # Variant 3: Oudere v1 preview-structuur (top-level security + networkId)
        payload_legacy_v1: dict[str, Any] = {
            "enabled": True,
            "name": ssid_name,
            "security": {
                "type": "WPA2_PERSONAL",
                "passphrase": passphrase,
            },
        }
        if network_id:
            payload_legacy_v1["networkId"] = network_id

        last_err: UniFiAPIError | None = None
        for payload in (payload_primary, payload_alt_psk, payload_legacy_v1):
            try:
                resp = self._request(
                    "POST",
                    f"/sites/{site_id}/wifi/broadcasts",
                    json_body=payload,
                    timeout=15.0,
                )
                return resp.json()
            except UniFiAPIError as exc:
                last_err = exc
                if exc.status_code not in (400, 422):
                    raise
        assert last_err is not None
        raise last_err

    def update_wifi_broadcast(
        self,
        site_id: str,
        broadcast_id: str,
        ssid_name: str,
        *,
        passphrase: str | None = None,
        network_id: str | None = None,
        frequencies_ghz: Iterable[float] = (2.4,),
        base_config: dict[str, Any] | None = None,
        network_override: dict[str, Any] | None = None,
        enabled: bool = True,
    ) -> dict[str, Any]:
        """Werk een bestaande Wi-Fi broadcast bij via PUT met fallback voor v1-schemavarianten."""
        freqs = [float(f) for f in frequencies_ghz] or [2.4]
        base = {
            k: v
            for k, v in (base_config or {}).items()
            if k not in ("id", "_id", "metadata", "createdAt", "updatedAt")
        }

        if network_override is not None:
            network_ref = network_override
        elif network_id:
            network_ref = {"type": "SPECIFIC", "networkId": network_id}
        else:
            network_ref = base.get("network") or {"type": "NATIVE"}

        payload_primary: dict[str, Any] = {
            **base,
            "type": base.get("type", "STANDARD"),
            "name": ssid_name,
            "enabled": bool(enabled),
            "broadcastingFrequenciesGHz": freqs,
            "network": network_ref,
        }
        if passphrase is not None:
            payload_primary["securityConfiguration"] = {
                "type": "WPA2_PERSONAL",
                "passphrase": passphrase,
            }
        elif isinstance(payload_primary.get("securityConfiguration"), dict):
            sec = dict(payload_primary["securityConfiguration"])
            if str(sec.get("passphrase") or "").upper() in ("[REDACTED]", "REDACTED"):
                sec.pop("passphrase", None)
            if str(sec.get("preSharedKey") or "").upper() in ("[REDACTED]", "REDACTED"):
                sec.pop("preSharedKey", None)
            if sec:
                payload_primary["securityConfiguration"] = sec
            else:
                payload_primary.pop("securityConfiguration", None)

        payload_no_sec: dict[str, Any] = {
            "type": base.get("type", "STANDARD"),
            "name": ssid_name,
            "enabled": bool(enabled),
            "broadcastingFrequenciesGHz": freqs,
            "network": network_ref,
        }

        payload_minimal: dict[str, Any] = dict(payload_no_sec)
        if passphrase is not None:
            payload_minimal["securityConfiguration"] = {
                "type": "WPA2",
                "preSharedKey": passphrase,
            }

        payload_legacy: dict[str, Any] = {
            "enabled": bool(enabled),
            "name": ssid_name,
        }
        if isinstance(network_ref, dict) and network_ref.get("networkId"):
            payload_legacy["networkId"] = network_ref["networkId"]
        if passphrase is not None:
            payload_legacy["security"] = {
                "type": "WPA2_PERSONAL",
                "passphrase": passphrase,
            }

        candidates = (
            (payload_primary, payload_minimal, payload_legacy)
            if passphrase is not None
            else (payload_primary, payload_no_sec, payload_legacy)
        )
        last_err: UniFiAPIError | None = None
        for payload in candidates:
            try:
                resp = self._request(
                    "PUT",
                    f"/sites/{site_id}/wifi/broadcasts/{broadcast_id}",
                    json_body=payload,
                    timeout=15.0,
                )
                return resp.json() if resp.text.strip() else {}
            except UniFiAPIError as exc:
                last_err = exc
                if exc.status_code not in (400, 422):
                    raise
        assert last_err is not None
        if passphrase is None and last_err.status_code in (400, 422):
            raise UniFiAPIError(
                f"{last_err} Tip: deze UniFi-versie vereist mogelijk het invullen van een (tijdelijk) Wi-Fi wachtwoord bij het wijzigen van een bestaand Wi-Fi.",
                status_code=last_err.status_code,
                method=last_err.method,
                url=last_err.url,
                details=last_err.details,
            ) from last_err
        raise last_err

    def get_network(self, site_id: str, network_id: str) -> dict[str, Any]:
        """Haal de volledige configuratie van een specifiek UniFi-netwerk (VLAN) op."""
        resp = self._request(
            "GET",
            f"/sites/{site_id}/networks/{network_id}",
            timeout=10.0,
        )
        data = resp.json()
        if isinstance(data, dict) and isinstance(data.get("data"), dict):
            return data["data"]
        return data if isinstance(data, dict) else {}

    def update_vlan_dhcp_dns(
        self,
        site_id: str,
        network_id: str,
        dns_server_ip: str,
    ) -> dict[str, Any]:
        """Werk alleen de DHCP DNS-server van een bestaand UniFi VLAN-netwerk bij."""
        if not is_valid_ipv4(dns_server_ip):
            raise ValueError(f"Ongeldig DNS IPv4-adres: {dns_server_ip!r}")
        current = self.get_network(site_id, network_id)
        base = {
            k: v
            for k, v in current.items()
            if k not in ("id", "_id", "metadata", "createdAt", "updatedAt")
        }
        ipv4 = dict(base.get("ipv4Configuration") or {})
        dhcp = dict(ipv4.get("dhcpConfiguration") or {})

        variant_primary = dict(base)
        dhcp_primary = dict(dhcp)
        dhcp_primary["enabled"] = True
        dhcp_primary["dnsServerIpAddresses"] = [dns_server_ip]
        ipv4_primary = dict(ipv4)
        ipv4_primary["dhcpConfiguration"] = dhcp_primary
        variant_primary["ipv4Configuration"] = ipv4_primary

        variant_alt = dict(base)
        dhcp_alt = dict(dhcp)
        dhcp_alt.pop("dnsServerIpAddresses", None)
        dhcp_alt["enabled"] = True
        dhcp_alt["dnsServerIps"] = [dns_server_ip]
        ipv4_alt = dict(ipv4)
        ipv4_alt["dhcpConfiguration"] = dhcp_alt
        variant_alt["ipv4Configuration"] = ipv4_alt

        last_err: UniFiAPIError | None = None
        for payload in (variant_primary, variant_alt):
            try:
                resp = self._request(
                    "PUT",
                    f"/sites/{site_id}/networks/{network_id}",
                    json_body=payload,
                    timeout=15.0,
                )
                return resp.json() if resp.text.strip() else {}
            except UniFiAPIError as exc:
                last_err = exc
                if exc.status_code not in (400, 422):
                    raise
        assert last_err is not None
        raise last_err

    def delete_wifi_broadcast(self, site_id: str, broadcast_id: str) -> None:
        self._request(
            "DELETE",
            f"/sites/{site_id}/wifi/broadcasts/{broadcast_id}",
            timeout=10.0,
        )

    def delete_network(self, site_id: str, network_id: str) -> None:
        self._request(
            "DELETE",
            f"/sites/{site_id}/networks/{network_id}",
            timeout=10.0,
        )

    def cleanup_test_resources(
        self,
        site_id: str,
        *,
        wifi_id: str | None = None,
        network_id: str | None = None,
        ssid_name: str | None = None,
        vlan_name: str | None = None,
        restore_wifi: tuple[str, dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Herstel eventueel aangepaste Wi-Fi, verwijder nieuwe test-Wi-Fi en test-VLAN."""
        removed_wifi: list[str] = []
        restored_wifi: list[str] = []
        removed_networks: list[str] = []
        errors: list[str] = []
        remaining_wifi = False
        remaining_network = False

        if restore_wifi is not None:
            rw_id, snapshot = restore_wifi
            orig_freqs = snapshot.get("broadcastingFrequenciesGHz") or [2.4]
            try:
                self.update_wifi_broadcast(
                    site_id,
                    rw_id,
                    str(snapshot.get("name") or ssid_name or "WiFi"),
                    passphrase=None,
                    frequencies_ghz=orig_freqs,
                    base_config=snapshot,
                    network_override=snapshot.get("network") if isinstance(snapshot.get("network"), dict) else {"type": "NATIVE"},
                    enabled=bool(snapshot.get("enabled", True)),
                )
                restored_wifi.append(rw_id)
            except UniFiAPIError as exc:
                if exc.status_code == 404:
                    errors.append(f"Oorspronkelijke Wi-Fi '{rw_id}' bestaat niet meer op UniFi.")
                else:
                    remaining_wifi = True
                    errors.append(f"Kon Wi-Fi '{rw_id}' niet herstellen: {exc}")

        target_wifi_ids: list[str] = [wifi_id] if wifi_id else []
        if not target_wifi_ids and restore_wifi is None and ssid_name:
            try:
                for item in self.list_wifi_broadcasts(site_id):
                    if item.get("name") == ssid_name:
                        item_id = extract_resource_id(item)
                        if item_id:
                            target_wifi_ids.append(item_id)
            except UniFiAPIError as exc:
                errors.append(f"Kon test-Wi-Fi lijst niet opvragen: {exc}")

        for wid in target_wifi_ids:
            try:
                self.delete_wifi_broadcast(site_id, wid)
                removed_wifi.append(wid)
            except UniFiAPIError as exc:
                if exc.status_code == 404:
                    removed_wifi.append(wid)
                else:
                    remaining_wifi = True
                    errors.append(f"Kon test-Wi-Fi '{wid}' niet verwijderen: {exc}")

        target_net_ids: list[str] = [network_id] if network_id else []
        if not target_net_ids and vlan_name:
            try:
                for item in self.list_networks(site_id):
                    if item.get("name") == vlan_name:
                        item_id = extract_resource_id(item)
                        if item_id:
                            target_net_ids.append(item_id)
            except UniFiAPIError as exc:
                errors.append(f"Kon netwerklijst niet opvragen: {exc}")

        for nid in target_net_ids:
            try:
                self.delete_network(site_id, nid)
                removed_networks.append(nid)
            except UniFiAPIError as exc:
                if exc.status_code == 404:
                    removed_networks.append(nid)
                else:
                    remaining_network = True
                    errors.append(f"Kon test-VLAN '{nid}' niet verwijderen: {exc}")

        return {
            "wifi_ids": removed_wifi,
            "restored_wifi_ids": restored_wifi,
            "network_ids": removed_networks,
            "errors": errors,
            "remaining_wifi": remaining_wifi,
            "remaining_network": remaining_network,
        }
