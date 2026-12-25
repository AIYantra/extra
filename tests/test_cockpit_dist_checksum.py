"""QA-012: the cockpit archive is reproducible, ships a SHA-256 file, and the installer checks it."""

from __future__ import annotations

import hashlib
import io
import sys
import urllib.error
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.package_cockpit_dist import package_cockpit_dist  # noqa: E402

from extra.cli import ensure_cockpit_dist  # noqa: E402

SITE_URL = "https://extra.yantraos.com/download/extra-cockpit-dist.zip"
GITHUB_URL = "https://github.com/AIYantra/extra/releases/latest/download/extra-cockpit-dist.zip"


def _zip(marker: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("index.html", f"<html>{marker}</html>")
    return buf.getvalue()


def _resp(body: bytes) -> MagicMock:
    r = MagicMock()
    r.status = 200
    r.read.side_effect = lambda *a: body
    r.__enter__.return_value = r
    r.__exit__.return_value = False
    return r


def _fake_net(files: dict):
    def _open(req, *a, **k):
        url = getattr(req, "full_url", req)
        if url not in files:
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
        return _resp(files[url])

    return _open


def _repo(tmp_path: Path) -> Path:
    (tmp_path / "app").mkdir()
    return tmp_path


def test_matching_checksum_is_accepted(tmp_path):
    body = _zip("site")
    files = {SITE_URL: body, SITE_URL + ".sha256": f"{hashlib.sha256(body).hexdigest()}  x.zip\n".encode()}
    repo = _repo(tmp_path)
    with patch("urllib.request.urlopen", side_effect=_fake_net(files)):
        assert ensure_cockpit_dist(repo) is True
    assert "site" in (repo / "app" / "dist" / "index.html").read_text()


def test_mismatched_checksum_falls_through_to_the_next_source(tmp_path):
    good = _zip("github")
    files = {
        SITE_URL: _zip("tampered"),
        SITE_URL + ".sha256": ("0" * 64 + "  x.zip\n").encode(),
        GITHUB_URL: good,
        GITHUB_URL + ".sha256": f"{hashlib.sha256(good).hexdigest()}  x.zip\n".encode(),
    }
    repo = _repo(tmp_path)
    with patch("urllib.request.urlopen", side_effect=_fake_net(files)):
        assert ensure_cockpit_dist(repo) is True
    assert "github" in (repo / "app" / "dist" / "index.html").read_text()


def test_garbage_checksum_file_is_not_trusted(tmp_path):
    files = {SITE_URL: _zip("site"), SITE_URL + ".sha256": b"<html>not a hash</html>"}
    repo = _repo(tmp_path)
    with (
        patch("urllib.request.urlopen", side_effect=_fake_net(files)),
        patch("shutil.which", return_value=None),
    ):
        assert ensure_cockpit_dist(repo) is False
    assert not (repo / "app" / "dist" / "index.html").exists()


def test_packaging_is_reproducible_and_writes_a_sidecar(tmp_path):
    a = package_cockpit_dist(output_dir=tmp_path / "a", build=False, sync_web=False)
    b = package_cockpit_dist(output_dir=tmp_path / "b", build=False, sync_web=False)
    assert a.read_bytes() == b.read_bytes()
    sidecar = a.with_name(a.name + ".sha256").read_text(encoding="utf-8")
    assert sidecar == f"{hashlib.sha256(a.read_bytes()).hexdigest()}  extra-cockpit-dist.zip\n"
    with zipfile.ZipFile(a) as zf:
        assert all(i.date_time == (1980, 1, 1, 0, 0, 0) for i in zf.infolist())
