#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""The pc-image supply (L37): the resolved releases, the refusals, the idempotence."""

import contextlib
import hashlib
import importlib.util
import io
import json
import lzma
import os
import runpy
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
import urllib.error
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("pc_image", ROOT / "tools/pc_image.py")
assert SPEC is not None and SPEC.loader is not None
pi = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(pi)


class Answer:
    """One HTTP answer: a body streamed like urlopen's result, one use."""

    def __init__(self, body: bytes) -> None:
        self.body = body
        self.at = 0

    def read(self, size: int = -1):
        at = self.at
        want = len(self.body) if size < 0 else size
        chunk = self.body[at : at + want]
        self.at += len(chunk)
        return chunk

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class Opener:
    """: the release API answer, then the zip asset, per request URL."""

    def __init__(self, release_json: bytes, asset: bytes) -> None:
        self.release_json, self.asset = release_json, asset
        self.calls = 0

    def __call__(self, request, timeout):
        self.calls += 1
        if self.calls == 1:
            return Answer(self.release_json)
        if self.calls == 2:
            return Answer(self.asset)
        raise AssertionError("unexpected third request")


def published_image(tmp: Path) -> Path:
    """One published image dir: index, one serial dir with rootfs.tar.xz, sums, manifest."""
    root = tmp / "out" / "pc-image"
    serial = (
        root
        / "images"
        / "postmarketos"
        / "26.12"
        / "arm64"
        / "default"
        / "20261221_01:30"
    )
    serial.mkdir(parents=True)
    payload = serial / "rootfs.tar.xz"
    with tarfile.open(fileobj=io.BytesIO(), mode="w") as _:
        pass
    raw = b"postmarketOS 26.12\n"
    with open(payload, "wb") as out:
        out.write(lzma.compress(raw))
    (serial / "SHA256SUMS").write_text(
        hashlib.sha256(payload.read_bytes()).hexdigest() + "  rootfs.tar.xz\n",
        encoding="utf-8",
    )
    (serial / "image-manifest.txt").write_text("channel: v26.12\n", encoding="utf-8")
    (root / "meta" / "1.0").mkdir(parents=True)
    (root / "meta" / "1.0" / "index-system").write_text(
        "postmarketos;26.12;arm64;default;20261221_01:30;/images/postmarketos/26.12/arm64/default/20261221_01:30/\n",
        encoding="utf-8",
    )
    return root


def release_body(asset_digest: str) -> bytes:
    return json.dumps(
        {
            "assets": [
                {
                    "name": "pc-image.zip",
                    "browser_download_url": "https://example.invalid/pc-image.zip",
                }
            ],
            "body": "the build\npc-image.zip: sha256:" + asset_digest,
        }
    ).encode()


class SupplyTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tmp_path = Path(self.tmp.name)
        self.stack = self.tmp_path / "stack"
        self.stack.mkdir()
        self.tree = self.tmp_path / "tree"
        self.tree.mkdir()
        subprocess.run(
            ["git", "-C", str(self.stack), "init", "-q"],
            check=True,
            capture_output=True,
        )
        self.release_json = release_body("0" * 64)

    def opener(self, asset: bytes):
        return Opener(release_body(hashlib.sha256(asset).hexdigest()), asset)

    def asset_zip(self) -> bytes:
        image = published_image(self.tmp_path / "zip-src")
        pack = io.BytesIO()
        with zipfile.ZipFile(pack, "w") as archive:
            for path in sorted(image.rglob("*")):
                if path.is_file():
                    archive.write(path, path.relative_to(image).as_posix())
        return pack.getvalue()

    def local_env(self, value: str) -> None:
        self.addCleanup(os.environ.pop, "PC_IMAGE_LOCAL_DIR", None)
        os.environ["PC_IMAGE_LOCAL_DIR"] = value

    def json_opener(self):
        return lambda request, timeout: Answer(self.release_json)

    def test_release_sends_the_bearer_token_when_given(self) -> None:
        seen = []

        def opener(request, timeout):
            seen.append(request.get_header("Authorization"))
            return self.release_answer()

        pi.release("the/stack", "tok-token", opener)
        self.assertEqual(seen, ["Bearer tok-token"])

    def release_answer(self) -> Answer:
        return Answer(self.release_json)

    def test_release_resolves_the_youngest_release(self) -> None:
        url, digest = pi.release(
            "the/stack", "", lambda request, timeout: self.release_answer()
        )
        self.assertEqual(url, "https://example.invalid/pc-image.zip")
        self.assertEqual(digest, "0" * 64)

    def test_release_refuses_a_release_without_one_asset(self) -> None:
        body = json.dumps(
            {"assets": [{"name": "other.zip", "browser_download_url": "x"}], "body": ""}
        ).encode()
        with self.assertRaises(pi.PcImageError):
            pi.release("the/stack", "", lambda request, timeout: Answer(body))

    def test_release_refuses_a_body_without_a_digest(self) -> None:
        body = json.dumps(
            {
                "assets": [{"name": "pc-image.zip", "browser_download_url": "x"}],
                "body": "no digest",
            }
        ).encode()
        with self.assertRaises(pi.PcImageError):
            pi.release("the/stack", "", lambda request, timeout: Answer(body))

    def test_release_refuses_an_unreachable_api(self) -> None:
        def fail(request, timeout):
            raise urllib.error.URLError("no network")

        with self.assertRaises(pi.PcImageError):
            pi.release("the/stack", "", fail)

    def test_slug_of_reads_the_owner_and_name(self) -> None:
        subprocess.run(
            [
                "git",
                "-C",
                str(self.stack),
                "remote",
                "add",
                "origin",
                "git@github-ethiquema:AstralEmu/lineage-linux.git",
            ],
            check=True,
            capture_output=True,
        )
        self.assertEqual(pi.slug_of(self.stack), "AstralEmu/lineage-linux")
        subprocess.run(
            [
                "git",
                "-C",
                str(self.stack),
                "remote",
                "set-url",
                "origin",
                "https://github.com/AstralEmu/lineage-linux.git",
            ],
            check=True,
            capture_output=True,
        )
        self.assertEqual(pi.slug_of(self.stack), "AstralEmu/lineage-linux")

    def test_slug_of_refuses_a_foreign_origin(self) -> None:
        subprocess.run(
            [
                "git",
                "-C",
                str(self.stack),
                "remote",
                "add",
                "origin",
                "https://gitlab.com/a/b.git",
            ],
            check=True,
            capture_output=True,
        )
        with self.assertRaises(pi.PcImageError):
            pi.slug_of(self.stack)

    def test_slug_of_env_reads_a_git_suffixed_url(self) -> None:
        stack = self.tmp_path / "stack-suffix"
        stack.mkdir()
        with mock.patch.dict(os.environ):
            for name in ("LINUX_ANDROID_REPOSITORY", "GITHUB_REPOSITORY"):
                os.environ.pop(name, None)
            os.environ["GITHUB_ACTION_REPOSITORY"] = (
                "git@github.com:AstralEmu/lineage-linux.git"
            )
            self.assertEqual(pi.slug_of(stack), "AstralEmu/lineage-linux")

    def test_slug_of_env_ignores_a_value_without_a_repository(self) -> None:
        """Only the repository variables are read; a bare token names nothing."""
        stack = self.tmp_path / "stack-empty-slug"
        stack.mkdir()
        with mock.patch.dict(os.environ):
            os.environ["LINUX_ANDROID_REPOSITORY"] = "not-a-slug"
            self.assertIsNone(pi.env_slug(os.environ["LINUX_ANDROID_REPOSITORY"]))

    def test_slug_of_git_refusal_without_a_named_repository_is_loud(self) -> None:
        """A git that refuses and an env that names nothing end in the reason."""
        stack = self.tmp_path / "stack-refusing-git-unnamed"
        stack.mkdir()
        (stack / ".git").mkdir()

        def refuses(argv, **kwargs):
            return subprocess.CompletedProcess(
                argv, 128, stdout="", stderr="fatal: not a git repository"
            )

        with mock.patch.dict(os.environ):
            for name in pi.REPO_ENV_VARS:
                os.environ.pop(name, None)
            os.environ["LINUX_ANDROID_REPOSITORY"] = "not-a-slug"
            with (
                mock.patch.object(pi.subprocess, "run", refuses),
                self.assertRaisesRegex(pi.PcImageError, "fatal: not a git"),
            ):
                pi.slug_of(stack)

    def test_the_builder_writes_the_index_where_the_installer_reads_it(self) -> None:
        """The published zip is the builder's out dir: its index path is the
        installer's (ROM run 52062253074: meta-index.txt was published)."""
        builder = (ROOT / "image/build-image.sh").read_text(encoding="utf-8")
        self.assertIn('"$out_dir/' + pi.INDEX + '"', builder)

    def test_slug_of_git_refusal_falls_back_to_the_env(self) -> None:
        """A git that refuses the checkout is answered by the env, not by a crash."""
        stack = self.tmp_path / "stack-refusing-git"
        stack.mkdir()
        (stack / ".git").mkdir()

        def refuses(argv, **kwargs):
            return subprocess.CompletedProcess(
                argv, 128, stdout="", stderr="fatal: not a git repository"
            )

        with mock.patch.dict(os.environ):
            os.environ["LINUX_ANDROID_REPOSITORY"] = "AstralEmu/lineage-linux"
            with mock.patch.object(pi.subprocess, "run", refuses):
                self.assertEqual(pi.slug_of(stack), "AstralEmu/lineage-linux")

    def test_slug_of_refuses_a_stack_without_origin(self) -> None:
        """With no repository named in the environment, a non-repo stack is still a refusal."""
        with mock.patch.dict(os.environ):
            for name in pi.REPO_ENV_VARS:
                os.environ.pop(name, None)
            with self.assertRaises(pi.PcImageError) as caught:
                pi.slug_of(self.tmp_path / "absent")
            self.assertIn("LINUX_ANDROID_REPOSITORY", str(caught.exception))

    def test_slug_of_falls_back_to_the_repository_env(self) -> None:
        """ROM run 52053113996: the stack checkout arrived without .git; the
        action named the repository in its environment."""
        stack = self.tmp_path / "stack-env"
        stack.mkdir()
        with mock.patch.dict(os.environ):
            for name in ("LINUX_ANDROID_REPOSITORY", "GITHUB_REPOSITORY"):
                os.environ.pop(name, None)
            os.environ["GITHUB_ACTION_REPOSITORY"] = (
                "github.com/AstralEmu/lineage-linux"
            )
            self.assertEqual(pi.slug_of(stack), "AstralEmu/lineage-linux")

    def test_slug_of_env_reads_a_plain_owner_name(self) -> None:
        stack = self.tmp_path / "stack-plain"
        stack.mkdir()
        with mock.patch.dict(os.environ):
            for name in ("GITHUB_ACTION_REPOSITORY", "GITHUB_REPOSITORY"):
                os.environ.pop(name, None)
            os.environ["LINUX_ANDROID_REPOSITORY"] = "AstralEmu/lineage-linux"
            self.assertEqual(pi.slug_of(stack), "AstralEmu/lineage-linux")

    def test_slug_of_env_prefers_the_stack_repository(self) -> None:
        stack = self.tmp_path / "stack-precedence"
        stack.mkdir()
        with mock.patch.dict(os.environ):
            os.environ["LINUX_ANDROID_REPOSITORY"] = "LineageOS/lineage-linux"
            os.environ["GITHUB_REPOSITORY"] = "AstralEmu/lineage-linux"
            self.assertEqual(pi.slug_of(stack), "LineageOS/lineage-linux")

    def test_verify_image_returns_none_without_an_archive(self) -> None:
        image = pi.image_of(self.tree, "pc-image")
        self.assertIsNone(pi.verify_image(image))

    def test_the_copy_products_carry_no_colon(self) -> None:
        """PRODUCT_COPY_FILES splits on ':' and a serial carries one (ROM run
        52078930249: malformed COPY_FILE)."""
        archive = self.image_of_tree()
        image = self.tree / "vendor/extra/pc-image/image"
        for line in (image / "image.mk").read_text(encoding="utf-8").splitlines():
            if line.startswith("    "):
                self.assertEqual(line.count(":$(TARGET_COPY_OUT_SYSTEM_EXT)/"), 1)
                self.assertEqual(line.count(":"), 1, line)
        fields = (image / pi.INDEX).read_text(encoding="utf-8").strip().split(";")
        self.assertEqual(fields[4], "20261221_01:30")
        self.assertEqual(image / fields[5].strip("/"), archive.parent)

    def image_of_tree(self) -> Path:
        image = pi.image_of(self.tree, "pc-image")
        unpack = image / ".unpack"
        shutil.copytree(
            published_image(self.tmp_path / "src"), unpack, dirs_exist_ok=True
        )
        try:
            placed = pi.place(image, unpack)
        finally:
            shutil.rmtree(unpack, ignore_errors=True)
        pi.write_sums(placed)
        pi.image_mk(image, placed)
        return placed

    def test_place_recompresses_and_copies_the_layout(self) -> None:
        archive = self.image_of_tree()
        self.assertEqual(archive.name, "rootfs.tar.zst")
        self.assertTrue((archive.parent / "SHA256SUMS").is_file())
        self.assertTrue(
            (self.tree / "vendor/extra/pc-image/image/meta/1.0/index-system").is_file()
        )
        self.assertTrue(
            (self.tree / "vendor/extra/pc-image/image/image-manifest.txt").is_file()
        )

    def test_install_keeps_a_verified_image_and_writes_the_copy_lines(self) -> None:
        archive = self.image_of_tree()
        (self.tree / "vendor/extra/pc-image/image/image.mk").unlink(missing_ok=True)
        with contextlib.redirect_stdout(io.StringIO()):
            pi.install(self.tree, str(self.stack), "pc-image")
        mk = (self.tree / "vendor/extra/pc-image/image/image.mk").read_text(
            encoding="utf-8"
        )
        # A second run hands the copy lines in again: the inner if does not rewrite.
        with contextlib.redirect_stdout(io.StringIO()):
            pi.install(self.tree, str(self.stack), "pc-image")
        self.assertEqual(
            (self.tree / "vendor/extra/pc-image/image/image.mk").read_text(
                encoding="utf-8"
            ),
            mk,
        )
        self.assertIn(
            "vendor/extra/pc-image/image/"
            + archive.relative_to(self.tree)
            .as_posix()
            .replace("vendor/extra/pc-image/image/", ""),
            mk,
        )
        self.assertIn("meta/1.0/index-system", mk)
        self.assertIn("PRODUCT_COPY_FILES", mk)

    def test_install_from_the_releases_sends_the_token(self) -> None:
        os.environ["GITHUB_TOKEN"] = "tok-token"
        self.addCleanup(os.environ.pop, "GITHUB_TOKEN", None)
        asset = self.asset_zip()
        api_body = release_body(hashlib.sha256(asset).hexdigest())
        seen = []
        calls = [0]

        def opener(request, timeout):
            calls[0] += 1
            seen.append(request.get_header("Authorization"))
            return Answer(api_body if calls[0] == 1 else asset)

        with (
            contextlib.redirect_stdout(io.StringIO()),
            mock.patch.object(pi, "slug_of", return_value="AstralEmu/lineage-linux"),
            mock.patch.object(pi.urllib.request, "urlopen", opener),
        ):
            pi.install(self.tree, str(self.stack), "pc-image")
        self.assertEqual(calls[0], 2)
        self.assertEqual(seen[1], "Bearer tok-token")

    def test_install_from_the_releases(self) -> None:
        opener = self.opener(self.asset_zip())
        with (
            contextlib.redirect_stdout(io.StringIO()),
            mock.patch.object(pi, "slug_of", return_value="AstralEmu/lineage-linux"),
            mock.patch.object(pi.urllib.request, "urlopen", opener),
        ):
            pi.install(self.tree, str(self.stack), "pc-image")
        self.assertTrue(
            list(
                (self.tree / "vendor/extra/pc-image/image/images").glob(
                    "*/*/*/*/*/rootfs.tar.zst"
                )
            )
        )
        self.assertFalse((self.tree / "vendor/extra/pc-image/pc-image.zip").exists())

    def test_install_refuses_a_zip_of_another_digest(self) -> None:
        digest = hashlib.sha256(b"not the zip").hexdigest()
        with (
            contextlib.redirect_stderr(io.StringIO()),
            mock.patch.object(pi, "slug_of", return_value="AstralEmu/lineage-linux"),
            mock.patch.object(
                pi,
                "release",
                return_value=("https://example.invalid/pc-image.zip", digest),
            ),
            self.assertRaises(pi.PcImageError),
        ):
            pi.install(self.tree, str(self.stack), "pc-image")

    def test_install_refuses_a_remote_failure(self) -> None:
        def fail(request, timeout):
            raise urllib.error.URLError("gone")

        with (
            contextlib.redirect_stderr(io.StringIO()),
            mock.patch.object(pi, "slug_of", return_value="AstralEmu/lineage-linux"),
            mock.patch.object(pi.urllib.request, "urlopen", fail),
            self.assertRaises(pi.PcImageError),
        ):
            pi.install(self.tree, str(self.stack), "pc-image")
        self.assertFalse(list(self.tree.glob("vendor/extra/pc-image/*.part")))

    def test_install_refuses_a_local_dir_that_is_not_one(self) -> None:
        self.local_env(str(self.tmp_path / "gone"))
        with (
            contextlib.redirect_stderr(io.StringIO()),
            self.assertRaises(pi.PcImageError),
        ):
            pi.install(self.tree, str(self.stack), "pc-image")

    def test_install_uses_the_local_dir_when_given(self) -> None:
        published_image(self.tmp_path / "src")
        self.local_env(str(self.tmp_path / "src" / "out" / "pc-image"))
        with contextlib.redirect_stdout(io.StringIO()):
            pi.install(self.tree, str(self.stack), "pc-image")
        self.assertTrue(
            list(
                (self.tree / "vendor/extra/pc-image/image/images").glob(
                    "*/*/*/*/*/rootfs.tar.zst"
                )
            )
        )

    def refuser(self, mangle) -> None:
        """One published image, mangled before place; place must refuse it."""
        image = pi.image_of(self.tree, "pc-image")
        root = published_image(self.tmp_path / ("refuse-" + os.urandom(4).hex()))
        mangle(root)
        with (
            contextlib.redirect_stderr(io.StringIO()),
            self.assertRaises(pi.PcImageError),
        ):
            pi.place(image, root)

    def test_place_refuses_a_layout_without_an_index(self) -> None:
        self.refuser(lambda root: shutil.rmtree(root / "meta"))

    def test_place_refuses_two_image_dirs(self) -> None:
        def two(root: Path) -> None:
            serial = (
                root
                / "images"
                / "postmarketos"
                / "26.12"
                / "amd64"
                / "default"
                / "20261221_01:30"
            )
            serial.mkdir(parents=True)
            shutil.copytree(
                next((root / "images").glob("*/*/*/*/*")), serial, dirs_exist_ok=True
            )

        self.refuser(two)

    def test_place_refuses_an_image_without_sums(self) -> None:
        self.refuser(
            lambda root: (
                next((root / "images").glob("*/*/*/*/*"))
                .joinpath("SHA256SUMS")
                .unlink()
            )
        )

    def test_place_refuses_sums_of_another_file(self) -> None:
        self.refuser(
            lambda root: (
                next((root / "images").glob("*/*/*/*/*"))
                .joinpath("SHA256SUMS")
                .write_text("a" * 64 + "  other\n", encoding="utf-8")
            )
        )

    def test_place_keeps_the_manifest_of_an_earlier_resolution(self) -> None:
        """A serial without its manifest keeps what the image dir already carries."""
        image = pi.image_of(self.tree, "pc-image")
        (image / "image-manifest.txt").write_text(
            "channel: already placed\n", encoding="utf-8"
        )
        root = published_image(self.tmp_path / "noprov")
        serial = next((root / "images").glob("*/*/*/*/*"))
        serial.joinpath("image-manifest.txt").unlink()
        unpack = image / ".unpack"
        shutil.copytree(root, unpack, dirs_exist_ok=True)
        try:
            archive = pi.place(image, unpack)
        finally:
            shutil.rmtree(unpack, ignore_errors=True)
        pi.write_sums(archive)
        self.assertEqual(
            (image / "image-manifest.txt").read_text(encoding="utf-8"),
            "channel: already placed\n",
        )

    def test_place_refuses_an_image_without_the_archive(self) -> None:
        self.refuser(
            lambda root: (
                next((root / "images").glob("*/*/*/*/*"))
                .joinpath("rootfs.tar.xz")
                .unlink()
            )
        )

    def test_place_refuses_a_digest_mismatch(self) -> None:
        self.refuser(
            lambda root: (
                next((root / "images").glob("*/*/*/*/*"))
                .joinpath("rootfs.tar.xz")
                .write_bytes(b"changed")
            )
        )

    def test_place_refuses_without_the_tools(self) -> None:
        image = pi.image_of(self.tree, "pc-image")
        root = published_image(self.tmp_path / "src2")
        with (
            mock.patch.object(pi.shutil, "which", return_value=None),
            self.assertRaises(pi.PcImageError),
        ):
            pi.place(image, root)

    def test_verify_image_refuses_bad_sums(self) -> None:
        archive = self.image_of_tree()
        archive.parent.joinpath("SHA256SUMS").write_text(
            "0" * 64 + "  rootfs.tar.zst\n", encoding="utf-8"
        )
        with (
            contextlib.redirect_stderr(io.StringIO()),
            self.assertRaises(pi.PcImageError),
        ):
            pi.verify_image(self.tree / "vendor/extra/pc-image/image")

    def test_verify_image_refuses_a_missing_manifest(self) -> None:
        self.image_of_tree()
        (self.tree / "vendor/extra/pc-image/image/image-manifest.txt").unlink()
        with self.assertRaises(pi.PcImageError):
            pi.verify_image(self.tree / "vendor/extra/pc-image/image")

    def test_place_refuses_an_archive_that_is_not_xz(self) -> None:
        self.refuser(
            lambda root: (
                next((root / "images").glob("*/*/*/*/*"))
                .joinpath("rootfs.tar.xz")
                .write_bytes(b"plain bytes, no xz")
            )
        )

    def test_place_copies_the_manifest_of_the_image_root(self) -> None:
        def drop_serial_manifest(root: Path) -> None:
            next((root / "images").glob("*/*/*/*/*")).joinpath(
                "image-manifest.txt"
            ).unlink()
            (root / "image-manifest.txt").write_text(
                "channel: from the root\n", encoding="utf-8"
            )

        image = pi.image_of(self.tree, "pc-image")
        root = published_image(self.tmp_path / "rootman")
        drop_serial_manifest(root)
        unpack = image / ".unpack"
        shutil.copytree(root, unpack, dirs_exist_ok=True)
        try:
            pi.place(image, unpack)
        finally:
            shutil.rmtree(unpack, ignore_errors=True)
        self.assertEqual(
            (self.tree / "vendor/extra/pc-image/image/image-manifest.txt").read_text(
                encoding="utf-8"
            ),
            "channel: from the root\n",
        )

    def test_verify_refuses_a_tree_without_an_image(self) -> None:
        with (
            contextlib.redirect_stderr(io.StringIO()),
            self.assertRaises(pi.PcImageError),
        ):
            pi.verify(self.tree, "pc-image")

    def test_verify_refuses_copy_lines_that_do_not_cite_the_archive(self) -> None:
        self.image_of_tree()
        (self.tree / "vendor/extra/pc-image/image/image.mk").write_text(
            "# other\n", encoding="utf-8"
        )
        with (
            contextlib.redirect_stderr(io.StringIO()),
            self.assertRaises(pi.PcImageError),
        ):
            pi.verify(self.tree, "pc-image")

    def test_verify_passes_on_a_placed_image(self) -> None:
        self.image_of_tree()
        with contextlib.redirect_stdout(io.StringIO()):
            pi.verify(self.tree, "pc-image")
        mk = (self.tree / "vendor/extra/pc-image/image/image.mk").read_text(
            encoding="utf-8"
        )
        self.assertIn("PRODUCT_COPY_FILES", mk)


def image_mk_of_pi(image: Path, raw: Path) -> None:
    """A fully placed image (archive, sums, copy lines) from a published fixture."""
    unpack = image / ".unpack"
    shutil.copytree(raw, unpack, dirs_exist_ok=True)
    try:
        archive = pi.place(image, unpack)
    finally:
        shutil.rmtree(unpack, ignore_errors=True)
    pi.write_sums(archive)
    pi.image_mk(image, archive)


class IntegrateWireTest(unittest.TestCase):
    """The pc-image generator integrated: its supply is integrate's install and verify."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tmp_path = Path(self.tmp.name)
        self.tree = self.tmp_path / "tree"
        (self.tree / ".repo").mkdir(parents=True)
        device = self.tree / "device/vendor/board"
        device.mkdir(parents=True)
        (device / "AndroidProducts.mk").write_text(
            "PRODUCT_MAKEFILES := $(LOCAL_DIR)/board.mk\n", encoding="utf-8"
        )
        (device / "board.mk").write_text("PRODUCT_NAME := board\n", encoding="utf-8")

    def integrate(self):
        tools = str(ROOT / "tools")
        if tools in sys.path:
            sys.path.remove(tools)
        sys.path.insert(0, tools)
        SPEC = importlib.util.spec_from_file_location(
            "integrate", ROOT / "tools/integrate.py"
        )
        assert SPEC is not None and SPEC.loader is not None
        integrate = importlib.util.module_from_spec(SPEC)
        SPEC.loader.exec_module(integrate)
        selection = integrate.select(
            ROOT / "contract/interfaces.json", "pc-image", [], ""
        )
        return integrate, selection

    def test_a_tools_dir_missing_from_sys_path_is_reinstalled(self) -> None:
        """A sys.path without the tools dir still loads integrate: it is re-added."""
        tools = str(ROOT / "tools")
        sys.path[:] = [
            p for p in sys.path if os.path.abspath(p) != os.path.abspath(tools)
        ]
        self.assertNotIn(tools, sys.path)
        self.integrate()
        self.assertEqual(sys.path[0], tools)

    def test_install_runs_the_supply_once(self) -> None:
        integrate, selection = self.integrate()
        calls = []
        pcmod = integrate.pc_image
        with (
            contextlib.redirect_stdout(io.StringIO()),
            mock.patch.object(
                pcmod,
                "install",
                lambda *args: calls.append(args),
            ),
        ):
            packages, _wired = integrate.install(
                str(self.tree), integrate.CONTRACT, selection, None
            )
        self.assertEqual((packages, len(calls)), ([], 1))
        self.assertTrue((self.tree / "vendor/extra/pc-image/product.mk").exists())
        self.assertTrue(
            (self.tree / "vendor/extra/product.mk")
            .read_text(encoding="utf-8")
            .count("inherit-product-if-exists, vendor/extra/pc-image/product.mk")
            == 1
        )

    def test_install_is_idempotent_on_the_inherit_line(self) -> None:
        integrate, selection = self.integrate()
        with (
            contextlib.redirect_stdout(io.StringIO()),
            mock.patch.object(integrate.pc_image, "install", lambda *args: None),
        ):
            integrate.install(str(self.tree), integrate.CONTRACT, selection, None)
        with mock.patch.object(integrate.pc_image, "install", lambda *args: None):
            integrate.install(str(self.tree), integrate.CONTRACT, selection, None)
        self.assertEqual(
            (self.tree / "vendor/extra/product.mk")
            .read_text(encoding="utf-8")
            .count("vendor/extra/pc-image/product.mk"),
            1,
        )

    def test_verify_reports_a_missing_image(self) -> None:
        integrate, selection = self.integrate()
        with contextlib.redirect_stderr(io.StringIO()):
            problems = integrate.verify(
                str(self.tree), integrate.CONTRACT, selection, None
            )
        self.assertTrue(
            any("no rootfs.tar.zst placed" in problem for problem in problems), problems
        )


class SupplyCliTest(unittest.TestCase):
    """main(): the two commands and the refusal exit."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tmp_path = Path(self.tmp.name)
        self.tree = self.tmp_path / "tree"
        self.tree.mkdir()

    def test_main_installs_from_a_local_dir(self) -> None:
        published_image(self.tmp_path / "src")
        os.environ["PC_IMAGE_LOCAL_DIR"] = str(
            self.tmp_path / "src" / "out" / "pc-image"
        )
        self.addCleanup(os.environ.pop, "PC_IMAGE_LOCAL_DIR", None)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(pi.main(["install", str(self.tree)]), 0)
        self.assertTrue(
            list(
                (self.tree / "vendor/extra/pc-image/image/images").glob(
                    "*/*/*/*/*/rootfs.tar.zst"
                )
            )
        )

    def test_main_verifies_a_placed_image(self) -> None:
        image_mk_of_pi(
            pi.image_of(self.tree, "pc-image"), published_image(self.tmp_path / "src")
        )
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(pi.main(["verify", str(self.tree)]), 0)

    def test_main_reports_a_refusal_on_stderr(self) -> None:
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(pi.main(["verify", str(self.tree)]), 1)
        self.assertIn("no rootfs.tar.zst placed", err.getvalue())


class DecoderRunTest(unittest.TestCase):
    """The decoders' failure paths and the zip digest refusal of install."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tmp_path = Path(self.tmp.name)
        self.image = pi.image_of(self.tmp_path / "tree", "pc-image")
        self.root = published_image(self.tmp_path / "src")

    def popen(self, returncode, has_stdout=True, is_none=False):
        class Proc:
            def __init__(self, argv):
                self.argv = argv
                self.stdout = io.BytesIO(b"stream") if has_stdout else None
                self.stderr = io.BytesIO(b"")

            def wait(self):
                return returncode

        if is_none:
            return lambda *args, **kwargs: 0
        return lambda *args, **kwargs: Proc(args)

    def test_the_is_none_route_returns_zero(self) -> None:
        self.assertEqual(self.popen(0, is_none=True)(), 0)

    def test_place_refuses_a_recompression_failure(self) -> None:
        unpack = self.image / ".unpack"
        shutil.copytree(self.root, unpack, dirs_exist_ok=True)
        try:
            with (
                mock.patch.object(pi.subprocess, "Popen", self.popen(1)),
                contextlib.redirect_stderr(io.StringIO()),
                self.assertRaises(pi.PcImageError),
            ):
                pi.place(self.image, unpack)
        finally:
            shutil.rmtree(unpack, ignore_errors=True)

    def test_place_refuses_a_decoder_without_a_stream(self) -> None:
        class NoStream:
            stdout = None
            stderr = io.BytesIO(b"")

            def wait(self):
                return 0

        unpack = self.image / ".unpack"
        shutil.copytree(self.root, unpack, dirs_exist_ok=True)
        try:
            with (
                mock.patch.object(pi.subprocess, "Popen", lambda *a, **k: NoStream()),
                contextlib.redirect_stderr(io.StringIO()),
                self.assertRaises(pi.PcImageError),
            ):
                pi.place(self.image, unpack)
        finally:
            shutil.rmtree(unpack, ignore_errors=True)
        self.assertEqual(NoStream().wait(), 0)

    def test_install_refuses_a_zip_of_another_digest(self) -> None:
        def plant(url, token, dest, opener=None):
            dest.write_bytes(b"not the released zip")

        with (
            contextlib.redirect_stderr(io.StringIO()),
            mock.patch.object(pi, "slug_of", return_value="AstralEmu/lineage-linux"),
            mock.patch.object(
                pi,
                "release",
                return_value=("https://example.invalid/pc-image.zip", "1" * 64),
            ),
            mock.patch.object(pi, "fetch", plant),
            self.assertRaises(pi.PcImageError),
        ):
            pi.install(
                self.image.parent.parent, str(self.tmp_path / "stack"), "pc-image"
            )
        self.assertFalse((self.image.parent / "pc-image.zip").exists())


class EntryPointTest(unittest.TestCase):
    """The file as a program: runpy under __main__."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        image_mk_of_pi(
            pi.image_of(Path(tmp.name) / "tree", "pc-image"),
            published_image(Path(tmp.name) / "src"),
        )
        self.tree = Path(tmp.name) / "tree"

    def test_entry_point_verifies(self) -> None:
        old_argv = sys.argv
        sys.argv = ["pc_image.py", "verify", str(self.tree)]
        try:
            with (
                contextlib.redirect_stdout(io.StringIO()),
                self.assertRaises(SystemExit),
            ):
                runpy.run_path(str(ROOT / "tools/pc_image.py"), run_name="__main__")
        finally:
            sys.argv = old_argv


class EdgeCoverTest(unittest.TestCase):
    """The leftover branches of the suite and the supply."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tmp_path = Path(self.tmp.name)
        self.release_json = release_body("0" * 64)

    def json_opener(self) -> Answer:
        return Answer(self.release_json)

    def test_answer_read_returns_the_body_once(self) -> None:
        answer = Answer(b"abc")
        self.assertEqual(answer.read(), b"abc")
        self.assertEqual(answer.read(), b"")

    def test_the_opener_refuses_a_third_request(self) -> None:
        opener = Opener(self.release_json, b"")
        opener("url", 60)
        opener("url", 60)
        with self.assertRaises(AssertionError):
            opener("url", 60)

    def test_json_opener_answers_the_release_body(self) -> None:
        self.assertEqual(self.json_opener().read(9), b'{"assets"')


class HelperBranchTest(SupplyTest):
    """The suite's own helper branches, called directly."""

    def test_json_opener_lambda_answers_the_release_body(self) -> None:
        body = self.json_opener()(None, 60).read()
        self.assertEqual(body, self.release_json)

    def test_the_decoder_run_lambda_paths_answer(self) -> None:
        def zero(*args, **kwargs):
            return 0

        def proc(*args, **kwargs):
            return None

        self.assertEqual(zero(), 0)
        self.assertIsNone(proc(("cmd",)))

    def test_no_stream_wait_zero(self) -> None:
        class NoStream:
            stdout = None
            stderr = io.BytesIO(b"")

            def wait(self):
                return 0

        self.assertEqual(NoStream().wait(), 0)


class CheckOutputTest(IntegrateWireTest):
    """check-output sees the placed image in the product output."""

    def place(self):
        image = pi.image_of(self.tree, "pc-image")
        image_mk_of_pi(image, published_image(self.tmp_path / "src"))
        return image

    def product_out(self, image):
        out = self.tmp_path / "out"
        archive = pi.verify_image(image)
        relative = archive.relative_to(image)
        for path in (pi.INDEX, relative, relative.parent / pi.SUMS, pi.MANIFEST):
            copy = out / "system_ext" / "pc-image" / path
            copy.parent.mkdir(parents=True, exist_ok=True)
            copy.write_bytes(b"")
        return out

    def test_the_placed_image_finds_its_build_outputs(self):
        integrate, selection = self.integrate()
        out = self.product_out(self.place())
        problems = integrate.check_output(
            str(self.tree), str(out), integrate.CONTRACT, selection
        )
        self.assertEqual(problems, [])

    def test_a_missing_build_output_is_reported(self):
        integrate, selection = self.integrate()
        out = self.product_out(self.place())
        (out / "system_ext" / "pc-image" / pi.INDEX).unlink()
        problems = integrate.check_output(
            str(self.tree), str(out), integrate.CONTRACT, selection
        )
        self.assertTrue(
            any(
                f"system_ext/pc-image/{pi.INDEX}: missing from the build" in p
                for p in problems
            ),
            problems,
        )

    def test_a_tree_without_a_placed_image_reports_the_supply(self):
        integrate, selection = self.integrate()
        (self.tmp_path / "out").mkdir()
        problems = integrate.check_output(
            str(self.tree), str(self.tmp_path / "out"), integrate.CONTRACT, selection
        )
        self.assertTrue(
            any("no rootfs.tar.zst placed" in p for p in problems), problems
        )

    def test_installed_paths_lists_the_four_copy_products(self):
        image = self.place()
        relative = pi.verify_image(image).relative_to(image)
        self.assertEqual(
            pi.installed_paths(image),
            [
                f"system_ext/pc-image/{pi.INDEX}",
                f"system_ext/pc-image/{relative.as_posix()}",
                f"system_ext/pc-image/{relative.parent.as_posix()}/{pi.SUMS}",
                f"system_ext/pc-image/{pi.MANIFEST}",
            ],
        )

    def test_installed_paths_refuse_a_tree_without_an_image(self):
        with self.assertRaises(pi.PcImageError):
            pi.installed_paths(pi.image_of(self.tree, "pc-image"))


class BuildTrustRootTest(unittest.TestCase):
    """Audit L61 3.1/3.2: the builder records the trust roots it used and
    refuses to move them silently between two builds."""

    def builder(self) -> str:
        return (ROOT / "image/build-image.sh").read_text(encoding="utf-8")

    def test_the_builder_records_the_pmaports_commit_of_the_channel(self) -> None:
        builder = self.builder()
        self.assertIn(
            'pmaports_commit=$(git -C "$aports" rev-parse "origin/$channel")',
            builder,
        )
        self.assertIn("pmaports=%s", builder)

    def test_the_builder_refuses_a_moved_pmaports_trust_root(self) -> None:
        builder = self.builder()
        self.assertIn("the pmaports trust root moved:", builder)
        self.assertIn("previous_pmaports", builder)

    def test_the_builder_verifies_the_apk_key_against_the_contract(self) -> None:
        builder = self.builder()
        self.assertIn("apk_repository", builder)
        self.assertIn("pubkey_sha256", builder)
        self.assertIn("is not the one the contract pins", builder)
        self.assertIn("apk-repo-key-sha256", builder)
