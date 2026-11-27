"""Veilige opslag voor UniFi-locatieprofielen en API-keys (Windows DPAPI)."""

from __future__ import annotations

import base64
import ctypes
import json
import os
from dataclasses import asdict, dataclass
from typing import Callable

CRYPTPROTECT_UI_FORBIDDEN = 0x1


def dpapi_encrypt(plaintext: str) -> str:
    """Versleutel een string met Windows DPAPI voor de huidige gebruiker."""
    clean = (plaintext or "").strip()
    if not clean:
        return ""
    if os.name != "nt":
        raise RuntimeError("Windows DPAPI-versleuteling is alleen beschikbaar op Windows.")

    from ctypes import wintypes

    class _DataBlob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    raw = clean.encode("utf-8")
    buf_in = ctypes.create_string_buffer(raw, len(raw))
    blob_in = _DataBlob(len(raw), buf_in)
    blob_out = _DataBlob()

    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    ok = crypt32.CryptProtectData(
        ctypes.byref(blob_in),
        "ToonRootUniFiKey",
        None,
        None,
        None,
        CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(blob_out),
    )
    if not ok:
        raise RuntimeError("DPAPI CryptProtectData is mislukt.")
    try:
        encrypted = ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)
    return base64.b64encode(encrypted).decode("ascii")


def dpapi_decrypt(ciphertext_b64: str) -> str:
    """Ontsleutel een met DPAPI versleutelde base64-string."""
    clean = (ciphertext_b64 or "").strip()
    if not clean:
        return ""
    if os.name != "nt":
        raise RuntimeError("Windows DPAPI-ontsleuteling is alleen beschikbaar op Windows.")

    from ctypes import wintypes

    class _DataBlob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    raw = base64.b64decode(clean.encode("ascii"))
    buf_in = ctypes.create_string_buffer(raw, len(raw))
    blob_in = _DataBlob(len(raw), buf_in)
    blob_out = _DataBlob()

    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    ok = crypt32.CryptUnprotectData(
        ctypes.byref(blob_in),
        None,
        None,
        None,
        None,
        CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(blob_out),
    )
    if not ok:
        raise RuntimeError("DPAPI CryptUnprotectData is mislukt.")
    try:
        decrypted = ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)
    return decrypted.decode("utf-8")


@dataclass
class SiteProfile:
    """Configuratieprofiel voor één UniFi-console/locatie (lokaal of Cloud Connector)."""

    name: str
    connection_mode: str = "local"
    unifi_url: str = "https://192.168.1.1"
    console_id: str = ""
    site_id: str = ""
    vlan_id: str = "99"
    vlan_name: str = "ToonRoot"
    subnet: str = "192.168.99.1/24"
    vlan_dns: str = "192.168.99.10"
    ssid: str = "Toon-Root-Lab"
    wifi_band: str = "2.4"
    ignore_ssl: bool = True
    api_key_dpapi: str = ""

    @property
    def has_saved_key(self) -> bool:
        return bool(self.api_key_dpapi.strip())


class SiteProfileStore:
    """Beheert opgeslagen locatieprofielen en versleutelde API-keys."""

    def __init__(
        self,
        path: str | None = None,
        encrypt_fn: Callable[[str], str] = dpapi_encrypt,
        decrypt_fn: Callable[[str], str] = dpapi_decrypt,
    ):
        self.path = path or os.path.join(os.path.expanduser("~"), ".toon_root_profiles.json")
        self._encrypt = encrypt_fn
        self._decrypt = decrypt_fn
        self.profiles: dict[str, SiteProfile] = {}
        self.last_profile: str = ""
        self.load()

    def load(self) -> None:
        self.profiles = {}
        self.last_profile = ""
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
        except (OSError, ValueError):
            return

        if not isinstance(raw, dict):
            return

        last = raw.get("last_profile")
        if isinstance(last, str):
            self.last_profile = last.strip()

        items = raw.get("profiles", {})
        if not isinstance(items, dict):
            return

        for name, pdata in items.items():
            if not isinstance(name, str) or not isinstance(pdata, dict):
                continue
            clean_name = name.strip()
            if not clean_name:
                continue
            self.profiles[clean_name] = SiteProfile(
                name=clean_name,
                connection_mode=str(pdata.get("connection_mode") or "local"),
                unifi_url=str(pdata.get("unifi_url") or "https://192.168.1.1"),
                console_id=str(pdata.get("console_id") or ""),
                site_id=str(pdata.get("site_id") or ""),
                vlan_id=str(pdata.get("vlan_id") or "99"),
                vlan_name=str(pdata.get("vlan_name") or "ToonRoot"),
                subnet=str(pdata.get("subnet") or "192.168.99.1/24"),
                vlan_dns=str(pdata.get("vlan_dns") or "192.168.99.10"),
                ssid=str(pdata.get("ssid") or "Toon-Root-Lab"),
                wifi_band=str(pdata.get("wifi_band") or "2.4"),
                ignore_ssl=bool(pdata.get("ignore_ssl", True)),
                api_key_dpapi=str(pdata.get("api_key_dpapi") or ""),
            )

    def save(self) -> None:
        payload = {
            "last_profile": self.last_profile,
            "profiles": {name: asdict(prof) for name, prof in sorted(self.profiles.items())},
        }
        parent = os.path.dirname(self.path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        tmp_path = f"{self.path}.tmp"
        try:
            with open(tmp_path, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, indent=2)
            os.replace(tmp_path, self.path)
        except Exception:
            try:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
            except OSError:
                pass
            raise

    def list_profile_names(self) -> list[str]:
        return sorted(self.profiles.keys(), key=str.casefold)

    def get_profile(self, name: str) -> SiteProfile | None:
        return self.profiles.get((name or "").strip())

    def get_api_key(self, name: str) -> str:
        prof = self.get_profile(name)
        if prof is None or not prof.api_key_dpapi:
            return ""
        try:
            return self._decrypt(prof.api_key_dpapi)
        except Exception:
            return ""

    def upsert_profile(
        self,
        profile: SiteProfile,
        *,
        api_key: str | None = None,
        set_as_last: bool = True,
    ) -> SiteProfile:
        clean_name = profile.name.strip()
        if not clean_name:
            raise ValueError("Profielnaam mag niet leeg zijn.")

        existing = self.profiles.get(clean_name)
        encrypted_key = existing.api_key_dpapi if existing else ""
        if api_key is not None:
            clean_key = api_key.strip()
            encrypted_key = self._encrypt(clean_key) if clean_key else ""

        stored = SiteProfile(
            name=clean_name,
            connection_mode="cloud" if profile.connection_mode == "cloud" else "local",
            unifi_url=profile.unifi_url.strip() or "https://192.168.1.1",
            console_id=profile.console_id.strip(),
            site_id=profile.site_id.strip(),
            vlan_id=profile.vlan_id.strip() or "99",
            vlan_name=profile.vlan_name.strip() or "ToonRoot",
            subnet=profile.subnet.strip() or "192.168.99.1/24",
            vlan_dns=profile.vlan_dns.strip() or "192.168.99.10",
            ssid=profile.ssid.strip() or "Toon-Root-Lab",
            wifi_band=profile.wifi_band.strip() or "2.4",
            ignore_ssl=bool(profile.ignore_ssl),
            api_key_dpapi=encrypted_key,
        )
        self.profiles[clean_name] = stored
        if set_as_last:
            self.last_profile = clean_name
        self.save()
        return stored

    def delete_api_key(self, name: str) -> bool:
        prof = self.get_profile(name)
        if prof is None or not prof.api_key_dpapi:
            return False
        prof.api_key_dpapi = ""
        self.save()
        return True

    def delete_profile(self, name: str) -> bool:
        clean_name = (name or "").strip()
        if clean_name not in self.profiles:
            return False
        del self.profiles[clean_name]
        if self.last_profile == clean_name:
            remaining = self.list_profile_names()
            self.last_profile = remaining[0] if remaining else ""
        self.save()
        return True
