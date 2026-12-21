#!/usr/bin/env python3
"""
Package the built Extra Desktop Companion frontend (app/dist) into
dist/extra-cockpit-dist.zip for GitHub Releases and extra.yantraos.com/download/.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path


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

    files = sorted(p for p in cockpit_dist.rglob("*") if p.is_file())
    with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for file_path in files:
            arcname = file_path.relative_to(cockpit_dist).as_posix()
            zf.write(file_path, arcname)

    print(
        f"[OK] Packaged {len(files)} cockpit assets -> {archive_path} ({archive_path.stat().st_size:,} bytes)"
    )

    if sync_web:
        web_download_dir = repo_root.parent / "extra.yantraos.com" / "public" / "download"
        if web_download_dir.parent.is_dir():
            web_download_dir.mkdir(parents=True, exist_ok=True)
            web_dest = web_download_dir / "extra-cockpit-dist.zip"
            shutil.copy2(archive_path, web_dest)
            print(f"[OK] Synced to website distribution: {web_dest}")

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
