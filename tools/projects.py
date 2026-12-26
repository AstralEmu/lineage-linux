# SPDX-License-Identifier: Apache-2.0
"""The pinned projects of the contract, read the same way by every tool.

A project is one entry of the sources of contract/interfaces.json: the URL it
is fetched from, the commit it is pinned at and, when it is synced into the
LineageOS tree, the path it takes there, plus the base project the local
manifest has to remove first when the pinned checkout takes the path of another
project ("replaces"). The patch applier, the local manifest generator and their
tests load projects through this module, so a rule is written once.
"""

import json
import re
from pathlib import PurePosixPath
from urllib.parse import urlsplit

NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]*$")
COMMIT = re.compile(r"^[0-9a-f]{40}$")
# A project name of a repo manifest: owner/repository (the "replaces" value).
REPLACES = re.compile(r"^[A-Za-z][A-Za-z0-9_./-]*$")
# A URL that carries credentials (user:token@host) must never reach a checkout,
# a generated manifest or a log line.
CREDENTIALS = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://[^/]*@")


class ProjectError(Exception):
    """The contract or one of its projects cannot be used."""


def safe_path(value):
    """True when value is a relative POSIX path that stays inside the tree."""
    if (
        not isinstance(value, str)
        or not value
        or "\\" in value
        or value.startswith("/")
    ):
        return False
    path = PurePosixPath(value)
    return ".." not in path.parts and str(path) == value and value not in (".", "./")


def load(path):
    """Return {name: {"url": str, "commit": str, "path": str or None}}."""
    try:
        with open(path, encoding="utf-8") as handle:
            contract = json.load(handle)
        sources = contract["sources"]
        if not isinstance(sources, dict) or not sources:
            raise ProjectError(f"{path}: sources must be a non-empty object")
    except (OSError, ValueError, KeyError) as error:
        raise ProjectError(f"{path}: {error!r}") from error
    projects, paths, replaced_by = {}, {}, {}
    for name, source in sources.items():
        if not NAME.match(name):
            raise ProjectError(
                f"{path}: source name {name!r} is not [A-Za-z][A-Za-z0-9_.-]*"
            )
        if not isinstance(source, dict):
            raise ProjectError(f"{path}: source {name} is not an object")
        url, commit, tree_path = (
            source.get("url"),
            source.get("commit"),
            source.get("path"),
        )
        # An https URL, or a local path a test or a mirror may use; never an option.
        if (
            not isinstance(url, str)
            or not url
            or url.startswith("-")
            or any(ord(char) < 32 for char in url)
        ):
            raise ProjectError(f"{path}: source {name}: url is missing or unusable")
        if CREDENTIALS.match(url):
            raise ProjectError(f"{path}: source {name}: the url carries credentials")
        if not isinstance(commit, str) or not COMMIT.match(commit):
            raise ProjectError(
                f"{path}: source {name}: commit is not a 40-digit lowercase sha1"
            )
        if tree_path is not None:
            if not safe_path(tree_path):
                raise ProjectError(
                    f"{path}: source {name}: path {tree_path!r} is not a relative path inside the tree"
                )
            if tree_path in paths:
                raise ProjectError(
                    f"{path}: sources {paths[tree_path]} and {name} share the path {tree_path}"
                )
            paths[tree_path] = name
        else:
            if source.get("replaces") is not None:
                raise ProjectError(f"{path}: source {name}: replaces needs a path")
        # "replaces" names the project of the base manifest on the same tree path
        # whose name differs (the tree's launcher under the pinned fork): the local
        # manifest removes it first, or repo refuses the shared path.
        replaces = source.get("replaces")
        if replaces is not None:
            if not isinstance(replaces, str) or not REPLACES.match(replaces):
                raise ProjectError(
                    f"{path}: source {name}: replaces {replaces!r}"
                    " is not a project name"
                )
            own = urlsplit(url).path.strip("/").removesuffix(".git")
            if replaces == own:
                raise ProjectError(f"{path}: source {name}: replaces itself")
            if replaces in replaced_by:
                raise ProjectError(
                    f"{path}: sources {replaced_by[replaces]} and {name}"
                    " replace the same project"
                )
            replaced_by[replaces] = name
        # "exclude_modules" names the Soong modules of the source that the product does
        # not install (tools/integrate.py source_modules).
        excluded = source.get("exclude_modules", [])
        if (
            not isinstance(excluded, list)
            or not all(isinstance(item, str) and NAME.match(item) for item in excluded)
            or len(set(excluded)) != len(excluded)
        ):
            raise ProjectError(
                f"{path}: source {name}: exclude_modules is not a list of unique module names"
            )
        # "product_modules": false keeps tools/integrate.py from reading the
        # Android.bp of the source: a platform project whose modules are never
        # product apps (frameworks/base), so no product fragment of its own.
        product_modules = source.get("product_modules", True)
        if not isinstance(product_modules, bool):
            raise ProjectError(
                f"{path}: source {name}: product_modules is not a boolean"
            )
        projects[name] = {
            "url": url,
            "commit": commit,
            "path": tree_path,
            "replaces": replaces,
            "exclude_modules": excluded,
            "product_modules": product_modules,
        }
    return projects
