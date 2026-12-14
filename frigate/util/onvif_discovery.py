"""Async 3-tier ONVIF WS-Discovery and LAN camera discovery utilities."""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import os
import re
import socket
import time
import uuid
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final
from urllib.parse import unquote, urlsplit

import aiohttp

from frigate.const import REPLAY_CAMERA_PREFIX
from frigate.notifications.ssrf import read_capped_body

if TYPE_CHECKING:
    from frigate.config import FrigateConfig

logger = logging.getLogger(__name__)

MULTICAST_GROUP: Final[str] = "239.255.255.250"
WS_DISCOVERY_PORT: Final[int] = 3702
DEFAULT_PROBE_PORTS: Final[tuple[int, ...]] = (80, 554, 8000, 8899)
HTTP_ONVIF_PROBE_PORTS: Final[tuple[int, ...]] = (80, 8000, 8899)
RTSP_PORT: Final[int] = 554

MAX_UNICAST_HOSTS: Final[int] = 254
MAX_DATAGRAM_BYTES: Final[int] = 65536
MAX_HTTP_RESPONSE_BYTES: Final[int] = 32768
MAX_TOTAL_TIMEOUT_SECONDS: Final[float] = 8.0

TCP_PROBE_SEMAPHORE_LIMIT: Final[int] = 64
HTTP_PROBE_SEMAPHORE_LIMIT: Final[int] = 32
PER_PORT_TIMEOUT_SECONDS: Final[float] = 1.5
UNICAST_BATCH_SIZE: Final[int] = 32
UNICAST_BATCH_DELAY_SECONDS: Final[float] = 0.005

METHOD_WS_DISCOVERY_MULTICAST: Final[str] = "ws_discovery_multicast"
METHOD_WS_DISCOVERY_UNICAST: Final[str] = "ws_discovery_unicast"
METHOD_PORT_SCAN: Final[str] = "port_scan"

_CONTROL_CHARS: Final[tuple[str, ...]] = ("\r", "\n", "\x00")
_UNSAFE_XML_RE: Final[re.Pattern[bytes]] = re.compile(
    rb"<!\s*(?:doctype|entity)\b", re.IGNORECASE
)
_ONVIF_SCOPE_PREFIX: Final[str] = "onvif://www.onvif.org/"

_RFC1918_NETWORKS: Final[tuple[ipaddress.IPv4Network, ...]] = (
    ipaddress.IPv4Network("10.0.0.0/8"),
    ipaddress.IPv4Network("172.16.0.0/12"),
    ipaddress.IPv4Network("192.168.0.0/16"),
)

_BLOCKED_IPV4_NETWORKS: Final[tuple[ipaddress.IPv4Network, ...]] = (
    ipaddress.IPv4Network("0.0.0.0/8"),
    ipaddress.IPv4Network("100.64.0.0/10"),
    ipaddress.IPv4Network("127.0.0.0/8"),
    ipaddress.IPv4Network("169.254.0.0/16"),
    ipaddress.IPv4Network("224.0.0.0/4"),
    ipaddress.IPv4Network("240.0.0.0/4"),
)

_GET_DEVICE_INFORMATION_SOAP: Final[bytes] = (
    b'<?xml version="1.0" encoding="UTF-8"?>'
    b'<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" '
    b'xmlns:tds="http://www.onvif.org/ver10/device/wsdl">'
    b"<s:Body><tds:GetDeviceInformation/></s:Body>"
    b"</s:Envelope>"
)

_GET_SYSTEM_DATE_AND_TIME_SOAP: Final[bytes] = (
    b'<?xml version="1.0" encoding="UTF-8"?>'
    b'<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" '
    b'xmlns:tds="http://www.onvif.org/ver10/device/wsdl">'
    b"<s:Body><tds:GetSystemDateAndTime/></s:Body>"
    b"</s:Envelope>"
)


@dataclass(frozen=True, slots=True)
class ParsedProbeMatch:
    """Parsed WS-Discovery ProbeMatch entry for a single LAN IP."""

    ip: str
    onvif_port: int | None
    xaddrs: tuple[str, ...]
    name: str | None
    manufacturer: str | None
    model: str | None
    hardware: str | None
    scopes: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class OnvifHttpProbeResult:
    """Result from probing an open HTTP/ONVIF port via SOAP."""

    detected: bool
    onvif_port: int | None = None
    xaddr: str | None = None
    manufacturer: str | None = None
    model: str | None = None
    hardware: str | None = None
    requires_auth: bool = False


@dataclass(slots=True)
class _DeadlineTracker:
    """Tracks the overall discovery wall-clock deadline and truncation."""

    deadline: float
    truncated: bool = False

    def remaining(self) -> float:
        return self.deadline - time.monotonic()

    def mark_truncated(self) -> None:
        self.truncated = True


@dataclass(slots=True)
class _DeviceBuilder:
    """Mutable accumulator for merging discoveries per IP across tiers."""

    ip: str
    onvif_port: int | None = None
    open_ports: set[int] = field(default_factory=set)
    xaddrs: list[str] = field(default_factory=list)
    name: str | None = None
    manufacturer: str | None = None
    model: str | None = None
    hardware: str | None = None
    scopes: list[str] = field(default_factory=list)
    discovery_methods: list[str] = field(default_factory=list)
    requires_auth: bool = False

    def add_method(self, method: str) -> None:
        if method not in self.discovery_methods:
            self.discovery_methods.append(method)

    def add_xaddr(self, xaddr: str) -> None:
        if xaddr not in self.xaddrs:
            self.xaddrs.append(xaddr)

    def add_scope(self, scope: str) -> None:
        if scope not in self.scopes:
            self.scopes.append(scope)

    def merge_probe_match(self, match: ParsedProbeMatch, method: str) -> None:
        self.add_method(method)
        if self.onvif_port is None and match.onvif_port is not None:
            self.onvif_port = match.onvif_port
        for xaddr in match.xaddrs:
            self.add_xaddr(xaddr)
        for scope in match.scopes:
            self.add_scope(scope)
        if self.name is None and match.name:
            self.name = match.name
        if self.manufacturer is None and match.manufacturer:
            self.manufacturer = match.manufacturer
        if self.model is None and match.model:
            self.model = match.model
        if self.hardware is None and match.hardware:
            self.hardware = match.hardware

    def to_dict(self, configured_cameras: list[str]) -> dict[str, Any]:
        sorted_ports = sorted(self.open_ports)
        rtsp_port = RTSP_PORT if RTSP_PORT in self.open_ports else None
        return {
            "ip": self.ip,
            "onvif_port": self.onvif_port,
            "rtsp_port": rtsp_port,
            "open_ports": sorted_ports,
            "xaddrs": list(self.xaddrs),
            "name": self.name,
            "manufacturer": self.manufacturer,
            "model": self.model,
            "hardware": self.hardware,
            "scopes": list(self.scopes),
            "discovery_methods": list(self.discovery_methods),
            "requires_auth": self.requires_auth,
            "already_configured": bool(configured_cameras),
            "configured_cameras": list(configured_cameras),
        }


class _WsDiscoveryProtocol(asyncio.DatagramProtocol):
    """Non-blocking UDP protocol that collects WS-Discovery responses."""

    def __init__(
        self,
        on_datagram: Callable[[bytes, tuple[str, int]], None],
    ) -> None:
        self._on_datagram = on_datagram
        self.send_error: OSError | None = None

    def datagram_received(self, data: bytes, addr: tuple[Any, ...]) -> None:
        if isinstance(data, (bytes, bytearray)) and len(addr) >= 2:
            self._on_datagram(bytes(data), (str(addr[0]), int(addr[1])))

    def error_received(self, exc: Exception) -> None:
        if isinstance(exc, OSError) and self.send_error is None:
            self.send_error = exc
        logger.debug("WS-Discovery UDP transport error: %s", exc)


def _has_control_chars(value: str) -> bool:
    return any(ch in value for ch in _CONTROL_CHARS)


def _is_valid_lan_ipv4(addr: ipaddress.IPv4Address) -> bool:
    """Return True if addr is an RFC1918 private unicast IPv4 address."""
    if (
        addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_unspecified
        or addr.is_reserved
        or addr.is_global
        or not addr.is_private
    ):
        return False

    for blocked in _BLOCKED_IPV4_NETWORKS:
        if addr in blocked:
            return False

    return any(addr in net for net in _RFC1918_NETWORKS)


def _parse_valid_lan_ipv4(raw_ip: str) -> ipaddress.IPv4Address | None:
    if not raw_ip or "%" in raw_ip or _has_control_chars(raw_ip):
        return None
    try:
        parsed = ipaddress.ip_address(raw_ip.strip())
    except ValueError:
        return None
    if not isinstance(parsed, ipaddress.IPv4Address):
        return None
    if not _is_valid_lan_ipv4(parsed):
        return None
    return parsed


def validate_discovery_subnet(subnet: str) -> ipaddress.IPv4Network:
    """Validate and normalize a target LAN IPv4 CIDR subnet for discovery.

    Args:
        subnet: IPv4 CIDR string, e.g. ``192.168.1.0/24`` or ``10.0.0.0/28``.

    Returns:
        Normalized ``ipaddress.IPv4Network`` with prefix length >= 24.

    Raises:
        ValueError: If the subnet is malformed, IPv6, wider than /24,
            non-private, or overlaps loopback, link-local, multicast,
            unspecified, or CGNAT ranges.
    """
    if not isinstance(subnet, str):
        raise ValueError("Subnet must be a CIDR string")

    if _has_control_chars(subnet):
        raise ValueError("Subnet must not contain control characters")

    stripped = subnet.strip()
    if not stripped:
        raise ValueError("Subnet must not be empty")

    if "%" in stripped or any(ch.isspace() for ch in stripped):
        raise ValueError("Subnet must be a valid IPv4 CIDR")

    try:
        network = ipaddress.ip_network(stripped, strict=False)
    except ValueError:
        raise ValueError("Subnet must be a valid IPv4 CIDR") from None

    if not isinstance(network, ipaddress.IPv4Network):
        raise ValueError("Subnet must be an IPv4 CIDR")

    if network.prefixlen < 24:
        raise ValueError("Subnet prefix length must be /24 or narrower")

    if (
        network.is_loopback
        or network.is_link_local
        or network.is_multicast
        or network.is_unspecified
        or network.is_reserved
        or network.is_global
        or not network.is_private
    ):
        raise ValueError("Subnet must be a private RFC1918 IPv4 range")

    for blocked in _BLOCKED_IPV4_NETWORKS:
        if network.overlaps(blocked):
            raise ValueError("Subnet overlaps a restricted address range")

    if not any(network.subnet_of(rfc1918) for rfc1918 in _RFC1918_NETWORKS):
        raise ValueError("Subnet must be inside an RFC1918 private network")

    return network


def _assert_safe_xml_payload(
    payload: bytes,
    *,
    max_bytes: int,
    label: str,
) -> None:
    """Reject oversized payloads and any DOCTYPE/ENTITY declarations before parsing."""
    if len(payload) > max_bytes:
        raise ValueError(f"{label} exceeds {max_bytes} bytes")

    if b"<!doctype" in payload.lower() or b"<!entity" in payload.lower():
        raise ValueError(f"{label} contains forbidden DOCTYPE or ENTITY declaration")

    if _UNSAFE_XML_RE.search(payload):
        raise ValueError(f"{label} contains forbidden DOCTYPE or ENTITY declaration")

    # Guard against NUL-interleaved UTF-16 payloads bypassing raw byte scans.
    compact = payload.replace(b"\x00", b"")
    if _UNSAFE_XML_RE.search(compact):
        raise ValueError(f"{label} contains forbidden DOCTYPE or ENTITY declaration")


def _local_name(tag: str) -> str:
    if "}" in tag:
        return tag.rsplit("}", 1)[1]
    return tag


def _clean_text(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned or _has_control_chars(cleaned):
        return None
    return cleaned


def build_ws_discovery_probe(message_id: str | None = None) -> bytes:
    """Build a WS-Discovery SOAP Probe datagram targeting ONVIF NVT devices."""
    probe_id = str(uuid.UUID(message_id)) if message_id else str(uuid.uuid4())
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<e:Envelope xmlns:e="http://www.w3.org/2003/05/soap-envelope" '
        'xmlns:w="http://schemas.xmlsoap.org/ws/2004/08/addressing" '
        'xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery" '
        'xmlns:dn="http://www.onvif.org/ver10/network/wsdl">'
        "<e:Header>"
        f"<w:MessageID>uuid:{probe_id}</w:MessageID>"
        '<w:To e:mustUnderstand="true">'
        "urn:schemas-xmlsoap-org:ws:2005:04:discovery"
        "</w:To>"
        '<w:Action e:mustUnderstand="true">'
        "http://schemas.xmlsoap.org/ws/2005/04/discovery/Probe"
        "</w:Action>"
        "</e:Header>"
        "<e:Body>"
        "<d:Probe>"
        "<d:Types>dn:NetworkVideoTransmitter</d:Types>"
        "</d:Probe>"
        "</e:Body>"
        "</e:Envelope>"
    )
    return xml.encode("utf-8")


def _parse_xaddr_url(raw_xaddr: str) -> tuple[str, str, int] | None:
    """Validate an XAddr URL and return (normalized_url, ipv4, port) or None."""
    cleaned = raw_xaddr.strip()
    if not cleaned or _has_control_chars(cleaned):
        return None

    try:
        parsed = urlsplit(cleaned)
    except ValueError:
        return None

    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https") or not parsed.netloc:
        return None

    if parsed.username is not None or parsed.password is not None:
        return None

    hostname = parsed.hostname
    if not hostname:
        return None

    addr = _parse_valid_lan_ipv4(hostname)
    if addr is None:
        return None

    try:
        explicit_port = parsed.port
    except ValueError:
        return None

    port = (
        explicit_port
        if explicit_port is not None
        else (443 if scheme == "https" else 80)
    )
    if not (1 <= port <= 65535):
        return None

    return cleaned, str(addr), port


def _extract_scope_metadata(
    scopes_raw: list[str],
) -> tuple[tuple[str, ...], str | None, str | None, str | None, str | None]:
    """Extract deduplicated scopes and ONVIF metadata fields from scope URIs."""
    scopes: list[str] = []
    name: str | None = None
    manufacturer: str | None = None
    model: str | None = None
    hardware: str | None = None

    for raw_scope in scopes_raw:
        scope = raw_scope.strip()
        if not scope or _has_control_chars(scope):
            continue
        if scope not in scopes:
            scopes.append(scope)

        lower = scope.lower()
        if not lower.startswith(_ONVIF_SCOPE_PREFIX):
            continue

        suffix = scope[len(_ONVIF_SCOPE_PREFIX) :]
        if "/" not in suffix:
            continue

        kind, raw_val = suffix.split("/", 1)
        val = _clean_text(unquote(raw_val))
        if val is None:
            continue

        kind_lower = kind.lower()
        if kind_lower == "name" and name is None:
            name = val
        elif kind_lower == "hardware" and hardware is None:
            hardware = val
        elif kind_lower == "manufacturer" and manufacturer is None:
            manufacturer = val
        elif kind_lower == "model" and model is None:
            model = val

    return tuple(scopes), name, manufacturer, model, hardware


def parse_probe_matches(
    payload: bytes | bytearray,
    *,
    sender_ip: str | None = None,
) -> list[ParsedProbeMatch]:
    """Safely parse WS-Discovery ProbeMatches XML bytes into device matches.

    Rejects oversized datagrams and XML payloads containing DOCTYPE or ENTITY
    declarations prior to XML parsing, and discards XAddrs targeting loopback,
    non-private, or unspecified hosts.
    """
    raw_bytes = bytes(payload)
    _assert_safe_xml_payload(
        raw_bytes,
        max_bytes=MAX_DATAGRAM_BYTES,
        label="WS-Discovery datagram",
    )

    try:
        root = ET.fromstring(raw_bytes)
    except ET.ParseError:
        raise ValueError("Malformed WS-Discovery XML payload") from None

    sender_addr = _parse_valid_lan_ipv4(sender_ip) if sender_ip else None
    sender_ip_str = str(sender_addr) if sender_addr is not None else None

    matches: list[ParsedProbeMatch] = []
    for elem in root.iter():
        if _local_name(elem.tag) != "ProbeMatch":
            continue

        xaddrs_text_parts: list[str] = []
        scopes_text_parts: list[str] = []
        for child in elem.iter():
            local = _local_name(child.tag)
            if local == "XAddrs" and child.text:
                xaddrs_text_parts.append(child.text)
            elif local == "Scopes" and child.text:
                scopes_text_parts.append(child.text)

        raw_xaddrs = " ".join(xaddrs_text_parts).split()
        raw_scopes = " ".join(scopes_text_parts).split()

        valid_xaddrs: list[tuple[str, str, int]] = []
        for token in raw_xaddrs:
            parsed_entry = _parse_xaddr_url(token)
            if parsed_entry is not None:
                valid_xaddrs.append(parsed_entry)

        if raw_xaddrs and not valid_xaddrs:
            # All advertised XAddrs pointed to invalid/loopback/non-private hosts.
            continue

        if not valid_xaddrs:
            if sender_ip_str is None:
                continue
            chosen_ip = sender_ip_str
            chosen_port: int | None = None
            kept_xaddrs: tuple[str, ...] = ()
        else:
            if sender_ip_str and any(ip == sender_ip_str for _, ip, _ in valid_xaddrs):
                chosen_ip = sender_ip_str
            else:
                chosen_ip = valid_xaddrs[0][1]

            matching = [entry for entry in valid_xaddrs if entry[1] == chosen_ip]
            chosen_port = matching[0][2]
            dedup_urls: list[str] = []
            for url, _, _ in matching:
                if url not in dedup_urls:
                    dedup_urls.append(url)
            kept_xaddrs = tuple(dedup_urls)

        scopes, name, manufacturer, model, hardware = _extract_scope_metadata(
            raw_scopes
        )
        matches.append(
            ParsedProbeMatch(
                ip=chosen_ip,
                onvif_port=chosen_port,
                xaddrs=kept_xaddrs,
                name=name,
                manufacturer=manufacturer,
                model=model,
                hardware=hardware,
                scopes=scopes,
            )
        )

    return matches


def _merge_datagrams(
    datagrams: list[tuple[bytes, str]],
    method: str,
    devices_by_ip: dict[str, _DeviceBuilder],
) -> None:
    for data, sender_ip in datagrams:
        try:
            parsed_matches = parse_probe_matches(data, sender_ip=sender_ip)
        except ValueError as err:
            logger.debug(
                "Ignored invalid WS-Discovery response from %s: %s", sender_ip, err
            )
            continue

        for match in parsed_matches:
            builder = devices_by_ip.get(match.ip)
            if builder is None:
                builder = _DeviceBuilder(ip=match.ip)
                devices_by_ip[match.ip] = builder
            builder.merge_probe_match(match, method)


def _close_udp_endpoint(
    transport: asyncio.DatagramTransport | None,
    sock: socket.socket | None,
) -> None:
    if transport is not None:
        transport.close()
    elif sock is not None:
        sock.close()


async def _run_ws_discovery_multicast(
    timeout_seconds: float,
    devices_by_ip: dict[str, _DeviceBuilder],
) -> bool:
    """Run Tier 1 UDP multicast WS-Discovery probe.

    Returns:
        True if multicast succeeded (even if 0 devices answered),
        False if multicast socket setup or send raised an OSError.
    """
    loop = asyncio.get_running_loop()
    datagrams: list[tuple[bytes, str]] = []
    probe_bytes = build_ws_discovery_probe()

    def on_datagram(data: bytes, addr: tuple[str, int]) -> None:
        datagrams.append((data, addr[0]))

    sock: socket.socket | None = None
    transport: asyncio.DatagramTransport | None = None
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        sock.setblocking(False)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
        sock.bind(("0.0.0.0", 0))

        transport, protocol = await loop.create_datagram_endpoint(
            lambda: _WsDiscoveryProtocol(on_datagram),
            sock=sock,
        )
        transport.sendto(probe_bytes, (MULTICAST_GROUP, WS_DISCOVERY_PORT))
        await asyncio.sleep(0)
        send_err = getattr(protocol, "send_error", None)
        if isinstance(send_err, OSError):
            raise send_err

        if timeout_seconds > 0:
            await asyncio.sleep(timeout_seconds)

        send_err = getattr(protocol, "send_error", None)
        if isinstance(send_err, OSError) and not datagrams:
            raise send_err
    except OSError as err:
        logger.debug("WS-Discovery multicast unavailable: %s", err)
        return False
    finally:
        _close_udp_endpoint(transport, sock)

    _merge_datagrams(datagrams, METHOD_WS_DISCOVERY_MULTICAST, devices_by_ip)
    return True


async def _run_ws_discovery_unicast(
    network: ipaddress.IPv4Network,
    timeout_seconds: float,
    tracker: _DeadlineTracker,
    devices_by_ip: dict[str, _DeviceBuilder],
    warnings: list[str],
) -> None:
    """Run Tier 2 paced UDP unicast WS-Discovery across a validated subnet."""
    loop = asyncio.get_running_loop()
    datagrams: list[tuple[bytes, str]] = []
    probe_bytes = build_ws_discovery_probe()
    hosts = [str(ip) for ip in network.hosts()][:MAX_UNICAST_HOSTS]

    def on_datagram(data: bytes, addr: tuple[str, int]) -> None:
        datagrams.append((data, addr[0]))

    sock: socket.socket | None = None
    transport: asyncio.DatagramTransport | None = None
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        sock.setblocking(False)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("0.0.0.0", 0))

        transport, _protocol = await loop.create_datagram_endpoint(
            lambda: _WsDiscoveryProtocol(on_datagram),
            sock=sock,
        )
        target_end = time.monotonic() + timeout_seconds
        tier_deadline = min(tracker.deadline, target_end)
        if tracker.deadline < target_end:
            tracker.mark_truncated()

        for idx in range(0, len(hosts), UNICAST_BATCH_SIZE):
            if time.monotonic() >= tier_deadline:
                if tracker.remaining() <= 0:
                    tracker.mark_truncated()
                break
            batch = hosts[idx : idx + UNICAST_BATCH_SIZE]
            for host_ip in batch:
                try:
                    transport.sendto(probe_bytes, (host_ip, WS_DISCOVERY_PORT))
                except OSError as err:
                    logger.debug("Unicast probe failed for %s: %s", host_ip, err)
            if idx + UNICAST_BATCH_SIZE < len(hosts):
                remaining_pause = min(
                    UNICAST_BATCH_DELAY_SECONDS,
                    max(0.0, tier_deadline - time.monotonic()),
                )
                if remaining_pause > 0:
                    await asyncio.sleep(remaining_pause)

        remaining_wait = tier_deadline - time.monotonic()
        if remaining_wait > 0:
            await asyncio.sleep(remaining_wait)
    except OSError as err:
        logger.warning("WS-Discovery unicast probe failed: %s", err)
        warnings.append("UDP unicast discovery failed to initialize socket")
        return
    finally:
        _close_udp_endpoint(transport, sock)

    _merge_datagrams(datagrams, METHOD_WS_DISCOVERY_UNICAST, devices_by_ip)


async def _read_bounded_http_body(
    resp: Any,
    max_bytes: int = MAX_HTTP_RESPONSE_BYTES,
) -> tuple[bytes, bool]:
    """Read HTTP response up to max_bytes, supporting aiohttp and test mocks."""
    content_length = getattr(resp, "content_length", None)
    if (
        isinstance(content_length, int)
        and not isinstance(content_length, bool)
        and content_length > max_bytes
    ):
        close_fn = getattr(resp, "close", None)
        if callable(close_fn):
            close_fn()
        return b"", True

    if isinstance(resp, aiohttp.ClientResponse):
        return await read_capped_body(resp, max_bytes=max_bytes)

    content = getattr(resp, "content", None)
    iter_chunked = getattr(content, "iter_chunked", None)
    if callable(iter_chunked) and type(content).__name__ != "MagicMock":
        return await read_capped_body(resp, max_bytes=max_bytes)

    raw = await resp.read()
    if not isinstance(raw, (bytes, bytearray)):
        return b"", False
    if len(raw) > max_bytes:
        return bytes(raw[:max_bytes]), True
    return bytes(raw), False


def _parse_onvif_soap_response(
    payload: bytes,
    status: int,
    *,
    expect_device_info: bool,
) -> tuple[bool, bool, str | None, str | None, str | None, bool]:
    """Parse an ONVIF SOAP HTTP response safely.

    Returns:
        Tuple of (detected, requires_auth, manufacturer, model, hardware, is_soap).
    """
    if status in (401, 403):
        return True, True, None, None, None, True

    try:
        _assert_safe_xml_payload(
            payload,
            max_bytes=MAX_HTTP_RESPONSE_BYTES,
            label="ONVIF HTTP response",
        )
        root = ET.fromstring(payload)
    except (ValueError, ET.ParseError):
        return False, False, None, None, None, False

    if _local_name(root.tag) != "Envelope":
        return False, False, None, None, None, False

    fault_texts: list[str] = []
    has_fault = False
    has_device_info_resp = False
    has_date_time_resp = False
    manufacturer: str | None = None
    model: str | None = None
    hardware: str | None = None

    for elem in root.iter():
        local = _local_name(elem.tag)
        if local == "Fault":
            has_fault = True
            for sub in elem.iter():
                if sub.text:
                    fault_texts.append(sub.text)
        elif local == "GetDeviceInformationResponse":
            has_device_info_resp = True
        elif local in ("GetSystemDateAndTimeResponse", "SystemDateAndTime"):
            has_date_time_resp = True
        elif local == "Manufacturer" and manufacturer is None:
            manufacturer = _clean_text(elem.text)
        elif local == "Model" and model is None:
            model = _clean_text(elem.text)
        elif local == "HardwareId" and hardware is None:
            hardware = _clean_text(elem.text)

    if has_fault:
        joined_fault = " ".join(fault_texts).lower()
        if "notauthorized" in joined_fault or "unauthorized" in joined_fault:
            return True, True, None, None, None, True
        return False, False, None, None, None, True

    if status != 200:
        return False, False, None, None, None, True

    if expect_device_info:
        if has_device_info_resp or manufacturer is not None or model is not None:
            return True, False, manufacturer, model, hardware, True
        return False, False, None, None, None, True

    if has_date_time_resp:
        return True, False, None, None, None, True

    return False, False, None, None, None, True


async def _send_onvif_soap_request(
    session: aiohttp.ClientSession,
    xaddr: str,
    soap_body: bytes,
    timeout_seconds: float,
    *,
    expect_device_info: bool,
) -> tuple[bool, bool, str | None, str | None, str | None, int | None, bool, bool]:
    """Send a single bounded SOAP POST request without redirects."""
    timeout = aiohttp.ClientTimeout(
        total=timeout_seconds,
        connect=timeout_seconds,
        sock_connect=timeout_seconds,
        sock_read=timeout_seconds,
    )
    headers = {"Content-Type": "application/soap+xml; charset=utf-8"}

    try:
        async with session.post(
            xaddr,
            data=soap_body,
            headers=headers,
            allow_redirects=False,
            timeout=timeout,
        ) as resp:
            status = int(resp.status)
            if status in (401, 403):
                return True, True, None, None, None, status, True, False
            body, truncated = await _read_bounded_http_body(
                resp, max_bytes=MAX_HTTP_RESPONSE_BYTES
            )
            if truncated:
                logger.debug(
                    "ONVIF response from %s exceeded %d bytes",
                    xaddr,
                    MAX_HTTP_RESPONSE_BYTES,
                )
                return False, False, None, None, None, status, False, False
    except TimeoutError as err:
        logger.debug("ONVIF SOAP probe timed out for %s: %s", xaddr, err)
        return False, False, None, None, None, None, False, True
    except (aiohttp.ClientError, OSError) as err:
        logger.debug("ONVIF SOAP probe failed for %s: %s", xaddr, err)
        return False, False, None, None, None, None, False, False

    (
        detected,
        requires_auth,
        manufacturer,
        model,
        hardware,
        is_soap,
    ) = _parse_onvif_soap_response(body, status, expect_device_info=expect_device_info)
    return (
        detected,
        requires_auth,
        manufacturer,
        model,
        hardware,
        status,
        is_soap,
        False,
    )


async def _probe_host_onvif_http(
    session: aiohttp.ClientSession,
    host_ip: str,
    open_http_ports: list[int],
    sem: asyncio.Semaphore,
    tracker: _DeadlineTracker,
) -> OnvifHttpProbeResult:
    """Probe open HTTP/ONVIF ports on one host for ONVIF device service."""
    async with sem:
        for port in open_http_ports:
            remaining = tracker.remaining()
            if remaining <= 0:
                tracker.mark_truncated()
                break

            capped_by_deadline = remaining < PER_PORT_TIMEOUT_SECONDS
            per_req_timeout = min(PER_PORT_TIMEOUT_SECONDS, remaining)
            xaddr = (
                f"http://{host_ip}/onvif/device_service"
                if port == 80
                else f"http://{host_ip}:{port}/onvif/device_service"
            )

            (
                detected,
                requires_auth,
                manufacturer,
                model,
                hardware,
                status,
                is_soap,
                timed_out,
            ) = await _send_onvif_soap_request(
                session,
                xaddr,
                _GET_DEVICE_INFORMATION_SOAP,
                per_req_timeout,
                expect_device_info=True,
            )
            if timed_out and (capped_by_deadline or tracker.remaining() <= 0):
                tracker.mark_truncated()
            if detected:
                return OnvifHttpProbeResult(
                    detected=True,
                    onvif_port=port,
                    xaddr=xaddr,
                    manufacturer=manufacturer,
                    model=model,
                    hardware=hardware,
                    requires_auth=requires_auth,
                )

            # Retry with pre-auth GetSystemDateAndTime if endpoint responded
            # with a SOAP envelope or non-404 HTTP error status (e.g. 400/500).
            if is_soap or (status is not None and status in (400, 405, 500, 501)):
                remaining = tracker.remaining()
                if remaining <= 0:
                    tracker.mark_truncated()
                    break
                capped_dt = remaining < PER_PORT_TIMEOUT_SECONDS
                (
                    dt_detected,
                    dt_requires_auth,
                    _,
                    _,
                    _,
                    _,
                    _,
                    dt_timed_out,
                ) = await _send_onvif_soap_request(
                    session,
                    xaddr,
                    _GET_SYSTEM_DATE_AND_TIME_SOAP,
                    min(PER_PORT_TIMEOUT_SECONDS, remaining),
                    expect_device_info=False,
                )
                if dt_timed_out and (capped_dt or tracker.remaining() <= 0):
                    tracker.mark_truncated()
                if dt_detected:
                    return OnvifHttpProbeResult(
                        detected=True,
                        onvif_port=port,
                        xaddr=xaddr,
                        requires_auth=dt_requires_auth,
                    )

    return OnvifHttpProbeResult(detected=False)


async def _probe_tcp_port(
    host_ip: str,
    port: int,
    sem: asyncio.Semaphore,
    tracker: _DeadlineTracker,
    base_timeout: float,
    open_ports_by_ip: dict[str, set[int]],
) -> None:
    """Attempt a single bounded TCP connect to host_ip:port."""
    async with sem:
        remaining = tracker.remaining()
        if remaining <= 0:
            tracker.mark_truncated()
            return
        capped_by_deadline = remaining < base_timeout
        timeout = min(base_timeout, remaining)
        writer: asyncio.StreamWriter | None = None
        try:
            _reader, writer = await asyncio.wait_for(
                asyncio.open_connection(host_ip, port),
                timeout=timeout,
            )
            open_ports_by_ip.setdefault(host_ip, set()).add(port)
        except TimeoutError:
            if capped_by_deadline or tracker.remaining() <= 0:
                tracker.mark_truncated()
            return
        except OSError:
            return
        except asyncio.CancelledError:
            tracker.mark_truncated()
            if writer is not None:
                writer.close()
                writer = None
            raise
        finally:
            if writer is not None:
                writer.close()
                try:
                    await asyncio.wait_for(writer.wait_closed(), timeout=0.05)
                except (OSError, TimeoutError):
                    pass


async def _await_tasks_until_deadline(
    tasks: list[asyncio.Task[Any]],
    tracker: _DeadlineTracker,
) -> None:
    """Await tasks up to tracker.deadline, cancelling pending tasks cleanly."""
    if not tasks:
        return

    timeout = max(0.0, tracker.remaining())
    done, pending = await asyncio.wait(tasks, timeout=timeout)
    if done:
        await asyncio.gather(*done, return_exceptions=True)

    if pending:
        tracker.mark_truncated()
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)


async def _run_port_scan_and_onvif_probe(
    network: ipaddress.IPv4Network,
    timeout_seconds: float,
    tracker: _DeadlineTracker,
    devices_by_ip: dict[str, _DeviceBuilder],
) -> None:
    """Run Tier 3 TCP port probe and unauthenticated ONVIF HTTP SOAP probe."""
    hosts = [str(ip) for ip in network.hosts()][:MAX_UNICAST_HOSTS]
    open_ports_by_ip: dict[str, set[int]] = {}
    tcp_sem = asyncio.Semaphore(TCP_PROBE_SEMAPHORE_LIMIT)
    base_port_timeout = min(timeout_seconds, PER_PORT_TIMEOUT_SECONDS)

    tcp_tasks = [
        asyncio.create_task(
            _probe_tcp_port(
                host_ip,
                port,
                tcp_sem,
                tracker,
                base_port_timeout,
                open_ports_by_ip,
            )
        )
        for host_ip in hosts
        for port in DEFAULT_PROBE_PORTS
    ]
    await _await_tasks_until_deadline(tcp_tasks, tracker)

    http_probe_results: dict[str, OnvifHttpProbeResult] = {}
    hosts_with_http = [
        (ip, [p for p in HTTP_ONVIF_PROBE_PORTS if p in ports])
        for ip, ports in sorted(
            open_ports_by_ip.items(),
            key=lambda item: ipaddress.IPv4Address(item[0]),
        )
    ]
    hosts_with_http = [(ip, ports) for ip, ports in hosts_with_http if ports]

    if hosts_with_http and tracker.remaining() > 0:
        http_sem = asyncio.Semaphore(HTTP_PROBE_SEMAPHORE_LIMIT)
        connector = aiohttp.TCPConnector(limit=HTTP_PROBE_SEMAPHORE_LIMIT)
        async with aiohttp.ClientSession(
            connector=connector,
            trust_env=False,
        ) as session:

            async def probe_and_store(ip: str, ports: list[int]) -> None:
                http_probe_results[ip] = await _probe_host_onvif_http(
                    session, ip, ports, http_sem, tracker
                )

            http_tasks = [
                asyncio.create_task(probe_and_store(ip, ports))
                for ip, ports in hosts_with_http
            ]
            await _await_tasks_until_deadline(http_tasks, tracker)
    elif hosts_with_http:
        tracker.mark_truncated()

    for host_ip, open_ports in open_ports_by_ip.items():
        probe_res = http_probe_results.get(host_ip)
        is_existing = host_ip in devices_by_ip
        has_rtsp = RTSP_PORT in open_ports
        has_onvif = probe_res is not None and probe_res.detected

        if not (is_existing or has_rtsp or has_onvif):
            continue

        builder = devices_by_ip.get(host_ip)
        if builder is None:
            builder = _DeviceBuilder(ip=host_ip)
            devices_by_ip[host_ip] = builder

        builder.add_method(METHOD_PORT_SCAN)
        builder.open_ports.update(open_ports)

        if probe_res is not None and probe_res.detected:
            if builder.onvif_port is None and probe_res.onvif_port is not None:
                builder.onvif_port = probe_res.onvif_port
            if probe_res.xaddr:
                builder.add_xaddr(probe_res.xaddr)
            if builder.manufacturer is None and probe_res.manufacturer:
                builder.manufacturer = probe_res.manufacturer
            if builder.model is None and probe_res.model:
                builder.model = probe_res.model
            if builder.hardware is None and probe_res.hardware:
                builder.hardware = probe_res.hardware
            if probe_res.requires_auth:
                builder.requires_auth = True


def _extract_host_from_target(target: str) -> str | None:
    """Safely extract hostname or IP from a camera config host or stream URL."""
    cleaned = target.strip()
    if not cleaned or _has_control_chars(cleaned):
        return None

    candidate = cleaned if "://" in cleaned else f"//{cleaned}"
    try:
        parsed = urlsplit(candidate)
    except ValueError:
        return None

    hostname = parsed.hostname
    if not hostname:
        return None
    return hostname.strip().lower()


def find_configured_cameras_by_ip(config: FrigateConfig | None) -> dict[str, list[str]]:
    """Map IPv4 addresses referenced in FrigateConfig.cameras to camera names.

    Inspects ``cam.onvif.host`` and ``cam.ffmpeg.inputs[*].path`` via
    ``urlsplit`` without returning or logging credentials or raw stream URLs.
    """
    if config is None:
        return {}

    cameras = getattr(config, "cameras", None)
    if not cameras:
        return {}

    by_ip: dict[str, set[str]] = {}
    for cam_name, cam in cameras.items():
        if not isinstance(cam_name, str) or cam_name.startswith(REPLAY_CAMERA_PREFIX):
            continue

        targets: list[str] = []
        onvif_cfg = getattr(cam, "onvif", None)
        onvif_host = getattr(onvif_cfg, "host", None)
        if isinstance(onvif_host, str) and onvif_host:
            targets.append(onvif_host)

        ffmpeg_cfg = getattr(cam, "ffmpeg", None)
        inputs = getattr(ffmpeg_cfg, "inputs", None) or ()
        for cam_input in inputs:
            path = getattr(cam_input, "path", None)
            if isinstance(path, str) and path:
                targets.append(path)

        for target in targets:
            host = _extract_host_from_target(target)
            if not host:
                continue
            try:
                addr = ipaddress.ip_address(host)
            except ValueError:
                continue
            if isinstance(addr, ipaddress.IPv4Address):
                by_ip.setdefault(str(addr), set()).add(cam_name)

    return {ip: sorted(names) for ip, names in by_ip.items()}


def _get_primary_ipv4() -> ipaddress.IPv4Address | None:
    """Determine the host's primary outbound IPv4 address without network I/O."""
    sock: socket.socket | None = None
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.connect(("192.0.2.1", 80))
        ip_str = sock.getsockname()[0]
        parsed = ipaddress.ip_address(ip_str)
        return parsed if isinstance(parsed, ipaddress.IPv4Address) else None
    except (OSError, ValueError):
        return None
    finally:
        if sock is not None:
            sock.close()


def _is_docker_bridge_suspected() -> bool:
    """Return True if running inside Docker or using a Docker bridge primary IP."""
    if os.path.exists("/.dockerenv"):
        return True

    primary = _get_primary_ipv4()
    if primary is None:
        return False

    octets = primary.packed
    return octets[0] == 172 and 17 <= octets[1] <= 31


async def discover_cameras_on_lan(
    config: FrigateConfig | None = None,
    *,
    subnet: str | None = None,
    timeout_seconds: float = 2.0,
    include_port_scan: bool = False,
    total_timeout_seconds: float = MAX_TOTAL_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Execute 3-tier ONVIF and LAN camera discovery.

    Args:
        config: Optional FrigateConfig for cross-referencing existing cameras.
        subnet: Optional validated IPv4 CIDR (``/24`` or narrower) for Tier 2/3.
        timeout_seconds: Per-tier probe timeout in seconds.
        include_port_scan: Always run Tier 3 TCP/ONVIF probe when subnet is set.
        total_timeout_seconds: Hard wall-clock cap for the entire discovery run.

    Returns:
        Dictionary matching the FalconView camera discovery JSON contract.
    """
    network = validate_discovery_subnet(subnet) if subnet is not None else None
    started = time.monotonic()
    effective_total = min(max(total_timeout_seconds, 0.01), MAX_TOTAL_TIMEOUT_SECONDS)
    tracker = _DeadlineTracker(deadline=started + effective_total)

    devices_by_ip: dict[str, _DeviceBuilder] = {}
    methods_tried: list[str] = []
    warnings: list[str] = []
    multicast_unavailable = False

    # Tier 1: UDP multicast WS-Discovery
    remaining = tracker.remaining()
    if remaining > 0:
        methods_tried.append(METHOD_WS_DISCOVERY_MULTICAST)
        if timeout_seconds > remaining:
            tracker.mark_truncated()
        multicast_ok = await _run_ws_discovery_multicast(
            timeout_seconds=min(timeout_seconds, remaining),
            devices_by_ip=devices_by_ip,
        )
        if not multicast_ok:
            multicast_unavailable = True
            warnings.append(
                "UDP multicast discovery is unavailable in this environment; "
                "specify a subnet to use unicast or port discovery"
            )
    else:
        tracker.mark_truncated()

    # Tier 2: UDP unicast WS-Discovery across validated subnet
    if network is not None:
        remaining = tracker.remaining()
        if remaining > 0:
            methods_tried.append(METHOD_WS_DISCOVERY_UNICAST)
            await _run_ws_discovery_unicast(
                network=network,
                timeout_seconds=min(timeout_seconds, remaining),
                tracker=tracker,
                devices_by_ip=devices_by_ip,
                warnings=warnings,
            )
        else:
            tracker.mark_truncated()

    # Tier 3: TCP port probe and unauthenticated ONVIF HTTP SOAP probe
    if network is not None:
        has_device_in_subnet = any(
            ipaddress.IPv4Address(ip) in network for ip in devices_by_ip
        )
        if include_port_scan or not has_device_in_subnet:
            if tracker.remaining() > 0:
                methods_tried.append(METHOD_PORT_SCAN)
                await _run_port_scan_and_onvif_probe(
                    network=network,
                    timeout_seconds=timeout_seconds,
                    tracker=tracker,
                    devices_by_ip=devices_by_ip,
                )
            else:
                tracker.mark_truncated()

    if tracker.truncated:
        warnings.append(
            "Discovery reached total timeout limit before all probes completed"
        )

    if multicast_unavailable:
        network_mode_hint = "multicast_unavailable"
    elif not devices_by_ip and _is_docker_bridge_suspected():
        network_mode_hint = "bridge_suspected"
        warnings.append(
            "No cameras responded to multicast discovery inside Docker; "
            "if running in bridge mode, specify a target subnet or use host networking"
        )
    else:
        network_mode_hint = "ok"

    configured_by_ip = find_configured_cameras_by_ip(config)
    sorted_builders = sorted(
        devices_by_ip.values(),
        key=lambda builder: ipaddress.IPv4Address(builder.ip),
    )
    devices = [
        builder.to_dict(configured_by_ip.get(builder.ip, []))
        for builder in sorted_builders
    ]

    elapsed_ms = max(0.0, round((time.monotonic() - started) * 1000.0, 1))
    return {
        "devices": devices,
        "methods_tried": methods_tried,
        "elapsed_ms": elapsed_ms,
        "network_mode_hint": network_mode_hint,
        "warnings": warnings,
    }
