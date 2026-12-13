"""SSRF guard, single-shot DNS pinning resolver, and safe HTTP helpers."""

import asyncio
import ipaddress
import re
import socket
from collections.abc import Iterable, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urlsplit

import aiohttp
from aiohttp.abc import AbstractResolver, ResolveResult
from yarl import URL

DEFAULT_BLOCKED_INTERNAL_PORTS: frozenset[int] = frozenset(
    {5000, 5001, 5002, 8082, 1984}
)
DEFAULT_CONNECT_TIMEOUT: float = 5.0
DEFAULT_TOTAL_TIMEOUT: float = 15.0
MAX_RESPONSE_BYTES: int = 64 * 1024

_CONTROL_CHARS = ("\r", "\n", "\x00")
_URL_RE = re.compile(r"https?://[^\s'\"<>]+", re.IGNORECASE)

_BLOCKED_IPV4_NETWORKS: tuple[ipaddress.IPv4Network, ...] = (
    ipaddress.IPv4Network("0.0.0.0/8"),
    ipaddress.IPv4Network("100.100.100.200/32"),  # Alibaba Cloud metadata
    ipaddress.IPv4Network("127.0.0.0/8"),
    ipaddress.IPv4Network("169.254.0.0/16"),
    ipaddress.IPv4Network("224.0.0.0/4"),
    ipaddress.IPv4Network("255.255.255.255/32"),
)

_BLOCKED_IPV6_NETWORKS: tuple[ipaddress.IPv6Network, ...] = (
    ipaddress.IPv6Network("::/128"),
    ipaddress.IPv6Network("::1/128"),
    ipaddress.IPv6Network("fe80::/10"),
    ipaddress.IPv6Network("ff00::/8"),
    ipaddress.IPv6Network("fd00:ec2::254/128"),  # AWS IPv6 IMDS
)

_NAT64_WKP_NETWORK = ipaddress.IPv6Network("64:ff9b::/96")
_NAT64_LOCAL_NETWORK = ipaddress.IPv6Network("64:ff9b:1::/48")


class SSRFError(ValueError):
    """Raised when an outbound target violates SSRF protection rules.

    Inherits from ValueError rather than OSError so aiohttp does not wrap it
    in ClientConnectorDNSError during resolution.
    """


@dataclass(frozen=True, slots=True)
class PinnedAddress:
    """Validated network address resolved from a target hostname."""

    family: int
    ip: str
    port: int
    hostname: str


@dataclass(frozen=True, slots=True)
class ValidatedUrl:
    """Validated HTTP(S) target URL before connection."""

    url: str
    scheme: str
    host: str
    port: int
    is_ip_literal: bool
    ip: str | None = None


def get_blocked_ports(config: Any | None = None) -> frozenset[int]:
    """Return the set of internal ports that outbound requests must never hit."""
    ports = set(DEFAULT_BLOCKED_INTERNAL_PORTS)
    networking = getattr(config, "networking", None)
    listen = getattr(networking, "listen", None)
    internal_port = getattr(listen, "internal_port", None)

    if isinstance(internal_port, int) and not isinstance(internal_port, bool):
        if 1 <= internal_port <= 65535:
            ports.add(internal_port)

    return frozenset(ports)


def validate_ip_address(
    value: str | ipaddress.IPv4Address | ipaddress.IPv6Address,
) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    """Validate an IP address, allowing RFC1918 and ULA while blocking dangerous ranges.

    Raises:
        SSRFError: If the IP belongs to loopback, link-local, unspecified,
            multicast, limited broadcast, or carries an IPv6 zone scope.
    """
    if isinstance(value, str):
        if "%" in value:
            raise SSRFError("Scoped IP addresses are blocked by SSRF policy")
        try:
            addr = ipaddress.ip_address(value)
        except ValueError:
            raise SSRFError("Target host is not a valid IP address") from None
    else:
        addr = value

    if isinstance(addr, ipaddress.IPv6Address):
        if addr.ipv4_mapped is not None:
            validate_ip_address(addr.ipv4_mapped)
            return addr

        if addr.sixtofour is not None:
            validate_ip_address(addr.sixtofour)

        if addr.teredo is not None:
            teredo_server, teredo_client = addr.teredo
            validate_ip_address(teredo_server)
            validate_ip_address(teredo_client)

        if addr in _NAT64_WKP_NETWORK:
            validate_ip_address(ipaddress.IPv4Address(addr.packed[12:16]))

        if addr in _NAT64_LOCAL_NETWORK:
            packed = addr.packed
            if packed[8] == 0 and packed[11:16] == b"\x00" * 5:
                # RFC 6052 /48 layout
                validate_ip_address(ipaddress.IPv4Address(packed[6:8] + packed[9:11]))
            elif packed[8] == 0 and packed[12:16] == b"\x00" * 4:
                # RFC 6052 /56 layout
                validate_ip_address(ipaddress.IPv4Address(packed[7:8] + packed[9:12]))
            elif (
                packed[8] == 0
                and packed[13:16] == b"\x00" * 3
                and packed[9:12] != b"\x00" * 3
            ):
                # RFC 6052 /64 layout (skip when bytes 9..11 are 0 so /96 subprefixes work)
                validate_ip_address(ipaddress.IPv4Address(packed[9:13]))
            else:
                # /96 sub-prefix under 64:ff9b:1::/48 (e.g. 64:ff9b:1::10.0.0.1)
                validate_ip_address(ipaddress.IPv4Address(packed[12:16]))

        if addr.is_loopback:
            raise SSRFError("Loopback addresses are blocked by SSRF policy")
        if addr.is_link_local:
            raise SSRFError("Link-local addresses are blocked by SSRF policy")
        if addr.is_unspecified:
            raise SSRFError("Unspecified addresses are blocked by SSRF policy")
        if addr.is_multicast:
            raise SSRFError("Multicast addresses are blocked by SSRF policy")

        for v6_net in _BLOCKED_IPV6_NETWORKS:
            if addr in v6_net:
                raise SSRFError("Target IPv6 address is blocked by SSRF policy")

        # Deprecated IPv4-compatible IPv6 addresses (::/96) other than :: and ::1.
        if int(addr) < (1 << 32):
            validate_ip_address(ipaddress.IPv4Address(int(addr)))

        return addr

    if addr.is_loopback:
        raise SSRFError("Loopback addresses are blocked by SSRF policy")
    if addr.is_link_local:
        raise SSRFError("Link-local addresses are blocked by SSRF policy")
    if addr.is_unspecified:
        raise SSRFError("Unspecified addresses are blocked by SSRF policy")
    if addr.is_multicast:
        raise SSRFError("Multicast addresses are blocked by SSRF policy")

    for v4_net in _BLOCKED_IPV4_NETWORKS:
        if addr in v4_net:
            raise SSRFError("Target IPv4 address is blocked by SSRF policy")

    return addr


def _normalize_host(raw_host: str) -> str:
    host = raw_host.strip()
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    return host.rstrip(".").lower()


def _check_hostname_policy(
    host: str,
) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """Validate hostname rules and return parsed IP if host is an IP literal."""
    if not host or any(ch in host for ch in _CONTROL_CHARS):
        raise SSRFError("Target host is invalid")

    if host == "localhost" or host.endswith(".localhost"):
        raise SSRFError("Loopback hostname is blocked by SSRF policy")

    if "%" in host:
        raise SSRFError("Scoped IP addresses are blocked by SSRF policy")

    if ":" in host:
        return validate_ip_address(host)

    # Check standard dotted IPv4 as well as shorthand/octal/decimal forms that
    # aiohttp's is_ip_address() heuristic treats as literals without DNS.
    try:
        packed = socket.inet_aton(host)
    except OSError:
        if host.replace(".", "").isdigit():
            raise SSRFError("Malformed numeric IP host is blocked") from None
        return None

    addr = ipaddress.IPv4Address(packed)
    validate_ip_address(addr)
    if str(addr) != host:
        raise SSRFError("Non-canonical IPv4 literals are blocked by SSRF policy")
    return addr


def validate_port(
    port: int, blocked_ports: AbstractSet[int] = DEFAULT_BLOCKED_INTERNAL_PORTS
) -> int:
    """Validate port bounds and reject blocked internal service ports."""
    if isinstance(port, bool) or not isinstance(port, int) or not (1 <= port <= 65535):
        raise SSRFError("Target port is out of range")

    if port in blocked_ports:
        raise SSRFError(f"Target port {port} is blocked by SSRF policy")

    return port


def validate_url(
    url: str,
    *,
    blocked_ports: AbstractSet[int] = DEFAULT_BLOCKED_INTERNAL_PORTS,
) -> ValidatedUrl:
    """Validate an HTTP(S) URL against SSRF policy before initiating I/O."""
    if not isinstance(url, str) or not url or any(ch in url for ch in _CONTROL_CHARS):
        raise SSRFError("Target URL is invalid")

    try:
        parts = urlsplit(url)
        yarl_url = URL(url)
    except ValueError:
        raise SSRFError("Target URL could not be parsed") from None

    scheme = parts.scheme.lower()
    if scheme not in ("http", "https") or yarl_url.scheme.lower() != scheme:
        raise SSRFError("Target URL scheme must be http or https")

    if not parts.netloc or "\\" in parts.netloc:
        raise SSRFError("Target URL authority is invalid")

    if parts.hostname is None or yarl_url.raw_host is None:
        raise SSRFError("Target URL must include a host")

    host_split = _normalize_host(parts.hostname)
    host_yarl = _normalize_host(yarl_url.raw_host)
    if host_split != host_yarl:
        raise SSRFError("Target URL host is ambiguous")

    default_port = 443 if scheme == "https" else 80
    try:
        split_port = parts.port if parts.port is not None else default_port
    except ValueError:
        raise SSRFError("Target URL port is invalid") from None

    yarl_port = yarl_url.port if yarl_url.port is not None else default_port
    if split_port != yarl_port:
        raise SSRFError("Target URL port is ambiguous")

    port = validate_port(split_port, blocked_ports)
    literal_ip = _check_hostname_policy(host_split)

    return ValidatedUrl(
        url=url,
        scheme=scheme,
        host=host_split,
        port=port,
        is_ip_literal=literal_ip is not None,
        ip=str(literal_ip) if literal_ip is not None else None,
    )


def _build_pinned_addresses(
    hostname: str,
    port: int,
    infos: Sequence[tuple[Any, ...]],
) -> list[PinnedAddress]:
    pinned: list[PinnedAddress] = []
    seen: set[tuple[int, str, int]] = set()

    for family, _socktype, _proto, _canonname, sockaddr in infos:
        if not sockaddr or not isinstance(sockaddr[0], str):
            continue
        validated = validate_ip_address(sockaddr[0])
        ip_str = str(validated)
        key = (int(family), ip_str, port)
        if key in seen:
            continue
        seen.add(key)
        pinned.append(
            PinnedAddress(
                family=int(family),
                ip=ip_str,
                port=port,
                hostname=hostname,
            )
        )

    if not pinned:
        raise SSRFError("DNS resolution returned no usable addresses")

    return pinned


def resolve_and_validate_host(
    host: str,
    port: int,
    *,
    blocked_ports: AbstractSet[int] = DEFAULT_BLOCKED_INTERNAL_PORTS,
    family: int = socket.AF_UNSPEC,
) -> list[PinnedAddress]:
    """Synchronously resolve and validate a host once for IP pinning."""
    validate_port(port, blocked_ports)
    clean_host = _normalize_host(host)
    literal_ip = _check_hostname_policy(clean_host)

    if literal_ip is not None:
        addr_family = (
            socket.AF_INET6
            if isinstance(literal_ip, ipaddress.IPv6Address)
            else socket.AF_INET
        )
        return [
            PinnedAddress(
                family=addr_family,
                ip=str(literal_ip),
                port=port,
                hostname=clean_host,
            )
        ]

    infos = socket.getaddrinfo(
        clean_host,
        port,
        family=family,
        type=socket.SOCK_STREAM,
        proto=socket.IPPROTO_TCP,
    )
    return _build_pinned_addresses(clean_host, port, infos)


class SSRFValidatingResolver(AbstractResolver):
    """aiohttp resolver that performs a single DNS lookup and pins validated IPs.

    Returning the original ``hostname`` alongside the pinned ``host`` IP lets
    aiohttp preserve the HTTP ``Host`` header, TLS SNI server_hostname, and X.509
    certificate verification while connecting directly to the validated IP.
    """

    def __init__(
        self, blocked_ports: AbstractSet[int] = DEFAULT_BLOCKED_INTERNAL_PORTS
    ) -> None:
        self._blocked_ports = frozenset(blocked_ports)

    async def resolve(
        self,
        host: str,
        port: int = 0,
        family: socket.AddressFamily = socket.AF_UNSPEC,
    ) -> list[ResolveResult]:
        if port:
            validate_port(port, self._blocked_ports)

        clean_host = _normalize_host(host)
        literal_ip = _check_hostname_policy(clean_host)

        if literal_ip is not None:
            addr_family = (
                socket.AF_INET6
                if isinstance(literal_ip, ipaddress.IPv6Address)
                else socket.AF_INET
            )
            return [
                {
                    "hostname": host,
                    "host": str(literal_ip),
                    "port": port,
                    "family": addr_family,
                    "proto": socket.IPPROTO_TCP,
                    "flags": socket.AI_NUMERICHOST,
                }
            ]

        loop = asyncio.get_running_loop()
        infos = await loop.getaddrinfo(
            clean_host,
            port,
            family=family,
            type=socket.SOCK_STREAM,
            proto=socket.IPPROTO_TCP,
        )
        pinned = _build_pinned_addresses(host, port, infos)
        return [
            {
                "hostname": host,
                "host": addr.ip,
                "port": addr.port,
                "family": addr.family,
                "proto": socket.IPPROTO_TCP,
                "flags": socket.AI_NUMERICHOST,
            }
            for addr in pinned
        ]

    async def close(self) -> None:
        return None


def build_timeout(
    connect_timeout: float = DEFAULT_CONNECT_TIMEOUT,
    total_timeout: float = DEFAULT_TOTAL_TIMEOUT,
) -> aiohttp.ClientTimeout:
    """Build explicit connect and total timeouts for outbound HTTP requests."""
    return aiohttp.ClientTimeout(
        total=total_timeout,
        connect=connect_timeout,
        sock_connect=connect_timeout,
        sock_read=total_timeout,
    )


def create_ssrf_connector(
    *,
    blocked_ports: AbstractSet[int] = DEFAULT_BLOCKED_INTERNAL_PORTS,
    force_close: bool = False,
) -> aiohttp.TCPConnector:
    """Create an aiohttp TCPConnector with DNS pinning and no stale DNS cache."""
    return aiohttp.TCPConnector(
        resolver=SSRFValidatingResolver(blocked_ports=blocked_ports),
        use_dns_cache=False,
        force_close=force_close,
    )


def create_ssrf_session(
    *,
    blocked_ports: AbstractSet[int] = DEFAULT_BLOCKED_INTERNAL_PORTS,
    connect_timeout: float = DEFAULT_CONNECT_TIMEOUT,
    total_timeout: float = DEFAULT_TOTAL_TIMEOUT,
    force_close: bool = False,
) -> aiohttp.ClientSession:
    """Create an aiohttp ClientSession configured with SSRF protections."""
    connector = create_ssrf_connector(
        blocked_ports=blocked_ports,
        force_close=force_close,
    )
    return aiohttp.ClientSession(
        connector=connector,
        timeout=build_timeout(connect_timeout, total_timeout),
        trust_env=False,
    )


async def read_capped_body(
    resp: aiohttp.ClientResponse,
    max_bytes: int = MAX_RESPONSE_BYTES,
) -> tuple[bytes, bool]:
    """Read at most ``max_bytes`` from a response stream.

    Returns:
        Tuple of (body_bytes, was_truncated).
    """
    chunks: list[bytes] = []
    remaining = max_bytes
    truncated = False

    async for chunk in resp.content.iter_chunked(min(max(max_bytes, 1), 8192)):
        if not chunk:
            continue
        if len(chunk) > remaining:
            chunks.append(chunk[:remaining])
            truncated = True
            break
        chunks.append(chunk)
        remaining -= len(chunk)
        if remaining == 0:
            # Check if there is any trailing byte without reading the whole body.
            extra = await resp.content.read(1)
            if extra:
                truncated = True
            break

    if truncated:
        resp.close()

    return b"".join(chunks), truncated


def _redact_url_match(match: re.Match[str]) -> str:
    raw = match.group(0)
    try:
        parts = urlsplit(raw)
        host = parts.hostname or "redacted-host"
        if parts.port:
            host = f"{host}:{parts.port}"
        return f"{parts.scheme}://{host}/[REDACTED]"
    except ValueError:
        return "[REDACTED_URL]"


def sanitize_error_message(
    exc: BaseException | str,
    secrets: Iterable[str] = (),
    max_length: int = 500,
) -> str:
    """Return a clean error string with secrets and URL paths/queries stripped."""
    if isinstance(exc, SSRFError):
        return str(exc)[:max_length]

    if isinstance(exc, asyncio.TimeoutError):
        return "Request timed out"

    text = str(exc).strip()
    if not text and isinstance(exc, BaseException):
        text = type(exc).__name__

    for secret in secrets:
        if not secret:
            continue
        text = text.replace(secret, "[REDACTED]")
        encoded = quote(secret, safe="")
        if encoded and encoded != secret:
            text = text.replace(encoded, "[REDACTED]")

    text = _URL_RE.sub(_redact_url_match, text)

    if len(text) > max_length:
        text = text[: max_length - 3] + "..."

    return text
