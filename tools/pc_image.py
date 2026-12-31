#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Supply the container image of module pc-image (L37), resolved at build time.

The image is built by image/build-image.sh (the pmOS/Alpine + systemd rootfs) and
published by .github/workflows/image.yml as one pc-image.zip asset of the pc-image
release of this repository. Nothing is pinned: every call resolves the latest
published image against the digest and the SHA256SUMS the release carries, and lands
it in the tree as one plain zstd archive, the one pc-containerd provisions at first
boot (modules/linux/patches/PcTerminal 0009). PC_IMAGE_LOCAL_DIR names a locally built out/pc-image
instead of the releases.

  pc_image.py install <tree> [--stack DIR] [--module NAME]
  pc_image.py verify  <tree> [--stack DIR] [--module NAME]

install is idempotent: an image dir that already verifies is kept. Recompressed with
the daemon's own decoder (backup.c), the archive is one verified file and its
SHA256SUMS one verified line.

Exit status: 0 success, 1 a check failed, 2 the arguments are unusable.
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RELEASE_TAG = "pc-image"
ASSET = "pc-image.zip"
IMAGE_SUBDIR = "image"
SYSTEM_EXT = "/system_ext/pc-image"
ARCHIVE = "rootfs.tar.zst"
SUMS = "SHA256SUMS"
INDEX = "meta/1.0/index-system"
MANIFEST = "image-manifest.txt"
ZIP_NOTE = "pc-image.zip: sha256:"


class PcImageError(Exception):
    """The image releases or the tree cannot be used."""


def release(slug: str, token: str, opener=None) -> tuple[str, str]:
    """(url, sha256) of the pc-image.zip asset of the youngest release of slug."""
    opener = opener or urllib.request.urlopen
    url = "https://api.github.com/repos/" + slug + "/releases/latest"
    request = urllib.request.Request(url)
    if token:
        request.add_header("Authorization", "Bearer " + token)
    try:
        with opener(request, timeout=60) as answer:
            published = json.load(answer)
    except (OSError, ValueError) as error:
        raise PcImageError(f"{url}: {error}") from error
    assets = [a for a in published.get("assets", []) if a.get("name") == ASSET]
    if len(assets) != 1:
        raise PcImageError(
            f"{slug}: the latest pc-image release carries {len(assets)} {ASSET}"
        )
    digest = ""
    for line in (published.get("body") or "").splitlines():
        if line.startswith(ZIP_NOTE):
            digest = line[len(ZIP_NOTE) :].strip()
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise PcImageError(
            f"{slug}: the pc-image release body publishes no sha256 for {ASSET}"
        )
    return assets[0]["browser_download_url"], digest


def fetch(url: str, token: str, dest: Path, opener=None) -> None:
    """Downloads url into dest, renamed atomically when the whole body arrived."""
    opener = opener or urllib.request.urlopen
    request = urllib.request.Request(url)
    if token:
        request.add_header("Authorization", "Bearer " + token)
    tmp = dest.with_name(dest.name + ".part")
    try:
        with opener(request, timeout=900) as answer, open(tmp, "wb") as out:
            shutil.copyfileobj(answer, out)
    except OSError as error:
        tmp.unlink(missing_ok=True)
        raise PcImageError(f"{url}: {error}") from error
    os.replace(tmp, dest)


REPO_ENV_VARS = (
    "LINUX_ANDROID_REPOSITORY",  # the repository the runner already names for the stack
    "GITHUB_ACTION_REPOSITORY",  # the repository the action runs on
    "GITHUB_REPOSITORY",  # the caller of the workflow
)


def env_slug(value: str) -> str | None:
    """owner/name of the env value, plain or as the tail of any remote URL."""
    value = value.strip().rstrip("/").removesuffix(".git")
    owner, _, name = value.replace(":", "/").replace("@", "/").rpartition("/")
    if not owner:
        return None
    return f"{owner.rsplit('/', 1)[-1]}/{name}"


def slug_of(stack: Path) -> str:
    """owner/name of the stack checkout: its origin remote, or, when the
    checkout carries no .git (ROM run 52053113996: an artifact checkout is not
    a git repository), the repository the runner already names in the env."""
    if not (stack / ".git").exists():
        for name in REPO_ENV_VARS:
            slug = env_slug(os.environ.get(name, ""))
            if slug:
                return slug
        raise PcImageError(
            f"{stack}: not a git repository (no .git);"
            f" export one of {', '.join(REPO_ENV_VARS)} or restore .git"
        )
    remote = subprocess.run(
        ["git", "-C", str(stack), "remote", "get-url", "origin"],
        check=False,
        capture_output=True,
        text=True,
    )
    if remote.returncode != 0:
        for name in REPO_ENV_VARS:
            slug = env_slug(os.environ.get(name, ""))
            if slug:
                return slug
        raise PcImageError(
            f"{stack}: not a git repository ({remote.stderr.strip() or 'no origin remote'});"
            f" export one of {', '.join(REPO_ENV_VARS)} or restore .git"
        )
    found = re.search(
        r"github[.\w-]*[:/]([^/:]+?)/(\w[^/]*?)(?:\.git)?/?$", remote.stdout.strip()
    )
    if not found:
        raise PcImageError(f"{remote.stdout.strip()}: no GitHub owner/name")
    return found.group(1) + "/" + found.group(2)


def image_of(tree: Path, module: str) -> Path:
    """The module's image dir in the tree, with its parent made."""
    image = tree / "vendor" / "extra" / module / IMAGE_SUBDIR
    image.mkdir(parents=True, exist_ok=True)
    return image


def verify_image(image: Path) -> Path | None:
    """The archive when the dir verifies; None when the image was never placed."""
    serials = (
        sorted((image / "images").glob("*/*/*/*/*/" + ARCHIVE))
        if (image / "images").is_dir()
        else []
    )
    if not serials or not (image / INDEX).is_file():
        return None
    archive = serials[-1]
    got = hashlib.sha256(archive.read_bytes()).hexdigest()
    sums = archive.parent / SUMS
    if not re.fullmatch(
        got + r"  " + re.escape(ARCHIVE) + r"\n", sums.read_text(encoding="utf-8")
    ):
        raise PcImageError(f"{sums}: the sums line is not the archive's digest")
    if not (image / MANIFEST).is_file():
        raise PcImageError(f"{image / MANIFEST}: missing (the provenance of the image)")
    return archive


def place(image: Path, raw: Path) -> Path:
    """The published layout under raw, verified and recompressed into image."""
    index = raw / INDEX
    if not index.is_file():
        raise PcImageError(f"{raw}: no {INDEX} (the image server layout)")
    serials = (
        sorted((raw / "images").glob("*/*/*/*/*")) if (raw / "images").is_dir() else []
    )
    if len(serials) != 1:
        raise PcImageError(f"{raw}: one image dir expected, found {len(serials)}")
    serial = serials[0]
    sums_file = serial / SUMS
    if not sums_file.is_file():
        raise PcImageError(f"{sums_file}: no sums of the published archive")
    expected = re.search(
        r"([0-9a-f]{64})\s+" + re.escape("rootfs.tar.xz") + r"\s*$",
        sums_file.read_text(encoding="utf-8"),
    )
    if not expected:
        raise PcImageError(f"{sums_file}: no rootfs.tar.xz line")
    published = serial / "rootfs.tar.xz"
    if not published.is_file():
        raise PcImageError(f"{published}: the image carries no rootfs.tar.xz")
    got = hashlib.sha256(published.read_bytes()).hexdigest()
    if got != expected.group(1):
        raise PcImageError(f"{published}: digest {got[:12]}... does not match the sums")
    xz, zstd = shutil.which("xz"), shutil.which("zstd")
    if not xz or not zstd:
        raise PcImageError("xz and zstd are needed to recompress the published archive")
    # A serial carries ':' and PRODUCT_COPY_FILES splits on it: the placed folder
    # takes '-', and the index path (what pc-containerd follows) says so.
    published_dir = serial.relative_to(raw).as_posix()
    placed_dir = published_dir.replace(":", "-")
    archive = image / placed_dir / ARCHIVE
    archive.parent.mkdir(parents=True, exist_ok=True)
    # Streamed, so a 300 MiB image never sits in a buffer: xz decodes, zstd re-encodes in flight.
    failed = ""
    with open(archive, "wb") as out:
        xz_read = subprocess.Popen([xz, "-dcf", str(published)], stdout=subprocess.PIPE)
        if xz_read.stdout is None:
            raise PcImageError(f"{published}: no stream from {xz}")
        zstd_write = subprocess.Popen(
            [zstd, "-q"], stdin=xz_read.stdout, stdout=out, stderr=subprocess.PIPE
        )
        xz_read.stdout.close()
        zstd_err = (
            zstd_write.stderr.read().decode(errors="replace").strip()
            if zstd_write.stderr
            else ""
        )
        if zstd_write.wait() != 0 or xz_read.wait() != 0:
            failed = zstd_err or "the decoders failed"
    if failed:
        archive.unlink(missing_ok=True)
        raise PcImageError(f"{published}: the recompression failed: {failed}")
    (image / INDEX).parent.mkdir(parents=True, exist_ok=True)
    (image / INDEX).write_text(
        index.read_text(encoding="utf-8").replace(
            f";/{published_dir}/", f";/{placed_dir}/"
        ),
        encoding="utf-8",
    )
    if (serial / MANIFEST).is_file():
        shutil.copyfile(serial / MANIFEST, image / MANIFEST)
    elif not (image / MANIFEST).is_file():
        shutil.copyfile(raw / MANIFEST, image / MANIFEST)
    return archive


def installed_paths(image: Path) -> list[str]:
    """The product-out paths of the placed image: the copy products of image.mk."""
    archive = verify_image(image)
    if archive is None:
        raise PcImageError(
            f"{image}: no {ARCHIVE} placed (run integrate.py apply again)"
        )
    rel = archive.relative_to(image).as_posix()
    return [
        "system_ext/pc-image/" + path
        for path in (INDEX, rel, rel.rsplit("/", 1)[0] + "/" + SUMS, MANIFEST)
    ]


def write_sums(archive: Path) -> str:
    """The sums of the recompressed archive, the one line the daemon verifies."""
    text = hashlib.sha256(archive.read_bytes()).hexdigest() + "  " + ARCHIVE + "\n"
    (archive.parent / SUMS).write_text(text, encoding="utf-8")
    return text


def install(tree: Path, stack: str, module: str) -> None:
    """The image of the youngest release (or PC_IMAGE_LOCAL_DIR) into vendor/extra."""
    image = image_of(tree, module)
    kept = verify_image(image)
    if kept:
        if not (image / "image.mk").is_file():
            image_mk(image, kept)
        print(f"pc-image: {image} already carries a verified image, kept")
        return
    unpack = image / ".unpack"
    shutil.rmtree(unpack, ignore_errors=True)
    local = os.environ.get("PC_IMAGE_LOCAL_DIR", "")
    if local:
        if not Path(local).is_dir():
            raise PcImageError(f"{local}: PC_IMAGE_LOCAL_DIR is no image dir")
        shutil.copytree(local, unpack, dirs_exist_ok=True)
    else:
        slug = slug_of(Path(stack))
        url, digest = release(slug, os.environ.get("GITHUB_TOKEN", ""))
        print(f"pc-image: resolving {slug} {RELEASE_TAG} {url}")
        payload = image.parent / (ASSET + ".part")
        fetch(url, os.environ.get("GITHUB_TOKEN", ""), image.parent / ASSET)
        payload.unlink(missing_ok=True)
        got = hashlib.sha256((image.parent / ASSET).read_bytes()).hexdigest()
        if got != digest:
            (image.parent / ASSET).unlink(missing_ok=True)
            raise PcImageError(
                f"{ASSET}: digest {got[:12]}... does not match the released {digest[:12]}..."
            )
        with zipfile.ZipFile(image.parent / ASSET) as pack:
            pack.extractall(unpack)
        (image.parent / ASSET).unlink(missing_ok=True)
    try:
        archive = place(image, unpack)
    finally:
        shutil.rmtree(unpack, ignore_errors=True)
    sums = write_sums(archive)
    image_mk(image, archive)
    print(f"pc-image: {archive} placed with sums {sums.strip()[:19]}...")


def image_mk(image: Path, archive: Path) -> str:
    """The product copy lines of the resolved serial: generated, never by hand."""
    rel = archive.relative_to(image)
    entries = [
        (INDEX, INDEX),
        (rel.as_posix(), rel.as_posix()),
        (rel.parent.as_posix() + "/" + SUMS, rel.parent.as_posix() + "/" + SUMS),
        (MANIFEST, MANIFEST),
    ]
    lines = [
        "# Generated by tools/pc_image.py from the resolved image; run the supply instead of editing.",
        "PRODUCT_COPY_FILES += \\",
    ]
    lines += [
        f"    vendor/extra/pc-image/image/{src}:$(TARGET_COPY_OUT_SYSTEM_EXT)/pc-image/{dst} \\"
        for src, dst in entries
    ]
    text = "\n".join(lines).rstrip(" \\")
    (image / "image.mk").write_text(text + "\n", encoding="utf-8")
    return text + "\n"


def verify(tree: Path, module: str) -> None:
    """The placed image of the tree verifies against its sums."""
    image = image_of(tree, module)
    archive = verify_image(image)
    if archive is None:
        raise PcImageError(
            f"{image}: no {ARCHIVE} placed (run integrate.py apply again)"
        )
    mk = image / "image.mk"
    if "vendor/extra/pc-image/image/" + archive.relative_to(
        image
    ).as_posix() not in mk.read_text(encoding="utf-8"):
        raise PcImageError(f"{mk}: the copy lines do not cite the archive")
    print(f"pc-image: {archive} verifies against its sums")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("install", "verify"):
        sub = commands.add_parser(name)
        sub.add_argument("tree")
        sub.add_argument("--stack", default=str(ROOT))
        sub.add_argument("--module", default="pc-image")
    args = parser.parse_args(argv)
    try:
        if args.command == "install":
            install(Path(args.tree), args.stack, args.module)
        else:
            verify(Path(args.tree), args.module)
    except PcImageError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
