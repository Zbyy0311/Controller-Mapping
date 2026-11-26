#!/usr/bin/env python3
"""Verify the pinned portable native toolchain, or explicitly prepare it."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import shutil
import sys
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "build-tools" / "native-usb"
MANIFEST = TOOLS / "native-toolchain-manifest.json"


def digest_file(path: Path, algorithm: str) -> str:
    digest = hashlib.sha512() if algorithm == "sha512-base64" else hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    if algorithm == "sha512-base64":
        return base64.b64encode(digest.digest()).decode("ascii")
    return digest.hexdigest()


def member_digest(archive: zipfile.ZipFile, member: zipfile.ZipInfo) -> str:
    digest = hashlib.sha256()
    with archive.open(member) as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def safe_target(relative: str) -> Path:
    parts = PurePosixPath(relative).parts
    if not parts or PurePosixPath(relative).is_absolute() or any(p in ("", ".", "..") for p in parts):
        raise ValueError(f"Unsafe target path in manifest: {relative}")
    target = TOOLS.joinpath(*parts)
    if not target.resolve().is_relative_to(TOOLS.resolve()):
        raise ValueError(f"Target escapes the project tool directory: {relative}")
    return target


def download(artifact: dict, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(destination.name + ".part")
    try:
        request = urllib.request.Request(artifact["url"], headers={"User-Agent": "ControllerMapping-toolchain-preparer"})
        with urllib.request.urlopen(request, timeout=60) as response, temporary.open("wb") as output:
            shutil.copyfileobj(response, output, 1024 * 1024)
        actual = digest_file(temporary, artifact["hashAlgorithm"])
        if actual != artifact["hash"]:
            raise ValueError(f"Downloaded hash mismatch for {artifact['id']}: {actual}")
        if destination.exists():
            raise FileExistsError(f"Refusing to replace an existing cache file: {destination}")
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("Verify", "Prepare"), default="Verify")
    parser.add_argument("--scope", choices=("all", "sdk"), default="all")
    args = parser.parse_args()

    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    artifacts = [item for item in manifest["artifacts"] if args.scope == "all" or item["scope"] == "sdk"]
    for artifact in artifacts:
        package = TOOLS / "downloads" / artifact["file"]
        if not package.is_file():
            if args.mode == "Verify":
                raise FileNotFoundError(f"Cached package is missing: {package}")
            download(artifact, package)
        actual = digest_file(package, artifact["hashAlgorithm"])
        if actual != artifact["hash"]:
            raise ValueError(f"Package hash mismatch for {artifact['id']}: {actual}")
        with zipfile.ZipFile(package) as archive:
            for rule in artifact["rules"]:
                members = [m for m in archive.infolist() if not m.is_dir() and m.filename.startswith(rule["sourcePrefix"])]
                if len(members) != rule["files"]:
                    raise ValueError(f"{artifact['id']} {rule['sourcePrefix']!r}: expected {rule['files']} files, found {len(members)}")
                for member in members:
                    relative = rule["targetPrefix"] + member.filename[len(rule["sourcePrefix"]):]
                    target = safe_target(relative)
                    expected = member_digest(archive, member)
                    if target.is_file():
                        if digest_file(target, "sha256") != expected:
                            raise ValueError(f"Prepared file differs from pinned package: {target}")
                    elif args.mode == "Verify":
                        raise FileNotFoundError(f"Prepared file is missing: {target}")
                    else:
                        target.parent.mkdir(parents=True, exist_ok=True)
                        try:
                            with archive.open(member) as source, target.open("xb") as output:
                                shutil.copyfileobj(source, output, 1024 * 1024)
                        except BaseException:
                            target.unlink(missing_ok=True)
                            raise
                        if digest_file(target, "sha256") != expected:
                            target.unlink(missing_ok=True)
                            raise ValueError(f"Extracted file hash mismatch: {target}")
        print(f"{artifact['id']}: package hash OK; {sum(r['files'] for r in artifact['rules'])} mapped files OK")

    x64 = next((item for item in artifacts if item["id"] == "windows-sdk-cpp-x64-10.0.26100.9457"), None)
    if x64:
        provenance = json.loads((TOOLS / "sdk-x64-provenance.json").read_text(encoding="utf-8"))
        count = sum(rule["files"] for rule in x64["rules"])
        if provenance.get("filesExtracted") != count:
            raise ValueError(f"sdk-x64-provenance.json filesExtracted must be {count}")
        if provenance.get("sha512") != x64["hash"]:
            raise ValueError("sdk-x64-provenance.json package hash does not match the pinned NuGet catalog hash")
    print(f"{args.mode} complete ({args.scope}); no installer or system-wide changes performed")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)
