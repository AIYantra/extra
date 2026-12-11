"""
Opt-In Zero-Knowledge Client-Side E2EE for Extra Vault & Cloud Brain Sync.
Uses AES-256-GCM + PBKDF2-HMAC-SHA256 (480,000 iterations) with strict AAD path binding.
"""

from __future__ import annotations

import base64
import binascii
import hmac
import json
import os
import threading
from typing import Optional

E2EE_FORMAT = "aes-256-gcm-v1"
PLAINTEXT_FORMAT = "none"
PBKDF2_ITERATIONS = 480_000
MAX_PBKDF2_ITERATIONS = 2_000_000
MAX_PASSPHRASE_LENGTH = 1024
SALT_BYTES = 16
NONCE_BYTES = 12
KEY_BYTES = 32

_E2EE_LOCK = threading.Lock()
_SESSION_PASSPHRASE: Optional[str] = None


def has_cryptography() -> bool:
    """Returns True if the 'cryptography' package is available."""
    try:
        import cryptography.hazmat.primitives.ciphers.aead  # noqa: F401

        return True
    except ImportError:
        return False


def unlock_e2ee_passphrase(passphrase: str) -> None:
    """Holds the E2EE passphrase strictly in process memory (never written to disk)."""
    if not passphrase or len(passphrase) < 8:
        raise ValueError("E2EE passphrase must be at least 8 characters.")
    if len(passphrase) > MAX_PASSPHRASE_LENGTH:
        raise ValueError(f"E2EE passphrase exceeds maximum length ({MAX_PASSPHRASE_LENGTH}).")
    global _SESSION_PASSPHRASE
    with _E2EE_LOCK:
        _SESSION_PASSPHRASE = passphrase


def lock_e2ee_passphrase() -> None:
    """Clears the in-memory E2EE passphrase immediately."""
    global _SESSION_PASSPHRASE
    with _E2EE_LOCK:
        _SESSION_PASSPHRASE = None


def is_e2ee_unlocked() -> bool:
    with _E2EE_LOCK:
        return bool(_SESSION_PASSPHRASE)


def get_unlocked_e2ee_passphrase() -> Optional[str]:
    with _E2EE_LOCK:
        return _SESSION_PASSPHRASE


def _build_aad(object_key: str, user_id: str = "") -> bytes:
    clean_key = str(object_key or "").strip().lstrip("/")
    clean_uid = str(user_id or "").strip()
    if not clean_key:
        raise ValueError("object_key is required for E2EE AAD binding.")
    return f"{clean_uid}:{clean_key}".encode("utf-8")


def derive_key(passphrase: str, salt: bytes, iterations: int = PBKDF2_ITERATIONS) -> bytes:
    """Derives a 256-bit AES key from passphrase and salt via PBKDF2-HMAC-SHA256."""
    if not passphrase:
        raise ValueError("Passphrase cannot be empty.")
    if len(passphrase) > MAX_PASSPHRASE_LENGTH:
        raise ValueError(f"Passphrase exceeds maximum length ({MAX_PASSPHRASE_LENGTH}).")
    if iterations < PBKDF2_ITERATIONS or iterations > MAX_PBKDF2_ITERATIONS:
        raise ValueError(
            f"KDF iterations out of allowed security bounds ({PBKDF2_ITERATIONS}..{MAX_PBKDF2_ITERATIONS})."
        )
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=KEY_BYTES,
        salt=salt,
        iterations=iterations,
    )
    return kdf.derive(passphrase.encode("utf-8"))


def encrypt_vault_bytes(
    plaintext: bytes,
    passphrase: str,
    object_key: str,
    user_id: str = "",
) -> bytes:
    """
    Encrypts payload bytes client-side using AES-256-GCM and AAD bound to (user_id, object_key).
    Returns a UTF-8 JSON envelope suitable for direct S3 storage.
    """
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    salt = os.urandom(SALT_BYTES)
    nonce = os.urandom(NONCE_BYTES)
    key = derive_key(passphrase, salt, iterations=PBKDF2_ITERATIONS)
    aad = _build_aad(object_key=object_key, user_id=user_id)
    ct = AESGCM(key).encrypt(nonce, plaintext, aad)

    envelope = {
        "enc": E2EE_FORMAT,
        "kdf": "pbkdf2-sha256",
        "iterations": PBKDF2_ITERATIONS,
        "salt": base64.b64encode(salt).decode("ascii"),
        "nonce": base64.b64encode(nonce).decode("ascii"),
        "aad": aad.decode("utf-8"),
        "ciphertext": base64.b64encode(ct).decode("ascii"),
    }
    return json.dumps(envelope, separators=(",", ":"), ensure_ascii=True).encode("utf-8")


def is_e2ee_envelope(raw_bytes: bytes) -> bool:
    """Checks whether raw bytes represent an Extra E2EE envelope."""
    try:
        parsed = json.loads(raw_bytes.decode("utf-8"))
        return isinstance(parsed, dict) and parsed.get("enc") == E2EE_FORMAT
    except Exception:
        return False


def decrypt_vault_bytes(
    envelope_bytes: bytes,
    passphrase: str,
    object_key: str,
    user_id: str = "",
) -> bytes:
    """
    Verifies AAD binding and decrypts an Extra AES-256-GCM vault envelope.
    Raises ValueError or cryptography.exceptions.InvalidTag on tamper, wrong passphrase, or path swap.
    """
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    envelope = json.loads(envelope_bytes.decode("utf-8"))
    if not isinstance(envelope, dict) or envelope.get("enc") != E2EE_FORMAT:
        raise ValueError("Unsupported or non-encrypted vault payload format.")

    iterations = int(envelope.get("iterations") or 0)
    if iterations < PBKDF2_ITERATIONS or iterations > MAX_PBKDF2_ITERATIONS:
        raise ValueError("Refusing envelope with out-of-bounds PBKDF2 iteration count.")

    expected_aad = _build_aad(object_key=object_key, user_id=user_id)
    provided_aad = str(envelope.get("aad") or "").encode("utf-8")
    if not hmac.compare_digest(provided_aad, expected_aad):
        raise ValueError("E2EE AAD mismatch: object path or account identity does not match envelope.")

    try:
        salt = base64.b64decode(envelope["salt"], validate=True)
        nonce = base64.b64decode(envelope["nonce"], validate=True)
        ct = base64.b64decode(envelope["ciphertext"], validate=True)
    except (KeyError, TypeError, binascii.Error) as exc:
        raise ValueError(f"Malformed E2EE envelope encoding: {exc}") from exc
    if len(salt) != SALT_BYTES or len(nonce) != NONCE_BYTES:
        raise ValueError("Malformed E2EE salt or nonce length.")

    key = derive_key(passphrase, salt, iterations=iterations)
    return AESGCM(key).decrypt(nonce, ct, expected_aad)
