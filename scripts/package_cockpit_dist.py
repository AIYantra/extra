#!/usr/bin/env python3
"""
Package the built Extra Desktop Companion frontend (app/dist) into
dist/extra-cockpit-dist.zip for GitHub Releases and extra.yantraos.com/download/.
"""

from __future__ import annotations

import argparse
import hashlib
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ZIP_FIXED_DATE_TIME = (1980, 1, 1, 0, 0, 0)


def write_sha256_sidecar(archive_path: Path) -> Path:
    """Write `<archive>.sha256` in sha256sum format ("<hex>  <name>") and return its path."""
    digest = hashlib.sha256(archive_path.read_bytes()).hexdigest()
    sha_path = archive_path.with_name(archive_path.name + ".sha256")
    sha_path.write_text(f"{digest}  {archive_path.name}\n", encoding="utf-8", newline="\n")
    print(f"[OK] SHA-256 {digest} -> {sha_path}")
    return sha_path


def package_cockpit_dist(
    output_dir: Path | None = None,
    build: bool = False,
    sync_web: bool = True,
) -> Path:
    """Create extra-cockpit-dist.zip from app/dist and optionally sync to extra.yantraos.com."""
    repo_root = Path(__file__).resolve().parent.parent
    app_dir = repo_root / "app"
    cockpit_dist = app_dir / "dist"

    if build or not (cockpit_dist / "index.html").is_file():
        npm_bin = shutil.which("npm")
        if not npm_bin:
            raise RuntimeError(f"Built cockpit frontend missing at {cockpit_dist} and 'npm' was not found.")
        if not (app_dir / "node_modules").is_dir():
            subprocess.run([npm_bin, "ci"], cwd=str(app_dir), check=True)
        subprocess.run([npm_bin, "run", "build"], cwd=str(app_dir), check=True)

    if not (cockpit_dist / "index.html").is_file():
        raise FileNotFoundError(f"Missing built cockpit index.html at {cockpit_dist}")

    out_dir = output_dir or (repo_root / "dist")
    out_dir.mkdir(parents=True, exist_ok=True)
    archive_path = out_dir / "extra-cockpit-dist.zip"

    files = sorted(
        (p for p in cockpit_dist.rglob("*") if p.is_file()),
        key=lambda p: p.relative_to(cockpit_dist).as_posix(),
    )
    # Reproducible archive: same inputs give the same bytes on any machine (QA-012), so the copy
    # on the website and the GitHub release asset can be compared by SHA-256.
    with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for file_path in files:
            info = zipfile.ZipInfo(
                file_path.relative_to(cockpit_dist).as_posix(), date_time=ZIP_FIXED_DATE_TIME
            )
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            zf.writestr(info, file_path.read_bytes(), compresslevel=9)
    sha_path = write_sha256_sidecar(archive_path)

    print(
        f"[OK] Packaged {len(files)} cockpit assets -> {archive_path} ({archive_path.stat().st_size:,} bytes)"
    )

    if sync_web:
        web_download_dir = repo_root.parent / "extra.yantraos.com" / "public" / "download"
        if web_download_dir.parent.is_dir():
            web_download_dir.mkdir(parents=True, exist_ok=True)
            web_dest = web_download_dir / "extra-cockpit-dist.zip"
            shutil.copy2(archive_path, web_dest)
            shutil.copy2(sha_path, web_download_dir / sha_path.name)
            print(f"[OK] Synced to website distribution: {web_dest} (+ {sha_path.name})")

    return archive_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Package Extra cockpit frontend dist archive.")
    parser.add_argument("--build", action="store_true", help="Run npm run build in app/ before packaging.")
    parser.add_argument(
        "--no-sync-web",
        action="store_true",
        help="Do not copy archive into sibling extra.yantraos.com/public/download/.",
    )
    parser.add_argument("--output-dir", default=None, help="Override output directory (default: dist/).")
    args = parser.parse_args(argv)

    out_dir = Path(args.output_dir).resolve() if args.output_dir else None
    package_cockpit_dist(output_dir=out_dir, build=args.build, sync_web=not args.no_sync_web)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
