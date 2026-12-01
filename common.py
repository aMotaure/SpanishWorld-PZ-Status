from __future__ import annotations

import contextlib
import json
import logging
import logging.handlers
import os
from pathlib import Path
from typing import Iterator


DEFAULT_CONFIG = Path.home() / "swapi" / "swapi.conf"


def load_config(path: str | os.PathLike[str] = DEFAULT_CONFIG) -> dict:
    with open(path, encoding="utf-8") as handle:
        value = json.load(handle)
    if not isinstance(value, dict):
        raise ValueError("swapi.conf debe contener un objeto JSON")
    return value


def logger(path: str | os.PathLike[str]) -> logging.Logger:
    log = logging.getLogger("swapi")
    if not log.handlers:
        handler = logging.handlers.RotatingFileHandler(path, maxBytes=1024 * 1024, backupCount=1, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        log.addHandler(handler)
        log.setLevel(logging.INFO)
    return log


def atomic_write(path: str | os.PathLike[str], data: bytes, mode: int = 0o600) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + f".tmp.{os.getpid()}")
    try:
        with open(temporary, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, mode)
        os.replace(temporary, target)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def atomic_json(path: str | os.PathLike[str], value: object, mode: int = 0o600) -> None:
    atomic_write(path, json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n", mode)


@contextlib.contextmanager
def flock(path: str | os.PathLike[str]) -> Iterator[bool]:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with open(target, "a+b") as handle:
        try:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (ImportError, BlockingIOError):
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
