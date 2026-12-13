"""Discover bounded, stable version candidates for an automatic joint plan."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from urllib.request import urlopen

from packaging.specifiers import SpecifierSet
from packaging.version import InvalidVersion, Version

# npm evaluates the range. Restrict the input to version selectors and rank
# only stable X.Y.Z releases, excluding aliases, tags, and remote references.
NPM_RANGE = re.compile(r"[0-9vVxX.*<>=~^|+\-\s]+")
STABLE_NPM_VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")


def discover_python(package: str, constraint: str, runtime: str, timeout: int) -> list[str]:
    accepted = SpecifierSet(constraint)
    with urlopen(f"https://pypi.org/pypi/{package}/json", timeout=timeout) as response:
        releases = json.load(response)["releases"]

    candidates = []
    for text, files in releases.items():
        try:
            version = Version(text)
        except InvalidVersion:
            continue
        if version.is_prerelease or version.is_devrelease or version not in accepted:
            continue
        if any(
            not artifact.get("yanked", False)
            and SpecifierSet(artifact.get("requires_python") or "").contains(runtime)
            for artifact in files
        ):
            candidates.append((version, text))
    return [text for _, text in sorted(candidates, reverse=True)]


def npm_range_versions(name: str, constraint: str, timeout: int) -> set[str]:
    if not isinstance(constraint, str) or not NPM_RANGE.fullmatch(constraint):
        raise ValueError(f"{name} must have a supported npm version range")
    result = subprocess.run(
        ["npm", "view", f"{name}@{constraint}", "version", "--json"],
        check=True, capture_output=True, text=True, timeout=timeout,
    )
    values = json.loads(result.stdout)
    if isinstance(values, str):
        values = [values]
    if not isinstance(values, list):
        raise ValueError(f"unexpected npm version response for {name}")
    return {version for version in values if STABLE_NPM_VERSION.fullmatch(version)}


def discover_npm(manifest: Path, names: list[str], timeout: int) -> list[dict[str, str]]:
    data = json.loads(manifest.read_text())
    dependencies = {
        **data.get("devDependencies", {}),
        **data.get("dependencies", {}),
        **data.get("optionalDependencies", {}),
    }
    common = None
    for name in names:
        if name not in dependencies:
            raise ValueError(f"{name} is missing from {manifest.name}")
        versions = npm_range_versions(name, dependencies[name], timeout)
        common = versions if common is None else common & versions

    def version_key(version: str) -> tuple[int, ...]:
        return tuple(map(int, version.split(".")))

    return [{name: version for name in names}
            for version in sorted(common or (), key=version_key, reverse=True)]
