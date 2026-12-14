"""Tests for FalconView Milestone B5 3-tier ONVIF & LAN camera discovery."""

import asyncio
import ipaddress
import json
import socket
import threading
import time
import unittest
from typing import Any
from unittest.mock import MagicMock, patch

from aiohttp import web
from fastapi.testclient import TestClient

from frigate.api import falconview_discover
from frigate.api.falconview_discover import reset_discovery_state
from frigate.test.http_api.base_http_test import AuthTestClient, BaseTestHttp
from frigate.util import onvif_discovery
from frigate.util.onvif_discovery import (
    MAX_DATAGRAM_BYTES,
    MAX_HTTP_RESPONSE_BYTES,
    build_ws_discovery_probe,
    discover_cameras_on_lan,
    find_configured_cameras_by_ip,
    parse_probe_matches,
    validate_discovery_subnet,
)

DISCOVER_URL = "/falconview/cameras/discover"

DEVICE_KEYS = {
    "ip",
    "onvif_port",
    "rtsp_port",
    "open_ports",
    "xaddrs",
    "name",
    "manufacturer",
    "model",
    "hardware",
    "scopes",
    "discovery_methods",
    "requires_auth",
    "already_configured",
    "configured_cameras",
}

RESPONSE_KEYS = {
    "devices",
    "methods_tried",
    "elapsed_ms",
    "network_mode_hint",
    "warnings",
}


def _probe_matches_xml(
    entries: list[tuple[str, list[str]]],
    *,
    soap11: bool = False,
) -> bytes:
    ns_s = (
        "http://schemas.xmlsoap.org/soap/envelope/"
        if soap11
        else "http://www.w3.org/2003/05/soap-envelope"
    )
    ns_d = "http://schemas.xmlsoap.org/ws/2005/04/discovery"
    parts = [
        f'<s:Envelope xmlns:s="{ns_s}" xmlns:d="{ns_d}">',
        "<s:Body><d:ProbeMatches>",
    ]
    for xaddrs, scopes in entries:
        parts.append("<d:ProbeMatch>")
        if xaddrs is not None:
            parts.append(f"<d:XAddrs>{xaddrs}</d:XAddrs>")
        if scopes:
            parts.append(f"<d:Scopes>{' '.join(scopes)}</d:Scopes>")
        parts.append("</d:ProbeMatch>")
    parts.append("</d:ProbeMatches></s:Body></s:Envelope>")
    return "".join(parts).encode("utf-8")


def _device_info_soap(manufacturer: str, model: str, hardware: str = "HW1") -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" '
        'xmlns:tds="http://www.onvif.org/ver10/device/wsdl">'
        "<s:Body><tds:GetDeviceInformationResponse>"
        f"<tds:Manufacturer>{manufacturer}</tds:Manufacturer>"
        f"<tds:Model>{model}</tds:Model>"
        "<tds:FirmwareVersion>1.0.0</tds:FirmwareVersion>"
        "<tds:SerialNumber>SN12345</tds:SerialNumber>"
        f"<tds:HardwareId>{hardware}</tds:HardwareId>"
        "</tds:GetDeviceInformationResponse></s:Body></s:Envelope>"
    )


def _date_time_soap() -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" '
        'xmlns:tds="http://www.onvif.org/ver10/device/wsdl">'
        "<s:Body><tds:GetSystemDateAndTimeResponse>"
        "<tds:SystemDateAndTime><tds:DateTimeType>NTP</tds:DateTimeType>"
        "</tds:SystemDateAndTime>"
        "</tds:GetSystemDateAndTimeResponse></s:Body></s:Envelope>"
    )


def _not_authorized_soap() -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" '
        'xmlns:ter="http://www.onvif.org/ver10/error">'
        "<s:Body><s:Fault>"
        "<s:Code><s:Value>s:Sender</s:Value>"
        "<s:Subcode><s:Value>ter:NotAuthorized</s:Value></s:Subcode></s:Code>"
        "<s:Reason><s:Text>Sender not Authorized</s:Text></s:Reason>"
        "</s:Fault></s:Body></s:Envelope>"
    )


class _LoopbackHttpServer:
    """Ephemeral aiohttp HTTP server bound to 127.0.0.1 for Tier 3 tests."""

    def __init__(self, handler: Any) -> None:
        self._handler = handler
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self.port: int = 0

    def __enter__(self) -> "_LoopbackHttpServer":
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        if not self._ready.wait(timeout=5.0):
            raise TimeoutError("Timed out starting loopback HTTP test server")
        return self

    def __exit__(self, *args: Any) -> None:
        if self._loop is not None:
            self._loop.call_soon_threadsafe(self._loop.stop)
        if self._thread is not None:
            self._thread.join(timeout=5.0)

    def _run(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", self._handler)
        runner = web.AppRunner(app)
        loop.run_until_complete(runner.setup())
        site = web.TCPSite(runner, "127.0.0.1", 0)
        loop.run_until_complete(site.start())
        sockets = site._server.sockets  # type: ignore[union-attr]
        self.port = int(sockets[0].getsockname()[1])
        self._ready.set()
        try:
            loop.run_forever()
        finally:
            loop.run_until_complete(runner.cleanup())
            loop.close()


class _FakeUdpTransport:
    """In-memory DatagramTransport stub for WS-Discovery tests."""

    def __init__(
        self,
        protocol: asyncio.DatagramProtocol,
        responder: Any,
    ) -> None:
        self.protocol = protocol
        self.responder = responder
        self.sent: list[tuple[bytes, tuple[str, int]]] = []
        self.closed = False

    def sendto(self, data: bytes, addr: tuple[str, int]) -> None:
        self.sent.append((data, addr))
        self.responder(self, data, addr)

    def close(self) -> None:
        self.closed = True


class _FakeUdpSocket:
    """In-memory UDP socket stub tracking socket options and clean closure."""

    def __init__(self, *, bind_error: OSError | None = None) -> None:
        self.bind_error = bind_error
        self.closed = False
        self.options: list[tuple[int, int, int]] = []
        self.bound_addr: tuple[str, int] | None = None

    def setblocking(self, flag: bool) -> None:
        return None

    def setsockopt(self, level: int, optname: int, value: int) -> None:
        self.options.append((level, optname, value))

    def bind(self, addr: tuple[str, int]) -> None:
        if self.bind_error is not None:
            raise self.bind_error
        self.bound_addr = addr

    def connect(self, addr: tuple[str, int]) -> None:
        return None

    def getsockname(self) -> tuple[str, int]:
        return self.bound_addr or ("192.168.1.10", 0)

    def close(self) -> None:
        self.closed = True


class TestSubnetValidation(unittest.TestCase):
    def test_valid_rfc1918_subnets(self) -> None:
        cases = [
            ("192.168.1.0/24", "192.168.1.0/24"),
            (" 192.168.1.55/24 ", "192.168.1.0/24"),
            ("192.168.1.16/28", "192.168.1.16/28"),
            ("10.10.20.0/24", "10.10.20.0/24"),
            ("172.16.5.0/25", "172.16.5.0/25"),
            ("172.31.255.0/24", "172.31.255.0/24"),
            ("192.168.1.21", "192.168.1.21/32"),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                net = validate_discovery_subnet(raw)
                self.assertIsInstance(net, ipaddress.IPv4Network)
                self.assertEqual(str(net), expected)

    def test_rejects_restricted_and_invalid_subnets(self) -> None:
        bad_subnets = [
            "",
            "   ",
            "not-a-subnet",
            "192.168.0.0/23",
            "192.168.0.0/16",
            "10.0.0.0/8",
            "172.16.0.0/16",
            "8.8.8.0/24",
            "1.1.1.0/24",
            "172.15.0.0/24",
            "172.32.0.0/24",
            "127.0.0.0/24",
            "127.0.0.1/32",
            "169.254.0.0/24",
            "169.254.169.254/32",
            "100.64.0.0/24",
            "100.100.100.0/24",
            "224.0.0.0/24",
            "239.255.255.0/24",
            "0.0.0.0/24",
            "0.0.0.0/32",
            "192.0.2.0/24",
            "198.18.0.0/24",
            "240.0.0.0/24",
            "fd00::/64",
            "fe80::/64",
            "::1/128",
            "192.168.1.0/24\n",
            "192.168.1.0%eth0/24",
        ]
        for raw in bad_subnets:
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError):
                    validate_discovery_subnet(raw)

        with self.assertRaises(ValueError):
            validate_discovery_subnet(123)  # type: ignore[arg-type]


class TestWsDiscoveryXmlParsing(unittest.TestCase):
    def test_build_probe_contains_nvt_type(self) -> None:
        probe = build_ws_discovery_probe("12345678-1234-5678-1234-567812345678")
        self.assertIn(b"NetworkVideoTransmitter", probe)
        self.assertIn(b"uuid:12345678-1234-5678-1234-567812345678", probe)

    def test_parses_scopes_xaddrs_and_prefers_sender_ip(self) -> None:
        payload = _probe_matches_xml(
            [
                (
                    "http://10.0.0.99:8000/onvif/device_service "
                    "http://192.168.1.21:8080/onvif/device_service",
                    [
                        "onvif://www.onvif.org/type/Network_Video_Transmitter",
                        "onvif://www.onvif.org/name/Front%20Door",
                        "onvif://www.onvif.org/hardware/IPC-T5442T",
                        "onvif://www.onvif.org/location/Porch",
                    ],
                )
            ],
            soap11=True,
        )
        matches = parse_probe_matches(payload, sender_ip="192.168.1.21")
        self.assertEqual(len(matches), 1)
        m = matches[0]
        self.assertEqual(m.ip, "192.168.1.21")
        self.assertEqual(m.onvif_port, 8080)
        self.assertEqual(m.xaddrs, ("http://192.168.1.21:8080/onvif/device_service",))
        self.assertEqual(m.name, "Front Door")
        self.assertEqual(m.hardware, "IPC-T5442T")
        self.assertEqual(len(m.scopes), 4)

    def test_ignores_unsafe_xaddrs_and_keeps_valid_lan_xaddr(self) -> None:
        payload = _probe_matches_xml(
            [
                (
                    "http://127.0.0.1/onvif/device_service "
                    "http://169.254.169.254/latest/meta-data/ "
                    "http://0.0.0.0/onvif/device_service "
                    "http://100.64.0.10/onvif/device_service "
                    "http://8.8.8.8/onvif/device_service "
                    "http://[::1]/onvif/device_service "
                    "http://user:pass@192.168.1.21/onvif/device_service "
                    "http://192.168.1.21/onvif/device_service",
                    ["onvif://www.onvif.org/name/CamA"],
                ),
                (
                    "http://127.0.0.1:8080/onvif/device_service "
                    "http://0.0.0.0/onvif/device_service",
                    ["onvif://www.onvif.org/name/EvilCam"],
                ),
            ]
        )
        matches = parse_probe_matches(payload, sender_ip="192.168.1.21")
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0].ip, "192.168.1.21")
        self.assertEqual(matches[0].onvif_port, 80)
        self.assertEqual(
            matches[0].xaddrs, ("http://192.168.1.21/onvif/device_service",)
        )

    def test_rejects_doctype_entity_and_oversized_before_xml_parse(self) -> None:
        xxe_payloads = [
            b'<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><a/>',
            b'<?xml version="1.0"?><!doctype root><a/>',
            b'<?xml version="1.0"?><! ENTITY x "1"><a/>',
            "<!DOCTYPE foo><a/>".encode("utf-16-le"),
        ]
        with patch("frigate.util.onvif_discovery.ET.fromstring") as mock_fromstring:
            for bad in xxe_payloads:
                with self.subTest(payload=bad[:30]):
                    with self.assertRaises(ValueError):
                        parse_probe_matches(bad)

            oversized = (
                b"<ProbeMatches>" + b"A" * MAX_DATAGRAM_BYTES + b"</ProbeMatches>"
            )
            with self.assertRaises(ValueError):
                parse_probe_matches(oversized)

        mock_fromstring.assert_not_called()

    def test_malformed_xml_raises_value_error(self) -> None:
        with self.assertRaises(ValueError):
            parse_probe_matches(b"<ProbeMatches><broken>")


class TestThreeTierDiscovery(unittest.TestCase):
    def _patch_udp(self, responder: Any, *, bind_error: OSError | None = None):
        sockets: list[_FakeUdpSocket] = []
        transports: list[_FakeUdpTransport] = []
        real_socket = socket.socket

        def socket_factory(*args: Any, **kwargs: Any) -> Any:
            sock_type = (
                args[1] if len(args) > 1 else kwargs.get("type", socket.SOCK_STREAM)
            )
            if sock_type != socket.SOCK_DGRAM:
                return real_socket(*args, **kwargs)
            s = _FakeUdpSocket(bind_error=bind_error)
            sockets.append(s)
            return s

        async def fake_create_datagram_endpoint(
            protocol_factory: Any, sock: Any = None, **kwargs: Any
        ) -> tuple[_FakeUdpTransport, asyncio.DatagramProtocol]:
            proto = protocol_factory()
            tr = _FakeUdpTransport(proto, responder)
            transports.append(tr)
            return tr, proto

        return sockets, transports, socket_factory, fake_create_datagram_endpoint

    def test_tier1_multicast_sorts_by_ip_and_closes_socket(self) -> None:
        def responder(
            tr: _FakeUdpTransport, data: bytes, addr: tuple[str, int]
        ) -> None:
            self.assertEqual(addr, ("239.255.255.250", 3702))
            tr.protocol.datagram_received(
                _probe_matches_xml(
                    [
                        (
                            "http://192.168.1.50:8000/onvif/device_service",
                            ["onvif://www.onvif.org/name/BackYard"],
                        )
                    ]
                ),
                ("192.168.1.50", 3702),
            )
            tr.protocol.datagram_received(
                _probe_matches_xml(
                    [
                        (
                            "http://192.168.1.10/onvif/device_service",
                            [
                                "onvif://www.onvif.org/name/FrontDoor",
                                "onvif://www.onvif.org/hardware/IPC-T5442T",
                            ],
                        )
                    ]
                ),
                ("192.168.1.10", 3702),
            )

        sockets, transports, sock_factory, fake_ep = self._patch_udp(responder)

        async def run() -> dict[str, Any]:
            loop = asyncio.get_running_loop()
            with (
                patch(
                    "frigate.util.onvif_discovery.socket.socket",
                    side_effect=sock_factory,
                ),
                patch.object(loop, "create_datagram_endpoint", side_effect=fake_ep),
                patch(
                    "frigate.util.onvif_discovery._is_docker_bridge_suspected",
                    return_value=False,
                ),
            ):
                return await discover_cameras_on_lan(timeout_seconds=0.05)

        res = asyncio.run(run())
        self.assertEqual(res["methods_tried"], ["ws_discovery_multicast"])
        self.assertEqual(res["network_mode_hint"], "ok")
        self.assertEqual(res["warnings"], [])
        self.assertEqual(
            [d["ip"] for d in res["devices"]], ["192.168.1.10", "192.168.1.50"]
        )
        self.assertEqual(res["devices"][0]["onvif_port"], 80)
        self.assertEqual(res["devices"][0]["name"], "FrontDoor")
        self.assertEqual(res["devices"][0]["hardware"], "IPC-T5442T")
        self.assertEqual(res["devices"][1]["onvif_port"], 8000)
        self.assertTrue(all(tr.closed for tr in transports))
        self.assertEqual(len(sockets), 1)

    def test_multicast_unavailable_hint_on_oserror(self) -> None:
        sockets, _transports, sock_factory, fake_ep = self._patch_udp(
            lambda *args: None,
            bind_error=OSError("network unreachable"),
        )

        async def run() -> dict[str, Any]:
            loop = asyncio.get_running_loop()
            with (
                patch(
                    "frigate.util.onvif_discovery.socket.socket",
                    side_effect=sock_factory,
                ),
                patch.object(loop, "create_datagram_endpoint", side_effect=fake_ep),
            ):
                return await discover_cameras_on_lan(timeout_seconds=0.05)

        res = asyncio.run(run())
        self.assertEqual(res["network_mode_hint"], "multicast_unavailable")
        self.assertEqual(res["devices"], [])
        self.assertTrue(res["warnings"])
        self.assertTrue(sockets[0].closed)

    def test_multicast_unavailable_hint_on_protocol_send_error(self) -> None:
        def responder(
            tr: _FakeUdpTransport, data: bytes, addr: tuple[str, int]
        ) -> None:
            tr.protocol.error_received(OSError("ENETUNREACH"))

        _sockets, transports, sock_factory, fake_ep = self._patch_udp(responder)

        async def run() -> dict[str, Any]:
            loop = asyncio.get_running_loop()
            with (
                patch(
                    "frigate.util.onvif_discovery.socket.socket",
                    side_effect=sock_factory,
                ),
                patch.object(loop, "create_datagram_endpoint", side_effect=fake_ep),
            ):
                return await discover_cameras_on_lan(timeout_seconds=0.5)

        res = asyncio.run(run())
        self.assertEqual(res["network_mode_hint"], "multicast_unavailable")
        self.assertTrue(transports[0].closed)

    def test_bridge_suspected_hint_via_dockerenv_or_bridge_ip(self) -> None:
        _sockets, _transports, sock_factory, fake_ep = self._patch_udp(lambda *a: None)

        async def run_with_docker(
            dockerenv: bool, primary_ip: str | None
        ) -> dict[str, Any]:
            loop = asyncio.get_running_loop()
            parsed_ip = ipaddress.IPv4Address(primary_ip) if primary_ip else None
            with (
                patch(
                    "frigate.util.onvif_discovery.socket.socket",
                    side_effect=sock_factory,
                ),
                patch.object(loop, "create_datagram_endpoint", side_effect=fake_ep),
                patch(
                    "frigate.util.onvif_discovery.os.path.exists",
                    return_value=dockerenv,
                ),
                patch(
                    "frigate.util.onvif_discovery._get_primary_ipv4",
                    return_value=parsed_ip,
                ),
            ):
                return await discover_cameras_on_lan(timeout_seconds=0.02)

        res_env = asyncio.run(run_with_docker(True, "192.168.1.5"))
        self.assertEqual(res_env["network_mode_hint"], "bridge_suspected")
        self.assertTrue(res_env["warnings"])

        res_ip = asyncio.run(run_with_docker(False, "172.17.0.2"))
        self.assertEqual(res_ip["network_mode_hint"], "bridge_suspected")

        res_host = asyncio.run(run_with_docker(False, "192.168.1.10"))
        self.assertEqual(res_host["network_mode_hint"], "ok")
        self.assertEqual(res_host["warnings"], [])

    def test_tier2_unicast_skips_tier3_when_device_found_in_subnet(self) -> None:
        unicast_targets: list[str] = []

        def responder(
            tr: _FakeUdpTransport, data: bytes, addr: tuple[str, int]
        ) -> None:
            host, _port = addr
            if host == "239.255.255.250":
                return
            unicast_targets.append(host)
            if host == "192.168.10.2":
                tr.protocol.datagram_received(
                    _probe_matches_xml(
                        [
                            (
                                "http://192.168.10.2/onvif/device_service",
                                ["onvif://www.onvif.org/name/UnicastCam"],
                            )
                        ]
                    ),
                    ("192.168.10.2", 3702),
                )

        _sockets, _transports, sock_factory, fake_ep = self._patch_udp(responder)

        async def run() -> dict[str, Any]:
            loop = asyncio.get_running_loop()
            with (
                patch(
                    "frigate.util.onvif_discovery.socket.socket",
                    side_effect=sock_factory,
                ),
                patch.object(loop, "create_datagram_endpoint", side_effect=fake_ep),
                patch(
                    "frigate.util.onvif_discovery.asyncio.open_connection"
                ) as mock_tcp,
            ):
                res = await discover_cameras_on_lan(
                    subnet="192.168.10.0/29",
                    timeout_seconds=0.05,
                    include_port_scan=False,
                )
                mock_tcp.assert_not_called()
                return res

        res = asyncio.run(run())
        self.assertEqual(
            res["methods_tried"],
            ["ws_discovery_multicast", "ws_discovery_unicast"],
        )
        self.assertEqual(len(unicast_targets), 6)
        self.assertEqual(res["devices"][0]["ip"], "192.168.10.2")
        self.assertEqual(
            res["devices"][0]["discovery_methods"], ["ws_discovery_unicast"]
        )

    def test_tier3_port_scan_http_soap_and_cross_tier_merge(self) -> None:
        async def http_handler(request: web.Request) -> web.StreamResponse:
            body_text = await request.text()
            host_header = request.headers.get("X-Test-Target", "")
            if host_header == "router":
                return web.Response(status=404, text="<html>Not Found</html>")
            if host_header == "auth_401":
                return web.Response(status=401, text="Unauthorized")
            if host_header == "soap_fault":
                if "GetDeviceInformation" in body_text:
                    return web.Response(
                        status=500,
                        content_type="application/soap+xml",
                        text=_not_authorized_soap(),
                    )
            if host_header == "fallback_dt":
                if "GetDeviceInformation" in body_text:
                    return web.Response(status=500, text="SOAP error")
                return web.Response(
                    status=200,
                    content_type="application/soap+xml",
                    text=_date_time_soap(),
                )
            if host_header == "xxe_http":
                return web.Response(
                    status=200,
                    text="<!DOCTYPE foo><Envelope><Body/></Envelope>",
                )
            if host_header == "huge_http":
                return web.Response(
                    status=200,
                    text="A" * (MAX_HTTP_RESPONSE_BYTES + 200),
                )
            if host_header == "redirect_http":
                raise web.HTTPFound(location="http://127.0.0.1/secret")
            return web.Response(
                status=200,
                content_type="application/soap+xml",
                text=_device_info_soap("Dahua", "IPC-T5442T-ZE", "IPC-T5442T"),
            )

        with _LoopbackHttpServer(http_handler) as srv:
            # Map virtual LAN IPs to our local test HTTP server behaviors.
            host_roles = {
                "192.168.1.21": ("cam_unauth", {80, 554}),
                "192.168.1.22": ("auth_401", {8000}),
                "192.168.1.23": ("soap_fault", {8899}),
                "192.168.1.24": ("fallback_dt", {80}),
                "192.168.1.25": ("router", {554}),  # RTSP only, no HTTP
                "192.168.1.26": ("router", {80}),  # Router 404 on 80 -> filtered out
                "192.168.1.27": ("xxe_http", {80}),  # Unsafe XML -> filtered out
                "192.168.1.28": ("huge_http", {80}),  # Oversized -> filtered out
                "192.168.1.29": ("redirect_http", {80}),  # 302 -> not followed
            }

            def responder(
                tr: _FakeUdpTransport, data: bytes, addr: tuple[str, int]
            ) -> None:
                if addr[0] == "239.255.255.250":
                    tr.protocol.datagram_received(
                        _probe_matches_xml(
                            [
                                (
                                    "http://192.168.1.21/onvif/device_service",
                                    [
                                        "onvif://www.onvif.org/name/IPC-T5442T",
                                        "onvif://www.onvif.org/hardware/IPC-T5442T",
                                    ],
                                )
                            ]
                        ),
                        ("192.168.1.21", 3702),
                    )
                elif addr[0] == "192.168.1.21":
                    tr.protocol.datagram_received(
                        _probe_matches_xml(
                            [
                                (
                                    "http://192.168.1.21/onvif/device_service",
                                    [
                                        "onvif://www.onvif.org/type/Network_Video_Transmitter"
                                    ],
                                )
                            ]
                        ),
                        ("192.168.1.21", 3702),
                    )

            _sockets, _transports, sock_factory, fake_ep = self._patch_udp(responder)

            class FakeWriter:
                def close(self) -> None:
                    return None

                async def wait_closed(self) -> None:
                    return None

            async def fake_open_connection(
                host: str, port: int
            ) -> tuple[Any, FakeWriter]:
                role_entry = host_roles.get(host)
                if role_entry and port in role_entry[1]:
                    return MagicMock(), FakeWriter()
                raise OSError("connection refused")

            orig_post = onvif_discovery.aiohttp.ClientSession.post

            def redirected_post(self_sess: Any, url: str, **kwargs: Any) -> Any:
                # Extract fake LAN IP from URL and route to loopback test server.
                parsed_host = url.split("://", 1)[1].split("/", 1)[0].split(":", 1)[0]
                role = host_roles[parsed_host][0]
                headers = dict(kwargs.pop("headers", {}) or {})
                headers["X-Test-Target"] = role
                return orig_post(
                    self_sess,
                    f"http://127.0.0.1:{srv.port}/onvif/device_service",
                    headers=headers,
                    **kwargs,
                )

            async def run() -> dict[str, Any]:
                loop = asyncio.get_running_loop()
                with (
                    patch(
                        "frigate.util.onvif_discovery.socket.socket",
                        side_effect=sock_factory,
                    ),
                    patch.object(loop, "create_datagram_endpoint", side_effect=fake_ep),
                    patch(
                        "frigate.util.onvif_discovery.asyncio.open_connection",
                        side_effect=fake_open_connection,
                    ),
                    patch.object(
                        onvif_discovery.aiohttp.ClientSession,
                        "post",
                        redirected_post,
                    ),
                ):
                    return await discover_cameras_on_lan(
                        subnet="192.168.1.16/28",
                        timeout_seconds=0.5,
                        include_port_scan=True,
                    )

            res = asyncio.run(run())

        self.assertEqual(
            res["methods_tried"],
            ["ws_discovery_multicast", "ws_discovery_unicast", "port_scan"],
        )
        by_ip = {d["ip"]: d for d in res["devices"]}
        self.assertEqual(
            sorted(by_ip),
            [
                "192.168.1.21",
                "192.168.1.22",
                "192.168.1.23",
                "192.168.1.24",
                "192.168.1.25",
            ],
        )

        cam21 = by_ip["192.168.1.21"]
        self.assertEqual(cam21["onvif_port"], 80)
        self.assertEqual(cam21["rtsp_port"], 554)
        self.assertEqual(cam21["open_ports"], [80, 554])
        self.assertEqual(cam21["xaddrs"], ["http://192.168.1.21/onvif/device_service"])
        self.assertEqual(cam21["name"], "IPC-T5442T")
        self.assertEqual(cam21["manufacturer"], "Dahua")
        self.assertEqual(cam21["model"], "IPC-T5442T-ZE")
        self.assertEqual(cam21["hardware"], "IPC-T5442T")
        self.assertFalse(cam21["requires_auth"])
        self.assertEqual(
            cam21["discovery_methods"],
            ["ws_discovery_multicast", "ws_discovery_unicast", "port_scan"],
        )

        self.assertEqual(by_ip["192.168.1.22"]["onvif_port"], 8000)
        self.assertTrue(by_ip["192.168.1.22"]["requires_auth"])

        self.assertEqual(by_ip["192.168.1.23"]["onvif_port"], 8899)
        self.assertTrue(by_ip["192.168.1.23"]["requires_auth"])

        self.assertEqual(by_ip["192.168.1.24"]["onvif_port"], 80)
        self.assertFalse(by_ip["192.168.1.24"]["requires_auth"])

        self.assertIsNone(by_ip["192.168.1.25"]["onvif_port"])
        self.assertEqual(by_ip["192.168.1.25"]["rtsp_port"], 554)
        self.assertEqual(by_ip["192.168.1.25"]["open_ports"], [554])

    def test_tier3_respects_include_port_scan_when_tier1_finds_other_subnet(
        self,
    ) -> None:
        def responder(
            tr: _FakeUdpTransport, data: bytes, addr: tuple[str, int]
        ) -> None:
            if addr[0] == "239.255.255.250":
                tr.protocol.datagram_received(
                    _probe_matches_xml(
                        [
                            (
                                "http://10.0.0.50/onvif/device_service",
                                ["onvif://www.onvif.org/name/OtherSubnetCam"],
                            )
                        ]
                    ),
                    ("10.0.0.50", 3702),
                )

        _sockets, _transports, sock_factory, fake_ep = self._patch_udp(responder)

        class FakeWriter:
            def close(self) -> None:
                return None

            async def wait_closed(self) -> None:
                return None

        async def fake_open_connection(host: str, port: int) -> tuple[Any, FakeWriter]:
            if host == "192.168.1.18" and port == 554:
                return MagicMock(), FakeWriter()
            raise OSError("refused")

        async def run(*, include_port_scan: bool) -> dict[str, Any]:
            loop = asyncio.get_running_loop()
            with (
                patch(
                    "frigate.util.onvif_discovery.socket.socket",
                    side_effect=sock_factory,
                ),
                patch.object(loop, "create_datagram_endpoint", side_effect=fake_ep),
                patch(
                    "frigate.util.onvif_discovery.asyncio.open_connection",
                    side_effect=fake_open_connection,
                ),
            ):
                return await discover_cameras_on_lan(
                    subnet="192.168.1.16/29",
                    timeout_seconds=0.05,
                    include_port_scan=include_port_scan,
                )

        res_disabled = asyncio.run(run(include_port_scan=False))
        self.assertEqual(
            res_disabled["methods_tried"],
            ["ws_discovery_multicast", "ws_discovery_unicast"],
        )
        self.assertEqual([d["ip"] for d in res_disabled["devices"]], ["10.0.0.50"])

        res_enabled = asyncio.run(run(include_port_scan=True))
        self.assertEqual(
            res_enabled["methods_tried"],
            ["ws_discovery_multicast", "ws_discovery_unicast", "port_scan"],
        )
        self.assertEqual(
            [d["ip"] for d in res_enabled["devices"]], ["10.0.0.50", "192.168.1.18"]
        )

    def test_total_timeout_cancels_slow_probes_and_keeps_partial_results(self) -> None:
        class FakeWriter:
            def close(self) -> None:
                return None

            async def wait_closed(self) -> None:
                return None

        async def fake_open_connection(host: str, port: int) -> tuple[Any, FakeWriter]:
            if host == "192.168.1.17" and port == 554:
                return MagicMock(), FakeWriter()
            await asyncio.sleep(5.0)
            raise OSError("unreachable")

        async def noop_multicast(*args: Any, **kwargs: Any) -> bool:
            return True

        async def noop_unicast(*args: Any, **kwargs: Any) -> None:
            return None

        async def run() -> dict[str, Any]:
            with (
                patch(
                    "frigate.util.onvif_discovery._run_ws_discovery_multicast",
                    side_effect=noop_multicast,
                ),
                patch(
                    "frigate.util.onvif_discovery._run_ws_discovery_unicast",
                    side_effect=noop_unicast,
                ),
                patch(
                    "frigate.util.onvif_discovery.asyncio.open_connection",
                    side_effect=fake_open_connection,
                ),
            ):
                return await discover_cameras_on_lan(
                    subnet="192.168.1.16/29",
                    timeout_seconds=0.5,
                    include_port_scan=True,
                    total_timeout_seconds=0.15,
                )

        t0 = time.monotonic()
        res = asyncio.run(run())
        dt = time.monotonic() - t0
        self.assertLess(dt, 1.0)
        self.assertTrue(
            any("timeout" in w.lower() for w in res["warnings"]), res["warnings"]
        )
        self.assertEqual([d["ip"] for d in res["devices"]], ["192.168.1.17"])

    def test_total_timeout_reports_truncation_across_all_three_tiers(self) -> None:
        _sockets, _transports, sock_factory, fake_ep = self._patch_udp(lambda *a: None)

        async def slow_open_connection(host: str, port: int) -> tuple[Any, Any]:
            await asyncio.sleep(5.0)
            raise OSError("unreachable")

        async def run() -> dict[str, Any]:
            loop = asyncio.get_running_loop()
            with (
                patch(
                    "frigate.util.onvif_discovery.socket.socket",
                    side_effect=sock_factory,
                ),
                patch.object(loop, "create_datagram_endpoint", side_effect=fake_ep),
                patch(
                    "frigate.util.onvif_discovery.asyncio.open_connection",
                    side_effect=slow_open_connection,
                ),
            ):
                return await discover_cameras_on_lan(
                    subnet="192.168.1.16/29",
                    timeout_seconds=0.05,
                    include_port_scan=True,
                    total_timeout_seconds=0.13,
                )

        t0 = time.monotonic()
        res = asyncio.run(run())
        dt = time.monotonic() - t0
        self.assertLess(dt, 1.0)
        self.assertTrue(
            any("timeout" in w.lower() for w in res["warnings"]), res["warnings"]
        )


class TestConfiguredCameraCrossRef(unittest.TestCase):
    def test_matches_onvif_and_ffmpeg_ips_without_credential_leak(self) -> None:
        from frigate.config import FrigateConfig

        cfg = FrigateConfig(
            mqtt={"host": "mqtt"},
            cameras={
                "front_door": {
                    "onvif": {"host": "http://192.168.1.21:8000/onvif/device_service"},
                    "ffmpeg": {
                        "inputs": [
                            {
                                "path": "rtsp://admin:TopSecretPass1!@192.168.1.21:554/main",
                                "roles": ["detect"],
                            },
                            {
                                "path": "http://camuser:TopSecretPass2!@192.168.1.22:80/sub",
                                "roles": ["record"],
                            },
                        ]
                    },
                    "detect": {"height": 1080, "width": 1920, "fps": 5},
                },
                "driveway": {
                    "onvif": {"host": "192.168.1.21"},
                    "ffmpeg": {
                        "inputs": [
                            {
                                "path": "rtsp://user3:Pass3@192.168.1.23:554/stream",
                                "roles": ["detect"],
                            }
                        ]
                    },
                    "detect": {"height": 1080, "width": 1920, "fps": 5},
                },
            },
        )
        by_ip = find_configured_cameras_by_ip(cfg)
        self.assertEqual(by_ip["192.168.1.21"], ["driveway", "front_door"])
        self.assertEqual(by_ip["192.168.1.22"], ["front_door"])
        self.assertEqual(by_ip["192.168.1.23"], ["driveway"])
        serialized = json.dumps(by_ip)
        for secret in (
            "TopSecretPass1!",
            "TopSecretPass2!",
            "Pass3",
            "rtsp://",
            "admin",
        ):
            self.assertNotIn(secret, serialized)


class DiscoverHttpTestCase(BaseTestHttp):
    def setUp(self) -> None:
        super().setUp([])
        reset_discovery_state()
        self.addCleanup(reset_discovery_state)
        self.minimal_config = {
            "mqtt": {"host": "mqtt"},
            "cameras": {
                "front_door": {
                    "onvif": {"host": "192.168.1.21"},
                    "ffmpeg": {
                        "inputs": [
                            {
                                "path": "rtsp://admin:SecretRTSP!@192.168.1.21:554/live",
                                "roles": ["detect"],
                            }
                        ]
                    },
                    "detect": {"height": 1080, "width": 1920, "fps": 5},
                }
            },
        }


class TestDiscoverEndpoint(DiscoverHttpTestCase):
    def test_empty_body_and_response_shape_and_config_crossref(self) -> None:
        async def fake_discover(config: Any, **kwargs: Any) -> dict[str, Any]:
            by_ip = find_configured_cameras_by_ip(config)
            return {
                "devices": [
                    {
                        "ip": "192.168.1.21",
                        "onvif_port": 80,
                        "rtsp_port": 554,
                        "open_ports": [80, 554],
                        "xaddrs": ["http://192.168.1.21/onvif/device_service"],
                        "name": "IPC-T5442T",
                        "manufacturer": "Dahua",
                        "model": "IPC-T5442T-ZE",
                        "hardware": "IPC-T5442T",
                        "scopes": ["onvif://www.onvif.org/hardware/IPC-T5442T"],
                        "discovery_methods": ["ws_discovery_multicast"],
                        "requires_auth": False,
                        "already_configured": bool(by_ip.get("192.168.1.21")),
                        "configured_cameras": by_ip.get("192.168.1.21", []),
                    }
                ],
                "methods_tried": ["ws_discovery_multicast"],
                "elapsed_ms": 12.4,
                "network_mode_hint": "ok",
                "warnings": [],
            }

        app = self.create_app()
        with (
            patch(
                "frigate.api.falconview_discover.onvif_discovery.discover_cameras_on_lan",
                side_effect=fake_discover,
            ),
            AuthTestClient(app) as client,
        ):
            resp = client.post(DISCOVER_URL)

        self.assertEqual(resp.status_code, 200, resp.text)
        body = resp.json()
        self.assertEqual(set(body), RESPONSE_KEYS)
        self.assertEqual(len(body["devices"]), 1)
        self.assertEqual(set(body["devices"][0]), DEVICE_KEYS)
        self.assertTrue(body["devices"][0]["already_configured"])
        self.assertEqual(body["devices"][0]["configured_cameras"], ["front_door"])
        self.assertNotIn("SecretRTSP!", resp.text)
        self.assertNotIn("rtsp://", resp.text)

    def test_body_validation_rejects_bad_inputs(self) -> None:
        app = self.create_app()
        bad_bodies: list[dict[str, Any]] = [
            {"unknown": 1},
            {"subnet": ""},
            {"subnet": "   "},
            {"subnet": "192.168.0.0/23"},
            {"subnet": "127.0.0.0/24"},
            {"subnet": "169.254.0.0/24"},
            {"subnet": "100.64.0.0/24"},
            {"subnet": "8.8.8.0/24"},
            {"subnet": "fd00::/64"},
            {"timeout_seconds": 0.4},
            {"timeout_seconds": 5.1},
            {"timeout_seconds": True},
            {"include_port_scan": "yes"},
        ]
        with AuthTestClient(app) as client:
            for payload in bad_bodies:
                with self.subTest(payload=payload):
                    resp = client.post(DISCOVER_URL, json=payload)
                    self.assertEqual(resp.status_code, 422, (payload, resp.text))

    def test_concurrency_lock_returns_429(self) -> None:
        app = self.create_app()
        started = threading.Event()
        release = threading.Event()

        async def slow_discover(config: Any, **kwargs: Any) -> dict[str, Any]:
            started.set()
            while not release.is_set():
                await asyncio.sleep(0.01)
            return {
                "devices": [],
                "methods_tried": ["ws_discovery_multicast"],
                "elapsed_ms": 50.0,
                "network_mode_hint": "ok",
                "warnings": [],
            }

        results: list[tuple[int, str | None]] = []

        with (
            patch(
                "frigate.api.falconview_discover.onvif_discovery.discover_cameras_on_lan",
                side_effect=slow_discover,
            ),
            AuthTestClient(app) as client,
        ):

            def run_first() -> None:
                r = client.post(DISCOVER_URL, json={})
                results.append((r.status_code, r.headers.get("Retry-After")))

            worker = threading.Thread(target=run_first)
            worker.start()
            self.assertTrue(started.wait(timeout=2.0))

            second = client.post(DISCOVER_URL, json={})
            self.assertEqual(second.status_code, 429)
            self.assertIn("Retry-After", second.headers)
            self.assertFalse(second.json()["success"])

            release.set()
            worker.join(timeout=2.0)

        self.assertEqual(results, [(200, None)])

    def test_cooldown_returns_429_with_retry_after_and_resets(self) -> None:
        app = self.create_app()
        clock = [100.0]

        async def fast_discover(config: Any, **kwargs: Any) -> dict[str, Any]:
            return {
                "devices": [],
                "methods_tried": ["ws_discovery_multicast"],
                "elapsed_ms": 1.0,
                "network_mode_hint": "ok",
                "warnings": [],
            }

        with (
            patch(
                "frigate.api.falconview_discover.onvif_discovery.discover_cameras_on_lan",
                side_effect=fast_discover,
            ),
            patch(
                "frigate.api.falconview_discover.time.monotonic",
                side_effect=lambda: clock[0],
            ),
            AuthTestClient(app) as client,
        ):
            first = client.post(DISCOVER_URL, json={})
            self.assertEqual(first.status_code, 200)

            clock[0] = 101.2
            second = client.post(DISCOVER_URL, json={})
            self.assertEqual(second.status_code, 429)
            self.assertEqual(second.headers.get("Retry-After"), "4")
            self.assertFalse(second.json()["success"])

            clock[0] = 105.0
            third = client.post(DISCOVER_URL, json={})
            self.assertEqual(third.status_code, 200)

            clock[0] = 105.5
            reset_discovery_state(app)
            fourth = client.post(DISCOVER_URL, json={})
            self.assertEqual(fourth.status_code, 200)

    def test_total_timeout_bound_is_enforced(self) -> None:
        app = self.create_app()

        async def hanging_discover(config: Any, **kwargs: Any) -> dict[str, Any]:
            await asyncio.sleep(5.0)
            return {}

        with (
            patch("frigate.api.falconview_discover.MAX_TOTAL_TIMEOUT_SECONDS", 0.05),
            patch(
                "frigate.api.falconview_discover.onvif_discovery.MAX_TOTAL_TIMEOUT_SECONDS",
                0.05,
            ),
            patch(
                "frigate.api.falconview_discover.onvif_discovery.discover_cameras_on_lan",
                side_effect=hanging_discover,
            ),
            AuthTestClient(app) as client,
        ):
            t0 = time.monotonic()
            resp = client.post(DISCOVER_URL, json={"subnet": "192.168.1.0/24"})
            dt = time.monotonic() - t0

        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertLess(dt, 1.0)
        body = resp.json()
        self.assertEqual(body["devices"], [])
        self.assertTrue(body["warnings"])


class TestDiscoverRbac(DiscoverHttpTestCase):
    def test_admin_allowed(self) -> None:
        app = self.create_app()
        with (
            patch(
                "frigate.api.falconview_discover.onvif_discovery.discover_cameras_on_lan",
                return_value={
                    "devices": [],
                    "methods_tried": ["ws_discovery_multicast"],
                    "elapsed_ms": 1.0,
                    "network_mode_hint": "ok",
                    "warnings": [],
                },
            ),
            AuthTestClient(app) as client,
        ):
            resp = client.post(DISCOVER_URL, json={})
        self.assertEqual(resp.status_code, 200)

    def test_viewer_and_custom_roles_forbidden(self) -> None:
        app = self.create_app()
        with AuthTestClient(app) as client:
            for role in ("viewer", "limited", "viewer,limited"):
                resp = client.post(
                    DISCOVER_URL,
                    json={},
                    headers={"remote-user": "u", "remote-role": role},
                )
                self.assertEqual(resp.status_code, 403, role)

    def test_unauthenticated_rejected(self) -> None:
        for enforce in (False, True):
            app = self.create_app(enforce_default_admin=enforce)
            with TestClient(app) as client:
                resp = client.post(DISCOVER_URL, json={})
                self.assertIn(resp.status_code, (401, 403), enforce)

    def test_route_declares_admin_dependency(self) -> None:
        routes = [
            r
            for r in falconview_discover.router.routes
            if getattr(r, "path", None) == DISCOVER_URL
        ]
        self.assertEqual(len(routes), 1)
        calls = [dep.call for dep in routes[0].dependant.dependencies]
        self.assertTrue(
            any(
                getattr(c, "__qualname__", "").startswith("require_role") for c in calls
            )
        )


if __name__ == "__main__":
    unittest.main()
