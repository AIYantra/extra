"""Engine identity proof for the loopback token.

A client must not hand its loopback bearer token to whatever listens on the engine
port. Anything can imitate the public /health body, so the check is a challenge:
the client sends a random nonce and the engine answers with HMAC-SHA256 keyed by the
shared token. A listener without the token cannot produce the proof, and the token
itself never leaves the client until the proof verifies. An engine that predates this
field returns no proof and is treated as unverified.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import urllib.parse
import urllib.request
from typing import Any, Optional

PROOF_FIELD = "identity_proof"
CHALLENGE_PARAM = "challenge"
_DOMAIN = b"extra-engine-identity-v1:"


def compute_proof(token: str, nonce: str) -> str:
    """Hex HMAC-SHA256 of the nonce, keyed by the shared token."""
    return hmac.new(token.encode("utf-8"), _DOMAIN + nonce.encode("utf-8"), hashlib.sha256).hexdigest()


def verify_proof(token: str, nonce: str, proof: Any) -> bool:
    return bool(token) and isinstance(proof, str) and hmac.compare_digest(compute_proof(token, nonce), proof)


def verify_engine_identity(base_url: str, token: str, timeout: float = 1.0) -> bool:
    """True only when the listener at base_url proves it holds `token`.

    Sends no Authorization header. Any error, missing proof or wrong proof is False.
    """
    if not token:
        return False
    nonce = secrets.token_hex(16)
    url = f"{base_url.rstrip('/')}/health?{urllib.parse.urlencode({CHALLENGE_PARAM: nonce})}"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Extra-Identity-Check"}, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace") or "{}")
    except Exception:
        return False
    return isinstance(data, dict) and verify_proof(token, nonce, data.get(PROOF_FIELD))


def proof_for_request(token: Optional[str], nonce: Optional[str]) -> Optional[str]:
    """Server side: the proof to add to a /health body, or None when it can't be made."""
    if not token or not nonce or len(nonce) > 128:
        return None
    return compute_proof(token, nonce)
