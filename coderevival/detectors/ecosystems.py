"""Detect non-Python ecosystem dependency manifests."""

from __future__ import annotations

import json
import re
from pathlib import Path

from coderevival.profile import EcosystemEntry

try:
    import tomllib
except ImportError:
    tomllib = None  # type: ignore


def _from_package_json(path: Path) -> EcosystemEntry | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError):
        return None
    pkgs: list[str] = []
    for key in ("dependencies", "devDependencies", "peerDependencies"):
        block = data.get(key) or {}
        if isinstance(block, dict):
            pkgs.extend(str(k) for k in block.keys())
    # dedupe preserve order
    seen: set[str] = set()
    ordered: list[str] = []
    for p in pkgs:
        if p not in seen:
            seen.add(p)
            ordered.append(p)
    return EcosystemEntry(id="javascript", files=[str(path.name)], packages=ordered[:40])


def _from_go_mod(path: Path) -> EcosystemEntry | None:
    pkgs: list[str] = []
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    in_require = False
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("require ("):
            in_require = True
            continue
        if in_require:
            if s == ")":
                in_require = False
                continue
            if s and not s.startswith("//"):
                pkgs.append(s.split()[0])
        elif s.startswith("require ") and "(" not in s:
            parts = s.split()
            if len(parts) >= 2:
                pkgs.append(parts[1])
    return EcosystemEntry(id="go", files=["go.mod"], packages=pkgs[:40])


def _from_cargo_toml(path: Path) -> EcosystemEntry | None:
    if tomllib is None:
        return None
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8", errors="replace"))
    except Exception:
        return None
    pkgs: list[str] = []
    for section in ("dependencies", "dev-dependencies", "build-dependencies"):
        block = data.get(section) or {}
        if isinstance(block, dict):
            pkgs.extend(str(k) for k in block.keys())
    return EcosystemEntry(id="rust", files=["Cargo.toml"], packages=pkgs[:40])


def _from_pom_xml(path: Path) -> EcosystemEntry | None:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    # artifactId inside <dependency> blocks
    artifacts = re.findall(
        r"<dependency>.*?<artifactId>([^<]+)</artifactId>",
        text,
        flags=re.DOTALL,
    )
    # skip the project artifactId (first often)
    pkgs = [a.strip() for a in artifacts if a.strip()][:40]
    return EcosystemEntry(id="java", files=["pom.xml"], packages=pkgs)


def _candidate_dirs(root: Path) -> list[Path]:
    """Root plus common monorepo subdirs (depth 1–2)."""
    dirs = [root]
    skip = {".git", "node_modules", "dist", "build", ".venv", "venv", "__pycache__"}
    try:
        for child in sorted(root.iterdir()):
            if not child.is_dir() or child.name in skip or child.name.startswith("."):
                continue
            dirs.append(child)
            # one more level (e.g. backend/app)
            try:
                for grand in sorted(child.iterdir()):
                    if grand.is_dir() and grand.name not in skip and not grand.name.startswith("."):
                        dirs.append(grand)
            except OSError:
                pass
    except OSError:
        pass
    return dirs


def detect_ecosystems(root: Path) -> list[EcosystemEntry]:
    """Scan root (+ shallow monorepo dirs) for JS/Go/Rust/Java manifests."""
    root = root.resolve()
    by_id: dict[str, EcosystemEntry] = {}

    for d in _candidate_dirs(root):
        rel = "." if d == root else str(d.relative_to(root))

        pj = d / "package.json"
        if pj.is_file():
            e = _from_package_json(pj)
            if e and e.packages:
                e.files = [f"{rel}/package.json" if rel != "." else "package.json"]
                if e.id in by_id:
                    by_id[e.id].packages = list(dict.fromkeys(by_id[e.id].packages + e.packages))[:40]
                    by_id[e.id].files = list(dict.fromkeys(by_id[e.id].files + e.files))
                else:
                    by_id[e.id] = e

        gm = d / "go.mod"
        if gm.is_file():
            e = _from_go_mod(gm)
            if e:
                e.files = [f"{rel}/go.mod" if rel != "." else "go.mod"]
                by_id.setdefault(e.id, e)

        cargo = d / "Cargo.toml"
        if cargo.is_file():
            e = _from_cargo_toml(cargo)
            if e and e.packages:
                e.files = [f"{rel}/Cargo.toml" if rel != "." else "Cargo.toml"]
                by_id.setdefault(e.id, e)

        pom = d / "pom.xml"
        if pom.is_file():
            e = _from_pom_xml(pom)
            if e and e.packages:
                e.files = [f"{rel}/pom.xml" if rel != "." else "pom.xml"]
                by_id.setdefault(e.id, e)

    return list(by_id.values())


def supports_python_vc(profile) -> bool:
    """True if VersionClimber Python pipeline makes sense."""
    if profile.python.dependency_files and any(df.packages for df in profile.python.dependency_files):
        return True
    if profile.languages.primary == "python":
        return True
    # notebooks / py files without deps still maybe
    for lang in profile.languages.detected:
        if lang.id == "python" and lang.confidence == "high":
            return True
    return False
