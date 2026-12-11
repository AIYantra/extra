"""
Cloud Brain Delta Sync & AWS S3 Vault Client for Extra.
Connects local ~/.extra/skills, ~/.extra/sync/events, and ~/.extra/workspace/vault
to /api/vault/* with explicit token precedence, opt-in AES-256-GCM E2EE, and LWW replay.
"""

from __future__ import annotations

import hashlib
import json
import mimetypes
import os
import re
import tempfile
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests

from extra.core.evolution.crystallizer import validate_evolution_payload
from extra.core.evolution.os_tags import (
    get_current_os_family,
    is_skill_compatible_with_os,
    normalize_os_family,
    parse_skill_frontmatter_text,
)
from extra.core.memory.sqlite_store import get_default_sqlite_path
from extra.core.sync.crypto import (
    decrypt_vault_bytes,
    encrypt_vault_bytes,
    get_unlocked_e2ee_passphrase,
    is_e2ee_envelope,
    is_e2ee_unlocked,
)
from extra.core.sync.delta_log import (
    _safe_skill_dir,
    apply_remote_deltas,
    get_default_sync_dir,
    get_sync_cursor,
    mark_pushed_seq,
    read_local_deltas,
)
from extra.core.workflows.models import WorkflowDefinition, validate_workflow_slug

DEFAULT_HUB_URL = "https://extra.yantraos.com"
_SAFE_VAULT_REL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_./-]{0,255}$")
_SYNC_NOW_LOCK = threading.RLock()
_VALID_CATEGORIES = ("skills", "sync", "vault")


def get_default_vault_dir() -> Path:
    """Returns ~/.extra/workspace/vault and ensures it exists."""
    vdir = Path.home() / ".extra" / "workspace" / "vault"
    vdir.mkdir(parents=True, exist_ok=True)
    return vdir


def normalize_vault_object_key(raw_key: str) -> str:
    """Validates and returns canonical '<skills|sync|vault>/<rel_path>' key."""
    raw = str(raw_key or "").strip()
    if not raw or "\\" in raw or raw.startswith("/") or raw.endswith("/"):
        raise ValueError(f"Invalid vault key: {raw_key!r}")
    key = raw
    if len(key) > 256 or "//" in key:
        raise ValueError(f"Invalid vault key: {raw_key!r}")
    if not _SAFE_VAULT_REL_RE.fullmatch(key):
        raise ValueError(f"Unsupported characters in vault key: {raw_key!r}")
    segments = key.split("/")
    if len(segments) < 2 or segments[0] not in _VALID_CATEGORIES:
        raise ValueError(f"Vault key must start with one of {_VALID_CATEGORIES}: {raw_key!r}")
    if any(seg in ("", ".", "..") for seg in segments):
        raise ValueError(f"Invalid vault path segment in key: {raw_key!r}")
    return key


def resolve_sync_auth(
    auth_token: Optional[str] = None,
    hub_url: Optional[str] = None,
    config_path: Optional[Path] = None,
) -> Tuple[str, Optional[str], str]:
    """
    Resolves (hub_base_url, bearer_token, user_id).
    Explicit `auth_token` ALWAYS takes precedence over ~/.extra/config.json.
    """
    cfg_file = config_path or (Path.home() / ".extra" / "config.json")
    cfg: Dict[str, Any] = {}
    if cfg_file.exists():
        try:
            loaded = json.loads(cfg_file.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                cfg = loaded
        except Exception:
            cfg = {}

    resolved_hub = (
        (hub_url or os.environ.get("EXTRA_HUB_URL") or cfg.get("hub_url") or DEFAULT_HUB_URL)
        .strip()
        .rstrip("/")
    )
    user_id = str(cfg.get("user_id") or "").strip()

    explicit = (auth_token or "").strip()
    if explicit:
        return resolved_hub, explicit, user_id

    if cfg.get("is_local_mode", False):
        return resolved_hub, None, user_id

    disk_tok = str(cfg.get("relay_token") or os.environ.get("EXTRA_RELAY_TOKEN") or "").strip()
    if disk_tok and disk_tok != "anonymous":
        return resolved_hub, disk_tok, user_id
    return resolved_hub, None, user_id


def _auth_headers(token: Optional[str]) -> Dict[str, str]:
    if not token:
        raise RuntimeError(
            "No Extra Cloud token configured. Sign in via 'extra connect' or pass an explicit token."
        )
    return {
        "Authorization": f"Bearer {token}",
        "User-Agent": "extra-desktop-sync/0.4.5",
    }


class VaultHubError(RuntimeError):
    """Structured HTTP error raised by Extra Cloud Hub / Vault endpoints."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int = 0,
        error_code: str = "",
        payload: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.error_code = error_code
        self.payload = payload or {}


def _parse_json_error_safe(resp: requests.Response, fallback_msg: str) -> Dict[str, Any]:
    """Parses HTTP JSON safely, surfacing non-JSON 4xx/5xx error text without JSONDecodeError."""
    raw_text = resp.text or ""
    data: Optional[Dict[str, Any]] = None
    if raw_text:
        try:
            loaded = json.loads(raw_text)
            if isinstance(loaded, dict):
                data = loaded
        except ValueError:
            data = None
    if resp.status_code >= 400 or not data or not data.get("success", False):
        err_code = str((data or {}).get("error") or "").strip() if isinstance(data, dict) else ""
        detail_msg = str((data or {}).get("message") or "").strip() if isinstance(data, dict) else ""
        if not err_code and raw_text and not raw_text.lstrip().startswith("<"):
            err_code = raw_text.strip()[:200]
        err_text = (
            f"{err_code}: {detail_msg}"
            if err_code and detail_msg and err_code not in detail_msg
            else (detail_msg or err_code or f"{fallback_msg} ({resp.status_code})")
        )
        raise VaultHubError(
            err_text,
            status_code=int(getattr(resp, "status_code", 0) or 0),
            error_code=err_code,
            payload=data if isinstance(data, dict) else {},
        )
    return data


def _read_sync_preferences(config_path: Optional[Path] = None) -> Dict[str, Any]:
    cfg_file = config_path or (Path.home() / ".extra" / "config.json")
    if cfg_file.exists():
        try:
            loaded = json.loads(cfg_file.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                return loaded
        except Exception:
            pass
    return {}


def fetch_vault_manifest(
    category: Optional[str] = None,
    auth_token: Optional[str] = None,
    hub_url: Optional[str] = None,
    config_path: Optional[Path] = None,
    timeout: float = 15.0,
) -> Dict[str, Any]:
    base_url, tok, _ = resolve_sync_auth(auth_token=auth_token, hub_url=hub_url, config_path=config_path)
    params = {"category": category} if category else None
    resp = requests.get(
        f"{base_url}/api/vault/manifest",
        headers=_auth_headers(tok),
        params=params,
        timeout=timeout,
    )
    return _parse_json_error_safe(resp, "Manifest fetch failed")


def _is_remote_object_e2ee(base_url: str, tok: str, norm_key: str, timeout: float = 10.0) -> bool:
    """Checks via Range-0..255 probe whether an existing cloud Vault key is an E2EE envelope."""
    try:
        dl_resp = requests.post(
            f"{base_url}/api/vault/presign-download",
            headers={**_auth_headers(tok), "Content-Type": "application/json"},
            json={"key": norm_key},
            timeout=min(timeout, 10.0),
        )
        if dl_resp.status_code != 200:
            return False
        dl_url = dl_resp.json().get("download_url")
        if not dl_url:
            return False
        head_resp = requests.get(
            dl_url,
            headers={"Range": "bytes=0-255"},
            timeout=min(timeout, 10.0),
        )
        if head_resp.status_code not in (200, 206):
            return False
        chunk = (head_resp.content or b"")[:256]
        return chunk.lstrip().startswith(b"{") and b'"enc"' in chunk and b"aes-256-gcm-v1" in chunk
    except Exception:
        return False


def upload_vault_bytes(
    key: str,
    raw_bytes: bytes,
    content_type: Optional[str] = None,
    passphrase: Optional[str] = None,
    user_id: Optional[str] = None,
    auth_token: Optional[str] = None,
    hub_url: Optional[str] = None,
    config_path: Optional[Path] = None,
    timeout: float = 30.0,
    allow_plaintext_overwrite_e2ee: bool = False,
) -> Dict[str, Any]:
    """Uploads raw or E2EE-encrypted bytes to S3 Vault via presigned URL."""
    norm_key = normalize_vault_object_key(key)
    base_url, tok, cfg_uid = resolve_sync_auth(
        auth_token=auth_token, hub_url=hub_url, config_path=config_path
    )
    effective_uid = cfg_uid if user_id is None else user_id
    effective_pass = passphrase if passphrase is not None else get_unlocked_e2ee_passphrase()

    if not effective_pass and not allow_plaintext_overwrite_e2ee:
        if _is_remote_object_e2ee(base_url, tok, norm_key, timeout=timeout):
            raise PermissionError(
                f"{norm_key}: E2EE passphrase locked — refusing to overwrite encrypted cloud object with plaintext."
            )

    payload_bytes = raw_bytes
    encrypted = False
    guessed_ct = content_type or mimetypes.guess_type(norm_key)[0] or "application/octet-stream"
    if effective_pass:
        payload_bytes = encrypt_vault_bytes(
            raw_bytes,
            passphrase=effective_pass,
            object_key=norm_key,
            user_id=effective_uid,
        )
        encrypted = True
        guessed_ct = "application/json"

    sha_hex = hashlib.sha256(payload_bytes).hexdigest()
    presign_resp = requests.post(
        f"{base_url}/api/vault/presign-upload",
        headers={**_auth_headers(tok), "Content-Type": "application/json"},
        json={
            "key": norm_key,
            "size_bytes": len(payload_bytes),
            "content_type": guessed_ct,
            "sha256": sha_hex,
            "encrypted": encrypted,
        },
        timeout=timeout,
    )
    presign_data = _parse_json_error_safe(presign_resp, "Presign upload failed")

    put_headers = dict(presign_data.get("headers") or {"Content-Type": guessed_ct})
    put_headers.pop("Content-Length", None)
    put_headers.pop("content-length", None)
    put_resp = requests.put(
        presign_data["upload_url"],
        data=payload_bytes,
        headers=put_headers,
        timeout=max(timeout, 60.0),
    )
    if put_resp.status_code >= 400:
        raise RuntimeError(f"S3 upload failed ({put_resp.status_code}): {put_resp.text[:200]}")

    return {
        "success": True,
        "key": norm_key,
        "size_bytes": len(payload_bytes),
        "encrypted": encrypted,
        "sha256": sha_hex,
        "used_bytes": presign_data.get("used_bytes"),
        "quota_bytes": presign_data.get("quota_bytes"),
        "plan": presign_data.get("plan"),
    }


def download_vault_bytes(
    key: str,
    passphrase: Optional[str] = None,
    user_id: Optional[str] = None,
    auth_token: Optional[str] = None,
    hub_url: Optional[str] = None,
    config_path: Optional[Path] = None,
    timeout: float = 30.0,
) -> Tuple[bytes, Dict[str, Any]]:
    """Downloads a Vault object via presigned URL and decrypts automatically if E2EE-wrapped."""
    norm_key = normalize_vault_object_key(key)
    base_url, tok, cfg_uid = resolve_sync_auth(
        auth_token=auth_token, hub_url=hub_url, config_path=config_path
    )
    effective_uid = cfg_uid if user_id is None else user_id

    presign_resp = requests.post(
        f"{base_url}/api/vault/presign-download",
        headers={**_auth_headers(tok), "Content-Type": "application/json"},
        json={"key": norm_key},
        timeout=timeout,
    )
    presign_data = _parse_json_error_safe(presign_resp, "Presign download failed")

    get_resp = requests.get(presign_data["download_url"], timeout=max(timeout, 60.0))
    if get_resp.status_code >= 400:
        raise RuntimeError(f"S3 download failed ({get_resp.status_code})")

    raw = get_resp.content
    was_encrypted = is_e2ee_envelope(raw)
    if was_encrypted:
        effective_pass = passphrase if passphrase is not None else get_unlocked_e2ee_passphrase()
        if not effective_pass:
            raise ValueError("Vault object is E2EE encrypted. Unlock passphrase first.")
        raw = decrypt_vault_bytes(
            raw,
            passphrase=effective_pass,
            object_key=norm_key,
            user_id=effective_uid,
        )

    return raw, {
        "key": norm_key,
        "encrypted": was_encrypted,
        "size_bytes": len(raw),
        "etag": presign_data.get("etag", ""),
    }


def delete_vault_object(
    key: str,
    auth_token: Optional[str] = None,
    hub_url: Optional[str] = None,
    config_path: Optional[Path] = None,
    timeout: float = 15.0,
) -> Dict[str, Any]:
    norm_key = normalize_vault_object_key(key)
    base_url, tok, _ = resolve_sync_auth(auth_token=auth_token, hub_url=hub_url, config_path=config_path)
    resp = requests.delete(
        f"{base_url}/api/vault/object",
        headers=_auth_headers(tok),
        params={"key": norm_key},
        timeout=timeout,
    )
    return _parse_json_error_safe(resp, "Delete failed")


def put_vault_file(
    local_path: Path,
    vault_key: Optional[str] = None,
    passphrase: Optional[str] = None,
    auth_token: Optional[str] = None,
    hub_url: Optional[str] = None,
    config_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Uploads a local file into 'vault/<filename_or_key>'."""
    src = Path(local_path).resolve()
    if not src.is_file():
        raise FileNotFoundError(f"Local file not found: {src}")
    rel = vault_key or f"vault/{src.name}"
    if not any(rel.startswith(f"{c}/") for c in _VALID_CATEGORIES):
        rel = f"vault/{rel.lstrip('/')}"
    return upload_vault_bytes(
        key=rel,
        raw_bytes=src.read_bytes(),
        passphrase=passphrase,
        auth_token=auth_token,
        hub_url=hub_url,
        config_path=config_path,
    )


def get_vault_file(
    vault_key: str,
    dest_path: Optional[Path] = None,
    vault_dir: Optional[Path] = None,
    passphrase: Optional[str] = None,
    auth_token: Optional[str] = None,
    hub_url: Optional[str] = None,
    config_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Downloads a Vault object safely to disk."""
    norm_key = normalize_vault_object_key(vault_key)
    data_bytes, meta = download_vault_bytes(
        key=norm_key,
        passphrase=passphrase,
        auth_token=auth_token,
        hub_url=hub_url,
        config_path=config_path,
    )
    base_vault = (vault_dir or get_default_vault_dir()).resolve()
    if dest_path is None:
        rel_name = norm_key.split("/", 1)[1] if norm_key.startswith("vault/") else norm_key
        out_path = (base_vault / rel_name).resolve()
        if out_path == base_vault or not out_path.is_relative_to(base_vault):
            raise ValueError("Resolved Vault output path escapes Vault workspace.")
    else:
        out_path = Path(dest_path).resolve()

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(data_bytes)
    meta["saved_path"] = str(out_path)
    return meta


def _collect_local_sync_files(
    sync_dir: Path,
    skills_dir: Path,
    vault_dir: Path,
    device_id: str,
    push_deltas: bool = True,
    push_skills: bool = True,
    push_vault: bool = True,
    os_filter: str = "all",
) -> List[Tuple[str, bytes, str]]:
    """Collects (vault_key, raw_bytes, content_type) candidates for sync push."""
    items: List[Tuple[str, bytes, str]] = []
    if push_deltas:
        ev_dir = sync_dir / "events" / device_id
        if ev_dir.is_dir():
            for jf in sorted(ev_dir.glob("*.jsonl")):
                try:
                    norm_k = normalize_vault_object_key(f"sync/{device_id}/{jf.name}")
                    items.append((norm_k, jf.read_bytes(), "application/x-ndjson"))
                except ValueError:
                    continue
    if push_skills and skills_dir.is_dir():
        for skill_dir in sorted(skills_dir.iterdir()):
            if not skill_dir.is_dir():
                continue
            slug = skill_dir.name
            smd = skill_dir / "SKILL.md"
            fjson = skill_dir / "flow.json"
            sibling_os = None
            if smd.is_file():
                try:
                    norm_k = normalize_vault_object_key(f"skills/{slug}/SKILL.md")
                    raw_bytes = smd.read_bytes()
                    fm = parse_skill_frontmatter_text(raw_bytes.decode("utf-8", errors="replace"))
                    sibling_os = fm.get("os_family")
                    if os_filter != "all" and not is_skill_compatible_with_os(sibling_os, os_filter):
                        continue
                    items.append((norm_k, raw_bytes, "text/markdown"))
                except ValueError:
                    continue
            if fjson.is_file():
                try:
                    validate_workflow_slug(slug)
                    norm_fk = normalize_vault_object_key(f"skills/{slug}/flow.json")
                    raw_fbytes = fjson.read_bytes()
                    wf_obj = WorkflowDefinition.from_dict(json.loads(raw_fbytes.decode("utf-8")))
                    wf_os = sibling_os or (wf_obj.metadata or {}).get("os_family")
                    if (
                        os_filter != "all"
                        and wf_os
                        and not is_skill_compatible_with_os(str(wf_os), os_filter)
                    ):
                        continue
                    items.append((norm_fk, raw_fbytes, "application/json"))
                except (ValueError, json.JSONDecodeError):
                    continue
    if push_vault and vault_dir.is_dir():
        for fpath in sorted(vault_dir.rglob("*")):
            if not fpath.is_file():
                continue
            rel = fpath.relative_to(vault_dir).as_posix()
            try:
                norm_k = normalize_vault_object_key(f"vault/{rel}")
                ct = mimetypes.guess_type(str(fpath))[0] or "application/octet-stream"
                items.append((norm_k, fpath.read_bytes(), ct))
            except ValueError:
                continue
    return items


def sync_now(
    push: bool = True,
    pull: bool = True,
    passphrase: Optional[str] = None,
    auth_token: Optional[str] = None,
    hub_url: Optional[str] = None,
    config_path: Optional[Path] = None,
    sync_dir: Optional[Path] = None,
    skills_dir: Optional[Path] = None,
    vault_dir: Optional[Path] = None,
    sqlite_path: Optional[Path] = None,
    os_filter: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Runs bidirectional incremental sync between local state and AWS S3 Vault:
    - Pushes local JSONL deltas, evolved skills, and workspace vault files missing/changed remotely.
    - Respects skill.delete tombstones (propagates deletes, blocks resurrection on pull).
    - Pulls remote device JSONL deltas via LWW apply_remote_deltas() first, then remote skills safely.
    """
    with _SYNC_NOW_LOCK:
        return _sync_now_locked(
            push=push,
            pull=pull,
            passphrase=passphrase,
            auth_token=auth_token,
            hub_url=hub_url,
            config_path=config_path,
            sync_dir=sync_dir,
            skills_dir=skills_dir,
            vault_dir=vault_dir,
            sqlite_path=sqlite_path,
            os_filter=os_filter,
        )


def _sync_now_locked(
    push: bool = True,
    pull: bool = True,
    passphrase: Optional[str] = None,
    auth_token: Optional[str] = None,
    hub_url: Optional[str] = None,
    config_path: Optional[Path] = None,
    sync_dir: Optional[Path] = None,
    skills_dir: Optional[Path] = None,
    vault_dir: Optional[Path] = None,
    sqlite_path: Optional[Path] = None,
    os_filter: Optional[str] = None,
) -> Dict[str, Any]:
    base_sync = (sync_dir or get_default_sync_dir()).resolve()
    base_skills = (skills_dir or (Path.home() / ".extra" / "skills")).resolve()
    base_vault = (vault_dir or get_default_vault_dir()).resolve()
    target_sqlite = (sqlite_path or get_default_sqlite_path()).resolve()

    prefs = _read_sync_preferences(config_path)
    effective_os_filter = str(os_filter or prefs.get("sync_os_filter") or "all").strip().lower()
    if effective_os_filter not in ("all", "windows", "macos", "linux", "cross_platform"):
        effective_os_filter = "all"

    cursor = get_sync_cursor(base_sync)
    device_id = cursor["device_id"]
    manifest = fetch_vault_manifest(auth_token=auth_token, hub_url=hub_url, config_path=config_path)
    remote_by_key: Dict[str, Dict[str, Any]] = {
        item["key"]: item for item in manifest.get("items", []) if item.get("key")
    }

    uploaded: List[str] = []
    downloaded: List[str] = []
    merge_stats = {"applied": 0, "skipped_duplicate": 0, "skipped_stale": 0, "rejected": 0}
    errors: List[str] = []
    raw_sync_entitlement = manifest.get("sync_deltas_enabled")
    sync_deltas_enabled: bool = (
        bool(raw_sync_entitlement)
        if raw_sync_entitlement is not None
        else str(manifest.get("plan") or "free").strip().lower() == "pro"
    )
    sync_pro_required = False

    effective_pass = passphrase if passphrase is not None else get_unlocked_e2ee_passphrase()
    pass_fp = (
        hashlib.pbkdf2_hmac(
            "sha256",
            effective_pass.encode("utf-8"),
            b"extra-e2ee-fp-v1",
            600_000,
        ).hex()[:12]
        if effective_pass
        else ""
    )
    pushed_cache_path = base_sync / "pushed_hashes.json"
    pushed_hashes: Dict[str, str] = {}
    if pushed_cache_path.exists():
        try:
            loaded_cache = json.loads(pushed_cache_path.read_text(encoding="utf-8"))
            if isinstance(loaded_cache, dict):
                pushed_hashes = loaded_cache
        except Exception:
            pushed_hashes = {}

    if push:
        # Propagate local skill.delete tombstones to S3 before uploading remaining skills
        lww_map = cursor.get("applied_lww") or {}
        for lww_k, lww_entry in lww_map.items():
            if not str(lww_k).startswith("skill:") or not isinstance(lww_entry, list) or len(lww_entry) < 4:
                continue
            if lww_entry[3] != "skill.delete":
                continue
            slug = str(lww_k)[len("skill:") :]
            for fname in ("SKILL.md", "flow.json"):
                remote_skill_key = f"skills/{slug}/{fname}"
                if remote_skill_key in remote_by_key and not (base_skills / slug / fname).exists():
                    try:
                        delete_vault_object(
                            remote_skill_key,
                            auth_token=auth_token,
                            hub_url=hub_url,
                            config_path=config_path,
                        )
                        pushed_hashes.pop(remote_skill_key, None)
                        remote_by_key.pop(remote_skill_key, None)
                    except Exception as del_ex:
                        errors.append(f"{remote_skill_key}: delete failed: {del_ex}")

        candidates = _collect_local_sync_files(
            base_sync,
            base_skills,
            base_vault,
            device_id,
            os_filter=effective_os_filter,
        )
        uploaded_delta_max_seq = 0
        sync_upload_failed = False
        for vkey, raw_bytes, ct in candidates:
            remote_meta = remote_by_key.get(vkey)
            local_md5 = hashlib.md5(raw_bytes).hexdigest()
            local_sha = hashlib.sha256(raw_bytes).hexdigest()
            prev_cache = str(pushed_hashes.get(vkey) or "")
            cache_sig = f"enc:{pass_fp}:{local_sha}" if effective_pass else f"plain:{local_sha}"
            if remote_meta and (
                (not effective_pass and remote_meta.get("etag") == local_md5) or prev_cache == cache_sig
            ):
                continue

            if vkey.startswith("sync/") and not sync_deltas_enabled:
                sync_pro_required = True
                sync_upload_failed = True
                continue

            if not effective_pass and (
                (remote_meta is not None and prev_cache.startswith("enc:"))
                or (
                    remote_meta is not None
                    and not prev_cache.startswith("plain:")
                    and _is_remote_object_e2ee(
                        *resolve_sync_auth(auth_token=auth_token, hub_url=hub_url, config_path=config_path)[
                            :2
                        ],
                        vkey,
                    )
                )
            ):
                if remote_meta is not None and not prev_cache.startswith("enc:"):
                    pushed_hashes[vkey] = "enc:remote"
                if vkey.startswith("sync/"):
                    sync_upload_failed = True
                errors.append(
                    f"{vkey}: E2EE passphrase locked — refusing to overwrite encrypted cloud object with plaintext."
                )
                continue

            try:
                upload_vault_bytes(
                    key=vkey,
                    raw_bytes=raw_bytes,
                    content_type=ct,
                    passphrase=effective_pass,
                    auth_token=auth_token,
                    hub_url=hub_url,
                    config_path=config_path,
                )
                pushed_hashes[vkey] = cache_sig
                uploaded.append(vkey)
                if vkey.startswith("sync/") and not sync_upload_failed:
                    for line in raw_bytes.decode("utf-8", errors="replace").splitlines():
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            ev = json.loads(line)
                            if isinstance(ev, dict) and int(ev.get("seq", 0)) > uploaded_delta_max_seq:
                                uploaded_delta_max_seq = int(ev["seq"])
                        except Exception:
                            continue
            except VaultHubError as hub_ex:
                if vkey.startswith("sync/"):
                    sync_upload_failed = True
                if vkey.startswith("sync/") and hub_ex.error_code == "pro_required":
                    sync_pro_required = True
                    sync_deltas_enabled = False
                else:
                    errors.append(f"{vkey}: {hub_ex}")
            except Exception as up_ex:
                if vkey.startswith("sync/"):
                    sync_upload_failed = True
                errors.append(f"{vkey}: {up_ex}")

        if sync_pro_required:
            errors.append(
                "sync/: Cross-device Cloud Brain Delta Sync requires Pro Operator (skills & local sync still intact — upgrade at https://extra.yantraos.com/pricing)."
            )

        base_sync.mkdir(parents=True, exist_ok=True)
        tmp_fd, tmp_name = tempfile.mkstemp(prefix=".pushed_hashes.", suffix=".tmp", dir=str(base_sync))
        try:
            with os.fdopen(tmp_fd, "w", encoding="utf-8") as fh:
                fh.write(json.dumps(pushed_hashes, indent=2))
            os.replace(tmp_name, pushed_cache_path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

        if uploaded_delta_max_seq > int(cursor.get("last_pushed_seq", 0)):
            mark_pushed_seq(uploaded_delta_max_seq, sync_dir=base_sync)

    if pull:
        # Phase 1: Pull and apply remote sync deltas FIRST so skill.delete tombstones block skill resurrection
        pulled_events: List[Dict[str, Any]] = []
        for vkey in sorted(remote_by_key):
            if not vkey.startswith("sync/"):
                continue
            parts = vkey.split("/")
            if len(parts) >= 2 and parts[1] == device_id:
                continue
            try:
                raw, _ = download_vault_bytes(
                    key=vkey,
                    passphrase=effective_pass,
                    auth_token=auth_token,
                    hub_url=hub_url,
                    config_path=config_path,
                )
                for line in raw.decode("utf-8", errors="replace").splitlines():
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        parsed_ev = json.loads(line)
                        if isinstance(parsed_ev, dict):
                            pulled_events.append(parsed_ev)
                    except Exception:
                        continue
                downloaded.append(vkey)
            except Exception as ex:
                errors.append(f"{vkey}: {ex}")

        if pulled_events:
            merge_stats = apply_remote_deltas(
                pulled_events,
                sqlite_path=target_sqlite,
                skills_dir=base_skills,
                sync_dir=base_sync,
            )

        # Reload cursor after applying deltas so tombstones are visible for skill download checks
        post_pull_cursor = get_sync_cursor(base_sync)
        post_lww = post_pull_cursor.get("applied_lww") or {}

        # Phase 2: Pull missing non-tombstoned skill artifacts (`SKILL.md` then `flow.json`)
        def _sort_skill_key(vk: str) -> Tuple[str, int, str]:
            segs = vk.split("/")
            slug_part = segs[1] if len(segs) >= 2 else vk
            prio = 0 if vk.endswith("/SKILL.md") else 1
            return (slug_part, prio, vk)

        for vkey in sorted(remote_by_key, key=_sort_skill_key):
            parts = vkey.split("/")
            if len(parts) != 3 or parts[0] != "skills" or parts[2] not in ("SKILL.md", "flow.json"):
                continue
            slug, filename = parts[1], parts[2]
            lww_entry = post_lww.get(f"skill:{slug}")
            if isinstance(lww_entry, list) and len(lww_entry) >= 4 and lww_entry[3] == "skill.delete":
                continue
            safe_dir = _safe_skill_dir(base_skills, slug)
            if safe_dir is None:
                continue
            if filename == "SKILL.md":
                local_skill = safe_dir / "SKILL.md"
                if local_skill.exists():
                    continue
                try:
                    raw, _ = download_vault_bytes(
                        key=vkey,
                        passphrase=effective_pass,
                        auth_token=auth_token,
                        hub_url=hub_url,
                        config_path=config_path,
                    )
                    text = raw.decode("utf-8")
                    if effective_os_filter != "all":
                        fm = parse_skill_frontmatter_text(text)
                        if not is_skill_compatible_with_os(fm.get("os_family"), effective_os_filter):
                            continue
                    if validate_evolution_payload(workflow_summary=slug, instructions=text) is None:
                        safe_dir.mkdir(parents=True, exist_ok=True)
                        local_skill.write_text(text, encoding="utf-8")
                        downloaded.append(vkey)
                except Exception as ex:
                    errors.append(f"{vkey}: {ex}")
            else:
                try:
                    validate_workflow_slug(slug)
                except ValueError:
                    continue
                local_flow = safe_dir / "flow.json"
                if local_flow.exists():
                    continue
                try:
                    raw, _ = download_vault_bytes(
                        key=vkey,
                        passphrase=effective_pass,
                        auth_token=auth_token,
                        hub_url=hub_url,
                        config_path=config_path,
                    )
                    parsed_flow = json.loads(raw.decode("utf-8"))
                    wf_def = WorkflowDefinition.from_dict(parsed_flow)
                    if wf_def.slug != slug:
                        wf_def.slug = slug
                    if effective_os_filter != "all":
                        sib_skill = safe_dir / "SKILL.md"
                        os_fam = (
                            parse_skill_frontmatter_text(
                                sib_skill.read_text(encoding="utf-8", errors="replace")
                            ).get("os_family")
                            if sib_skill.is_file()
                            else (wf_def.metadata or {}).get("os_family")
                        )
                        if os_fam and not is_skill_compatible_with_os(
                            normalize_os_family(str(os_fam)), effective_os_filter
                        ):
                            continue
                    if (
                        validate_evolution_payload(
                            workflow_summary=wf_def.name, instructions=wf_def.description or slug
                        )
                        is not None
                    ):
                        continue
                    safe_dir.mkdir(parents=True, exist_ok=True)
                    local_flow.write_text(
                        json.dumps(wf_def.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8"
                    )
                    downloaded.append(vkey)
                except Exception as ex:
                    errors.append(f"{vkey}: {ex}")

    refreshed = fetch_vault_manifest(auth_token=auth_token, hub_url=hub_url, config_path=config_path)
    uploaded_deltas = sum(1 for k in uploaded if k.startswith("sync/"))
    uploaded_skills = sum(1 for k in uploaded if k.startswith("skills/"))
    uploaded_vault = sum(1 for k in uploaded if k.startswith("vault/"))
    return {
        "success": len(errors) == 0,
        "error": errors[0] if errors else None,
        "device_id": device_id,
        "os_family": get_current_os_family(),
        "os_filter": effective_os_filter,
        "e2ee_active": bool(effective_pass),
        "uploaded_count": len(uploaded),
        "uploaded_deltas": uploaded_deltas,
        "uploaded_skills": uploaded_skills,
        "uploaded_vault": uploaded_vault,
        "uploaded": uploaded,
        "downloaded_count": len(downloaded),
        "downloaded": downloaded,
        "merge": merge_stats,
        "sync_pro_required": sync_pro_required,
        "errors": errors,
        "quota": {
            "plan": refreshed.get("plan", "free"),
            "used_bytes": refreshed.get("used_bytes", 0),
            "quota_bytes": refreshed.get("quota_bytes", 100 * 1024 * 1024),
            "sync_deltas_enabled": bool(
                refreshed.get(
                    "sync_deltas_enabled",
                    str(refreshed.get("plan") or "free").strip().lower() == "pro",
                )
            ),
            "remote_items_count": refreshed.get("count", 0),
        },
    }


def get_sync_status(
    fetch_remote: bool = False,
    auth_token: Optional[str] = None,
    hub_url: Optional[str] = None,
    config_path: Optional[Path] = None,
    sync_dir: Optional[Path] = None,
    vault_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Returns local delta watermark, E2EE lock status, vault files, and optional remote quota."""
    base_sync = (sync_dir or get_default_sync_dir()).resolve()
    base_vault = (vault_dir or get_default_vault_dir()).resolve()
    cursor = get_sync_cursor(base_sync)
    unpushed = read_local_deltas(sync_dir=base_sync, since_seq=int(cursor.get("last_pushed_seq", 0)))
    vault_files = [p for p in base_vault.rglob("*") if p.is_file()] if base_vault.is_dir() else []
    resolved_hub, tok, _ = resolve_sync_auth(auth_token=auth_token, hub_url=hub_url, config_path=config_path)

    status: Dict[str, Any] = {
        "device_id": cursor["device_id"],
        "os_family": get_current_os_family(),
        "hub_url": resolved_hub,
        "cloud_configured": bool(tok),
        "e2ee_unlocked": is_e2ee_unlocked(),
        "next_seq": cursor.get("next_seq", 1),
        "last_pushed_seq": cursor.get("last_pushed_seq", 0),
        "pending_deltas": len(unpushed),
        "vault_dir": str(base_vault),
        "local_vault_files": len(vault_files),
        "local_vault_bytes": sum(p.stat().st_size for p in vault_files),
    }

    if fetch_remote and tok:
        try:
            remote = fetch_vault_manifest(auth_token=tok, hub_url=resolved_hub, config_path=config_path)
            status["remote_manifest"] = remote
        except Exception as ex:
            status["remote_error"] = str(ex)
    return status
