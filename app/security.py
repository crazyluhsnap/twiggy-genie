"""Password hashing (scrypt), opaque bearer tokens, and a tiny login throttle."""
import hashlib
import hmac
import secrets
import time

from . import config


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, salt_hex, dk_hex = stored.split("$")
        dk = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt_hex), n=2 ** 14, r=8, p=1, dklen=32)
        return hmac.compare_digest(dk.hex(), dk_hex)
    except Exception:
        return False


def new_token() -> str:
    return "tw_" + secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    # tokens are 256-bit random, so an unsalted SHA-256 is sufficient; DB leaks don't reveal usable tokens
    return hashlib.sha256(token.encode()).hexdigest()


_fails: dict[str, list[float]] = {}


def login_locked(key: str) -> bool:
    now = time.time()
    recent = [t for t in _fails.get(key, []) if now - t < config.LOGIN_LOCK_SECONDS]
    _fails[key] = recent
    return len(recent) >= config.LOGIN_MAX_FAILS


def login_failed(key: str) -> None:
    _fails.setdefault(key, []).append(time.time())


def login_ok(key: str) -> None:
    _fails.pop(key, None)
