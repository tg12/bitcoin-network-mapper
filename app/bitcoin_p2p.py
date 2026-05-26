"""Bitcoin P2P probing helpers."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
import hashlib
from ipaddress import IPv6Address, ip_address
import random
import socket
import struct
import time


MAINNET_MAGIC = bytes.fromhex("f9beb4d9")
PROTOCOL_VERSION = 70016
NODE_NETWORK = 1
USER_AGENT = b"/bitcoin-network-mapper:0.1.0/"


@dataclass(frozen=True)
class NodeTarget:
    """Probe target for a Bitcoin peer."""

    host: str
    port: int = 8333
    source: str = "seed"
    depth: int = 0


@dataclass
class ProbeResult:
    """Observed probe result for a target peer."""

    host: str
    port: int
    source: str
    depth: int
    reachable: bool
    latency_ms: float | None = None
    protocol_version: int | None = None
    user_agent: str | None = None
    services: int | None = None
    block_height: int | None = None
    bytes_sent: float | None = None
    bytes_recv: float | None = None
    error: str | None = None
    discovered: list[NodeTarget] = field(default_factory=list)


def _sha256d(payload: bytes) -> bytes:
    return hashlib.sha256(hashlib.sha256(payload).digest()).digest()


def _varint(value: int) -> bytes:
    if value < 0xFD:
        return struct.pack("<B", value)
    if value <= 0xFFFF:
        return b"\xfd" + struct.pack("<H", value)
    if value <= 0xFFFFFFFF:
        return b"\xfe" + struct.pack("<I", value)
    return b"\xff" + struct.pack("<Q", value)


def _read_varint(payload: bytes, offset: int) -> tuple[int, int]:
    prefix = payload[offset]
    offset += 1
    if prefix < 0xFD:
        return prefix, offset
    if prefix == 0xFD:
        return struct.unpack_from("<H", payload, offset)[0], offset + 2
    if prefix == 0xFE:
        return struct.unpack_from("<I", payload, offset)[0], offset + 4
    return struct.unpack_from("<Q", payload, offset)[0], offset + 8


def _message(command: str, payload: bytes = b"") -> bytes:
    command_bytes = command.encode("ascii").ljust(12, b"\x00")
    checksum = _sha256d(payload)[:4]
    return MAINNET_MAGIC + command_bytes + struct.pack("<I", len(payload)) + checksum + payload


def _net_addr(host: str, port: int, services: int = NODE_NETWORK) -> bytes:
    host_ip = socket.gethostbyname(host)
    return (
        struct.pack("<Q", services)
        + IPv6Address(f"::ffff:{host_ip}").packed
        + struct.pack(">H", port)
    )


def _version_payload(host: str, port: int) -> bytes:
    timestamp = int(time.time())
    nonce = random.getrandbits(64)
    return (
        struct.pack("<iQQ", PROTOCOL_VERSION, NODE_NETWORK, timestamp)
        + _net_addr(host, port)
        + _net_addr("0.0.0.0", 0)
        + struct.pack("<Q", nonce)
        + _varint(len(USER_AGENT))
        + USER_AGENT
        + struct.pack("<i?", 0, False)
    )


def _read_exact(sock: socket.socket, length: int) -> bytes:
    chunks: list[bytes] = []
    remaining = length
    while remaining:
        chunk = sock.recv(remaining)
        if not chunk:
            raise EOFError("peer closed the socket")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _read_message(sock: socket.socket) -> tuple[str, bytes]:
    header = _read_exact(sock, 24)
    if header[:4] != MAINNET_MAGIC:
        raise ValueError(f"Unexpected network magic: {header[:4].hex()}")
    command = header[4:16].rstrip(b"\x00").decode("ascii")
    payload_len = struct.unpack("<I", header[16:20])[0]
    checksum = header[20:24]
    payload = _read_exact(sock, payload_len)
    if _sha256d(payload)[:4] != checksum:
        raise ValueError(f"Invalid checksum for {command}")
    return command, payload


def _parse_version_payload(payload: bytes) -> tuple[int | None, int | None, str | None, int | None]:
    if len(payload) < 80:
        return None, None, None, None
    protocol_version = struct.unpack_from("<i", payload, 0)[0]
    services = struct.unpack_from("<Q", payload, 4)[0]
    offset = 80
    try:
        user_agent_len, offset = _read_varint(payload, offset)
        user_agent = payload[offset : offset + user_agent_len].decode("utf-8", errors="replace")
        offset += user_agent_len
        block_height = struct.unpack_from("<i", payload, offset)[0]
    except (IndexError, struct.error):
        return protocol_version, services, None, None
    return protocol_version, services, user_agent, block_height


def parse_addr_payload(payload: bytes, source: str, depth: int) -> list[NodeTarget]:
    """Decode an `addr` payload into probe targets."""
    count, offset = _read_varint(payload, 0)
    nodes: list[NodeTarget] = []
    for _ in range(count):
        if offset + 30 > len(payload):
            break
        offset += 4
        offset += 8
        raw_ip = payload[offset : offset + 16]
        offset += 16
        port = struct.unpack_from(">H", payload, offset)[0]
        offset += 2
        address = ip_address(raw_ip)
        if address.ipv4_mapped is not None:
            address = address.ipv4_mapped
        if address.is_private or address.is_multicast or address.is_unspecified:
            continue
        nodes.append(NodeTarget(host=str(address), port=port, source=source, depth=depth))
    return nodes


def resolve_dns_seed(seed: str, port: int) -> list[NodeTarget]:
    """Resolve a DNS seed hostname into unique target addresses."""
    targets: dict[tuple[str, int], NodeTarget] = {}
    try:
        info = socket.getaddrinfo(seed, port, type=socket.SOCK_STREAM)
    except socket.gaierror:
        return []
    for family, _, _, _, sockaddr in info:
        if family not in {socket.AF_INET, socket.AF_INET6}:
            continue
        host = sockaddr[0]
        targets[(host, port)] = NodeTarget(host=host, port=port, source=f"dns:{seed}", depth=0)
    return sorted(targets.values(), key=lambda item: item.host)


def probe_node(
    target: NodeTarget,
    timeout_seconds: int,
    request_addr: bool = True,
    max_discovered: int = 256,
) -> ProbeResult:
    """Connect to a peer, exchange a lightweight handshake, and request peers."""
    result = ProbeResult(
        host=target.host,
        port=target.port,
        source=target.source,
        depth=target.depth,
        reachable=False,
    )
    sock: socket.socket | None = None
    start = time.perf_counter()
    try:
        sock = socket.create_connection((target.host, target.port), timeout=timeout_seconds)
        sock.settimeout(timeout_seconds)
        result.latency_ms = (time.perf_counter() - start) * 1000.0
        result.reachable = True
        sock.sendall(_message("version", _version_payload(target.host, target.port)))
        saw_version = False
        saw_verack = False
        deadline = time.monotonic() + timeout_seconds
        while time.monotonic() < deadline:
            command, payload = _read_message(sock)
            if command == "version":
                (
                    result.protocol_version,
                    result.services,
                    result.user_agent,
                    result.block_height,
                ) = _parse_version_payload(payload)
                saw_version = True
                sock.sendall(_message("verack"))
            elif command == "verack":
                saw_verack = True
                if request_addr:
                    sock.sendall(_message("getaddr"))
            elif command == "ping":
                sock.sendall(_message("pong", payload))
            elif command == "addr":
                discovered = parse_addr_payload(
                    payload, source=f"crawl:{target.host}", depth=target.depth + 1
                )
                result.discovered = discovered[:max_discovered]
                break
            elif command == "sendaddrv2":
                continue
            if saw_version and saw_verack and not request_addr:
                break
    except (EOFError, OSError, ValueError, struct.error) as exc:
        if result.reachable:
            result.error = str(exc)
        else:
            result.error = f"{exc.__class__.__name__}: {exc}"
    finally:
        if sock is not None:
            sock.close()
    return result


def dedupe_targets(targets: Iterable[NodeTarget]) -> list[NodeTarget]:
    """Return stable unique targets by host and port."""
    unique: dict[tuple[str, int], NodeTarget] = {}
    for target in targets:
        unique[(target.host, target.port)] = target
    return list(unique.values())
