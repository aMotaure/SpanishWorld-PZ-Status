from __future__ import annotations

import socket
import struct
from dataclasses import dataclass


INFO_REQUEST = b"\xff\xff\xff\xffTSource Engine Query\x00"
RULES_REQUEST = b"\xff\xff\xff\xffV"


@dataclass(frozen=True)
class Info:
    name: str
    players: int
    max_players: int


def _cstr(data: bytes, position: int) -> tuple[str, int]:
    end = data.index(b"\0", position)
    return data[position:end].decode("utf-8", "replace"), end + 1


def parse_info(data: bytes) -> Info:
    if data[:5] != b"\xff\xff\xff\xffI":
        raise ValueError("respuesta A2S_INFO invalida")
    position = 6
    name, position = _cstr(data, position)
    for _ in range(3):
        _, position = _cstr(data, position)
    position += 2
    return Info(name[:80], data[position], data[position + 1])


def info(host: str, port: int, timeout: float = 2.5) -> Info | None:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(timeout)
            sock.sendto(INFO_REQUEST, (host, port))
            data, _ = sock.recvfrom(65535)
            if data[4:5] == b"A" and len(data) >= 9:
                sock.sendto(INFO_REQUEST + data[5:9], (host, port))
                data, _ = sock.recvfrom(65535)
        return parse_info(data)
    except (OSError, ValueError, IndexError):
        return None


def parse_rules(data: bytes) -> dict[str, str]:
    if data[:5] != b"\xff\xff\xff\xffE" or len(data) < 7:
        raise ValueError("respuesta A2S_RULES invalida")
    count = struct.unpack_from("<H", data, 5)[0]
    position = 7
    result: dict[str, str] = {}
    for _ in range(count):
        key, position = _cstr(data, position)
        value, position = _cstr(data, position)
        result[key] = value
    return result


def _receive(sock: socket.socket) -> bytes:
    first, _ = sock.recvfrom(65535)
    if first[:4] != b"\xfe\xff\xff\xff":
        return first
    packet_id = first[4:8]
    packets: dict[int, bytes] = {}
    current = first
    total = 0
    while True:
        if current[:8] != b"\xfe\xff\xff\xff" + packet_id or len(current) < 12:
            raise ValueError("paquete A2S dividido invalido")
        total, number = current[8], current[9]
        packets[number] = current[12:]
        if len(packets) == total:
            return b"".join(packets[index] for index in range(total))
        current, _ = sock.recvfrom(65535)


def rules(host: str, port: int, timeout: float = 2.5) -> dict[str, str] | None:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(timeout)
            sock.sendto(RULES_REQUEST + b"\xff\xff\xff\xff", (host, port))
            challenge, _ = sock.recvfrom(4096)
            if challenge[:5] != b"\xff\xff\xff\xffA" or len(challenge) < 9:
                return None
            sock.sendto(RULES_REQUEST + challenge[5:9], (host, port))
            return parse_rules(_receive(sock))
    except (OSError, ValueError, IndexError, struct.error):
        return None
