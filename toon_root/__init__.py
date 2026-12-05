"""Toon 1 & 2 Root Assistent pakket voor Windows en UniFi OS / Cloud Connector."""

__version__ = "1.1.11"

from toon_root.dns_server import LocalDNSServer
from toon_root.http_servers import (
    ASSETS_DIR,
    BUNDLED_ASSETS,
    PAYLOAD_BASE_URL_TOKEN,
    ToonRootRuntime,
)
from toon_root.network_utils import (
    TOON_SSH_LEGACY_OPTIONS,
    TOON_SSH_LEGACY_OPTS,
    ToonRootProof,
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
    parse_port,
    probe_ssh_banner,
    resolve_bind_ip,
    resolve_dns_bind_ip,
    run_toon_ssh_probe,
    suggest_static_ip_in_subnet,
    validate_subnet_cidr,
)
from toon_root.profile_store import SiteProfile, SiteProfileStore
from toon_root.unifi_client import CLOUD_API_BASE_URL, UniFiAPIError, UniFiClient

__all__ = [
    "__version__",
    "ASSETS_DIR",
    "BUNDLED_ASSETS",
    "CLOUD_API_BASE_URL",
    "LocalDNSServer",
    "PAYLOAD_BASE_URL_TOKEN",
    "SiteProfile",
    "SiteProfileStore",
    "ToonRootRuntime",
    "UniFiAPIError",
    "UniFiClient",
    "get_default_gateway_ipv4",
    "get_local_ipv4_addresses",
    "is_ip_in_subnet",
    "is_likely_virtual_ipv4",
    "is_port_free",
    "is_valid_ipv4",
    "is_windows_admin",
    "parse_port",
    "suggest_static_ip_in_subnet",
    "validate_subnet_cidr",
]
