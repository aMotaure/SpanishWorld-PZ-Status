from __future__ import annotations

import base64
import hashlib
import hmac
import os
from pathlib import Path


STATUS_DOMAIN = b"SpanishWorld/status/v1\n"
P = 2**255 - 19
L = 2**252 + 27742317777372353535851937790883648493
D = (-121665 * pow(121666, P - 2, P)) % P
I = pow(2, (P - 1) // 4, P)


def _xrecover(y: int) -> int:
    xx = (y * y - 1) * pow(D * y * y + 1, P - 2, P)
    x = pow(xx, (P + 3) // 8, P)
    if (x * x - xx) % P:
        x = x * I % P
    return P - x if x & 1 else x


BY = 4 * pow(5, P - 2, P) % P
BX = _xrecover(BY)
B = (BX, BY, 1, BX * BY % P)


def _add(p: tuple[int, int, int, int], q: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    a = (p[1] - p[0]) * (q[1] - q[0]) % P
    b = (p[1] + p[0]) * (q[1] + q[0]) % P
    c = 2 * p[3] * q[3] * D % P
    d = 2 * p[2] * q[2] % P
    e, f, g, h = b - a, d - c, d + c, b + a
    return e * f % P, g * h % P, f * g % P, e * h % P


def _scalar(point: tuple[int, int, int, int], scalar: int) -> tuple[int, int, int, int]:
    result = (0, 1, 1, 0)
    current = point
    while scalar:
        if scalar & 1:
            result = _add(result, current)
        current = _add(current, current)
        scalar >>= 1
    return result


def _encode(point: tuple[int, int, int, int]) -> bytes:
    zi = pow(point[2], P - 2, P)
    x, y = point[0] * zi % P, point[1] * zi % P
    return int.to_bytes(y | ((x & 1) << 255), 32, "little")


def _decode(value: bytes) -> tuple[int, int, int, int]:
    if len(value) != 32:
        raise ValueError("punto Ed25519 invalido")
    y = int.from_bytes(value, "little") & ((1 << 255) - 1)
    if y >= P:
        raise ValueError("punto Ed25519 invalido")
    x = _xrecover(y)
    if (x & 1) != (value[31] >> 7):
        x = P - x
    point = (x, y, 1, x * y % P)
    if _encode(point) != value:
        raise ValueError("punto Ed25519 invalido")
    return point


def _secret(seed: bytes) -> tuple[int, bytes]:
    if len(seed) != 32:
        raise ValueError("la clave Ed25519 debe tener 32 bytes")
    digest = hashlib.sha512(seed).digest()
    scalar = 2**254 + sum(2**i * ((digest[i // 8] >> (i % 8)) & 1) for i in range(3, 254))
    return scalar, digest[32:]


def public_from_seed_pure(seed: bytes) -> bytes:
    scalar, _ = _secret(seed)
    return _encode(_scalar(B, scalar))


def sign_pure(seed: bytes, message: bytes) -> bytes:
    scalar, prefix = _secret(seed)
    public = _encode(_scalar(B, scalar))
    nonce = int.from_bytes(hashlib.sha512(prefix + message).digest(), "little") % L
    encoded_r = _encode(_scalar(B, nonce))
    challenge = int.from_bytes(hashlib.sha512(encoded_r + public + message).digest(), "little") % L
    return encoded_r + int.to_bytes((nonce + challenge * scalar) % L, 32, "little")


def verify_pure(public: bytes, message: bytes, signature: bytes) -> bool:
    try:
        if len(signature) != 64:
            return False
        r = _decode(signature[:32])
        a = _decode(public)
        s = int.from_bytes(signature[32:], "little")
        if s >= L:
            return False
        challenge = int.from_bytes(hashlib.sha512(signature[:32] + public + message).digest(), "little") % L
        return hmac.compare_digest(_encode(_scalar(B, s)), _encode(_add(r, _scalar(a, challenge))))
    except ValueError:
        return False


def public_from_seed(seed: bytes) -> bytes:
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        return Ed25519PrivateKey.from_private_bytes(seed).public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    except ImportError:
        return public_from_seed_pure(seed)


def sign(seed: bytes, message: bytes) -> bytes:
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        return Ed25519PrivateKey.from_private_bytes(seed).sign(message)
    except ImportError:
        return sign_pure(seed, message)


def verify(public: bytes, message: bytes, signature: bytes) -> bool:
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        try:
            Ed25519PublicKey.from_public_bytes(public).verify(signature, message)
            return True
        except (InvalidSignature, ValueError):
            return False
    except ImportError:
        return verify_pure(public, message, signature)


def sign_status(seed: bytes, payload: bytes) -> bytes:
    return sign(seed, STATUS_DOMAIN + payload)


def signature_b64(signature: bytes) -> str:
    return base64.b64encode(signature).decode("ascii")


def ensure_key(path: str | os.PathLike[str]) -> str:
    target = Path(path).expanduser()
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(os.urandom(32))
    seed = target.read_bytes()
    if len(seed) != 32:
        raise ValueError("clave Ed25519 invalida")
    try:
        os.chmod(target, 0o600)
    except OSError:
        pass
    return base64.b64encode(public_from_seed(seed)).decode("ascii")
