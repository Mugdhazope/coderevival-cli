"""Generate VersionClimber config.yaml from RepoProfile."""

from __future__ import annotations

import re
from pathlib import Path

from coderevival.app_check import (
    find_fastapi_app,
    find_flask_app,
    find_streamlit_entry,
    vc_run_command,
    write_check_script,
)
from coderevival.deps import is_valid_package_name
from coderevival.profile import RepoProfile
from coderevival.revival_profile import RevivalOverrides

# Package priority tiers for selection
PRIORITY_TIERS = [
    # Tier 1: Always include
    ["python"],
    # Tier 2: Core scientific (if detected)
    ["numpy", "scipy", "pandas", "matplotlib", "seaborn"],
    # Tier 3: Web frameworks (pick one if detected)
    ["fastapi", "flask", "django", "streamlit"],
    # Tier 4: Specialized (if detected)
    ["jupyter", "notebook", "nbconvert", "h5py", "pytorch", "tensorflow"],
]

# Prefer conda-forge so install + run share conda Python (avoids system-pip mismatch)
CONDA_FORGE_COMMON = {
    "numpy", "scipy", "pandas", "matplotlib", "seaborn",
    "jupyter", "notebook", "nbconvert", "h5py",
    "scikit-learn", "python", "pytest", "flask", "django",
    "streamlit", "altair", "pydeck",
}

# Exclude from package selection and smoke tests
EXCLUDE_PACKAGES = {
    "pytest", "flake8", "black", "mypy", "pylint", "ipython",
    "autopep8", "yapf", "isort", "coverage", "tox",
}

# Cap climb set so full vclimb stays tractable (streamlit win used 4)
MAX_PACKAGES = 5

# When a web framework is climbed, skip these (often transitive / explode search)
SKIP_WITH_WEB_FRAMEWORK = {
    "altair", "pydeck", "plotly", "bokeh", "dash-bootstrap-components",
}

WEB_FRAMEWORKS = {"fastapi", "flask", "django", "streamlit"}

# Always try to climb the web framework itself when detected as app
ENSURE_WEB_PACKAGES = {
    "streamlit": ["streamlit"],
    "flask": ["flask"],
    "fastapi": ["fastapi", "uvicorn"],
}

# Exact conda-forge pins that work together for full-search defaults.
# hierarchy 1 → VersionClimber keeps only that version (version alone is a lower bound).
DEFAULT_PYTHON_VERSION = "3.11.9"
SAFE_COMPAT_PINS: dict[str, tuple[str, int]] = {
    "python": (DEFAULT_PYTHON_VERSION, 1),
    "numpy": ("1.26.4", 1),
    "pandas": ("2.1.4", 1),
    "streamlit": ("1.53.0", 1),
    "scipy": ("1.11.4", 1),
    "matplotlib": ("3.8.4", 1),
    "seaborn": ("0.13.2", 1),
    "h5py": ("3.10.0", 1),
    "notebook": ("7.0.6", 1),
    "nbconvert": ("7.14.0", 1),
}


def normalize_package_name(name: str) -> str:
    """Normalize package name (lowercase, hyphens)."""
    return name.lower().replace("_", "-")


def extract_version_from_spec(spec: str) -> str | None:
    """Extract version only for exact pins (==)."""
    match = re.search(r"==\s*([0-9]+\.[0-9]+(?:\.[0-9]+)?)", spec)
    if match:
        return match.group(1)
    return None


def parse_requires_python(requires_python: str | None) -> str | None:
    """Extract minimum Python version from requires-python spec."""
    if not requires_python:
        return None
    match = re.search(r"[>~=]+\s*([0-9]+\.[0-9]+)", requires_python)
    if match:
        return match.group(1)
    return None


def _collect_all_packages(profile: RepoProfile) -> tuple[set[str], list[str]]:
    """Return (all_packages set, first-file order list)."""
    all_packages: set[str] = set()
    first_file_packages: list[str] = []

    for i, df in enumerate(profile.python.dependency_files):
        # Prefer requirements/pyproject over empty/skipped env exports for order
        is_primary = i == 0 or (
            not first_file_packages
            and any(x in df.path for x in ("requirements", "pyproject", "setup.py"))
        )
        for pkg in df.packages:
            normalized = normalize_package_name(pkg)
            if not normalized or normalized in EXCLUDE_PACKAGES:
                continue
            if not is_valid_package_name(normalized):
                continue
            all_packages.add(normalized)
            if is_primary:
                first_file_packages.append(normalized)

    has_ipynb_files = any(
        ".ipynb" in marker
        for lang in profile.languages.detected
        for marker in lang.markers
    )
    if has_ipynb_files:
        all_packages.add("notebook")
        all_packages.add("nbconvert")

    return all_packages, first_file_packages


def select_packages(
    profile: RepoProfile,
    overrides: RevivalOverrides | None = None,
) -> list[str]:
    """
    Select core packages for VersionClimber (capped for full-search tractability).

    If overrides.packages set: those first (in order), then fill with heuristics.
    Priority: python → scientific → web → specialized → first dep file order.
    """
    all_packages, first_file_packages = _collect_all_packages(profile)
    max_pkgs = MAX_PACKAGES
    if overrides and overrides.max_packages is not None:
        max_pkgs = max(1, overrides.max_packages)

    selected: list[str] = []
    selected_set: set[str] = set()

    def _add(pkg: str, *, allow_unknown: bool = False) -> bool:
        if pkg in selected_set:
            return False
        if not allow_unknown and pkg not in all_packages and pkg != "python":
            return False
        if pkg in SKIP_WITH_WEB_FRAMEWORK and (selected_set & WEB_FRAMEWORKS):
            return False
        selected.append(pkg)
        selected_set.add(pkg)
        all_packages.add(pkg)
        return len(selected) >= max_pkgs

    # User priority list first (CLI / revival.yaml) — allow unknown names
    if overrides and overrides.packages:
        for pkg in overrides.packages:
            if pkg in EXCLUDE_PACKAGES:
                continue
            if _add(pkg, allow_unknown=True):
                return selected

    for tier in PRIORITY_TIERS:
        for pkg in tier:
            if _add(pkg):
                return selected

    for pkg in first_file_packages:
        if pkg in EXCLUDE_PACKAGES:
            continue
        if _add(pkg):
            return selected

    for pkg in sorted(all_packages):
        if _add(pkg):
            return selected

    return selected


def get_package_versions(profile: RepoProfile) -> dict[str, str | None]:
    """Extract exact == pins from dependency files."""
    versions: dict[str, str | None] = {}
    root = Path(profile.clone_path)

    for df in profile.python.dependency_files:
        dep_file = root / df.path
        if not dep_file.exists():
            continue

        try:
            content = dep_file.read_text(encoding="utf-8", errors="replace")

            if dep_file.name in ("requirements.txt", "requirements-dev.txt") or dep_file.name.startswith(
                "requirements"
            ):
                for line in content.splitlines():
                    line = line.strip()
                    if not line or line.startswith("#") or line.startswith("-"):
                        continue
                    pkg_match = re.match(r"^([a-zA-Z0-9_-]+)", line)
                    if pkg_match:
                        pkg_name = normalize_package_name(pkg_match.group(1))
                        version = extract_version_from_spec(line)
                        if version and pkg_name not in versions:
                            versions[pkg_name] = version

            elif dep_file.name in ("environment.yml", "environment.yaml"):
                in_deps = False
                for line in content.splitlines():
                    if line.strip().startswith("dependencies:"):
                        in_deps = True
                        continue
                    if in_deps and line.startswith("  - "):
                        spec = line[4:].strip()
                        pkg_match = re.match(r"^([a-zA-Z0-9_-]+)", spec)
                        if pkg_match:
                            pkg_name = normalize_package_name(pkg_match.group(1))
                            version = extract_version_from_spec(spec)
                            if version and pkg_name not in versions:
                                versions[pkg_name] = version
                    elif in_deps and not line.startswith(" "):
                        break
        except OSError:
            continue

    return versions


def infer_vcs(package: str, profile: RepoProfile) -> str:
    """Prefer conda for forge-common packages; else pypi."""
    has_conda_env = any(
        df.path in ("environment.yml", "environment.yaml")
        for df in profile.python.dependency_files
    )
    if has_conda_env or package in CONDA_FORGE_COMMON:
        return "conda"
    return "pypi"


def find_notebook_files(profile: RepoProfile) -> list[str]:
    """Find .ipynb files in the repository."""
    root = Path(profile.clone_path)
    notebooks: list[str] = []
    try:
        for nb in root.rglob("*.ipynb"):
            if ".ipynb_checkpoints" not in nb.parts:
                notebooks.append(str(nb.relative_to(root)))
    except OSError:
        pass
    return notebooks


def _local_package_dirs(profile: RepoProfile) -> list[str]:
    """Dirs with installable Python packaging (root or nested)."""
    root = Path(profile.clone_path)
    dirs: list[str] = []
    candidates: list[Path] = [root]
    for df in profile.python.dependency_files:
        p = root / df.path
        if p.name in ("pyproject.toml", "setup.py", "setup.cfg"):
            candidates.append(p.parent)

    seen: set[str] = set()
    for d in candidates:
        try:
            key = str(d.resolve())
        except OSError:
            continue
        if key in seen:
            continue
        seen.add(key)
        pyproject = d / "pyproject.toml"
        setup_py = d / "setup.py"
        setup_cfg = d / "setup.cfg"
        if not (pyproject.is_file() or setup_py.is_file() or setup_cfg.is_file()):
            continue
        if pyproject.is_file():
            try:
                text = pyproject.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            markers = ("[project]", "[tool.setuptools]", "[tool.poetry]", "[build-system]")
            if not any(m in text for m in markers):
                continue
        try:
            rel = str(d.relative_to(root))
        except ValueError:
            rel = "."
        dirs.append("." if rel in (".", "") else rel)
    return dirs


def generate_pre_commands(profile: RepoProfile) -> list[str]:
    """pre: steps — local editable install when detectable."""
    cmds: list[str] = []
    for rel in _local_package_dirs(profile):
        if rel == ".":
            cmds.append("pip install -e .")
        else:
            cmds.append(f"pip install -e {rel}")
    return cmds


def _ci_or_framework_test(profile: RepoProfile) -> list[str] | None:
    """Prefer CI / framework tests over smoke."""
    if profile.python.ci_test_command:
        return [profile.python.ci_test_command]

    if profile.documentation.run_hints:
        for hint in profile.documentation.run_hints:
            hint_lower = hint.lower()
            if any(kw in hint_lower for kw in ["pytest", "test", "unittest", "nose"]):
                return [hint]

    for tf in profile.test_frameworks:
        if tf.id == "pytest":
            return ["pytest -q"]
        if tf.id == "unittest":
            return ["python -m unittest discover"]
        if tf.id == "nose":
            return ["nosetests"]
    return None


def _notebook_run(profile: RepoProfile) -> list[str] | None:
    has_ipynb = any(
        ".ipynb" in marker
        for lang in profile.languages.detected
        for marker in lang.markers
    )
    if not has_ipynb:
        return None
    notebooks = find_notebook_files(profile)
    if not notebooks:
        return None
    return [
        f"jupyter-nbconvert --ExecutePreprocessor.timeout=60 "
        f"--to notebook --execute {notebooks[0]}"
    ]


def _smoke_run(selected_packages: list[str]) -> list[str]:
    importable = [
        pkg for pkg in selected_packages if pkg not in EXCLUDE_PACKAGES and pkg != "python"
    ]
    if importable:
        imports = ", ".join(importable[:5])
        return [f"python -c 'import {imports}'"]
    return ["python --version"]


def _detect_web_kind(profile: RepoProfile, selected: list[str]) -> str | None:
    root = Path(profile.clone_path)
    selected_set = set(selected)
    if "streamlit" in selected_set or find_streamlit_entry(root):
        if find_streamlit_entry(root):
            return "streamlit"
    if "fastapi" in selected_set or find_fastapi_app(root):
        if find_fastapi_app(root):
            return "fastapi"
    if "flask" in selected_set or find_flask_app(root):
        if find_flask_app(root):
            return "flask"
    return None


def _app_run(profile: RepoProfile, selected_packages: list[str]) -> list[str] | None:
    """Write app-check script into repo; return VersionClimber run: command."""
    kind = _detect_web_kind(profile, selected_packages)
    if not kind:
        return None
    root = Path(profile.clone_path)
    write_check_script(root)
    entry = None
    port = None
    if kind == "streamlit":
        entry = find_streamlit_entry(root)
        port = 8501
    elif kind == "flask":
        found = find_flask_app(root)
        entry = found[0] if found else None
        port = 5000
    elif kind == "fastapi":
        entry = find_fastapi_app(root)
        port = 8000
    return [vc_run_command(kind, entry=entry, port=port)]


def generate_run_command(
    profile: RepoProfile,
    selected_packages: list[str],
    overrides: RevivalOverrides | None = None,
) -> tuple[list[str], str]:
    """
    Generate run: commands + resolved test mode label.

    Cascade (auto): custom → CI → app (web) → notebook → smoke.
    Modes: auto | ci | smoke | custom | app
    """
    mode = overrides.effective_test_mode() if overrides else "auto"

    if mode == "custom" and overrides and overrides.run:
        return [overrides.run], "custom"

    if mode == "smoke":
        return _smoke_run(selected_packages), "smoke_import"

    if mode == "app":
        app = _app_run(profile, selected_packages)
        if app:
            return app, "app_check"
        return _smoke_run(selected_packages), "smoke_import"

    if mode == "ci":
        ci = _ci_or_framework_test(profile)
        if ci:
            return ci, "ci_test"
        app = _app_run(profile, selected_packages)
        if app:
            return app, "app_check"
        nb = _notebook_run(profile)
        if nb:
            return nb, "notebook"
        return _smoke_run(selected_packages), "smoke_import"

    # auto: CI → app → notebook → smoke
    if overrides and overrides.run:
        return [overrides.run], "custom"

    ci = _ci_or_framework_test(profile)
    if ci:
        return ci, "ci_test"

    app = _app_run(profile, selected_packages)
    if app:
        return app, "app_check"

    nb = _notebook_run(profile)
    if nb:
        return nb, "notebook"

    return _smoke_run(selected_packages), "smoke_import"


def _resolve_pin_and_hierarchy(
    pkg: str, file_versions: dict[str, str | None]
) -> tuple[str | None, int | str]:
    """
    Choose version pin + hierarchy for full-search readiness.

    - python: always safe pin + hierarchy 1
    - file exact == pin: use it + hierarchy 1 (single version)
    - SAFE_COMPAT_PINS fallback: known-good pin + hierarchy 1
    - else: no pin, hierarchy patch (VC searches)
    """
    if pkg == "python":
        return DEFAULT_PYTHON_VERSION, 1

    if file_versions.get(pkg):
        return file_versions[pkg], 1

    if pkg in SAFE_COMPAT_PINS:
        ver, hier = SAFE_COMPAT_PINS[pkg]
        return ver, hier

    return None, "patch"


def generate_config_yaml(
    profile: RepoProfile,
    overrides: RevivalOverrides | None = None,
) -> tuple[str, str]:
    """
    Generate VersionClimber config.yaml tuned for tractable full search.

    Returns (yaml_text, resolved_test_mode).
    """
    selected_packages = select_packages(profile, overrides)
    package_versions = get_package_versions(profile)

    if "python" not in selected_packages:
        selected_packages.insert(0, "python")

    # Ensure detected web framework package is climbed (e.g. flask not only flask-wtf)
    kind = _detect_web_kind(profile, selected_packages)
    if kind and kind in ENSURE_WEB_PACKAGES:
        for pkg in ENSURE_WEB_PACKAGES[kind]:
            if pkg not in selected_packages:
                # insert after python
                selected_packages.insert(1, pkg)

    lines: list[str] = []

    pre_cmds = generate_pre_commands(profile)
    if pre_cmds:
        lines.append("pre:")
        for cmd in pre_cmds:
            lines.append(f"    - {cmd}")
        lines.append("")

    lines.append("packages:")

    for pkg in selected_packages:
        vcs = infer_vcs(pkg, profile)
        version, hierarchy = _resolve_pin_and_hierarchy(pkg, package_versions)
        supply = "major" if pkg == "python" else "minor"

        lines.append(f"    - name      : {pkg}")
        if version:
            lines.append(f'      version   : "{version}"')
        lines.append(f"      vcs       : {vcs}")
        if vcs == "conda":
            # Pin -n vclimb so install matches oracle Python (CodeRevival convention)
            lines.append("      cmd       : conda install -y -n vclimb")
            lines.append("      channels  :")
            lines.append("        - conda-forge")
        else:
            lines.append("      cmd       : pip install -U")
        lines.append(f"      hierarchy : {hierarchy}")
        lines.append(f"      supply    : {supply}")
        lines.append("")

    run_commands, test_mode = generate_run_command(profile, selected_packages, overrides)
    lines.append("run:")
    for cmd in run_commands:
        lines.append(f"    - {cmd}")

    lines.extend(["", "post: conda env export > environment.yml", ""])
    return "\n".join(lines), test_mode


def generate_config_to_file(
    profile: RepoProfile,
    output_path: Path | None = None,
    overrides: RevivalOverrides | None = None,
) -> tuple[Path, str]:
    """Generate config.yaml and write to file. Returns (path, test_mode)."""
    if output_path is None:
        output_path = Path(profile.clone_path) / "config.yaml"
    text, test_mode = generate_config_yaml(profile, overrides)
    output_path.write_text(text, encoding="utf-8")
    return output_path, test_mode
