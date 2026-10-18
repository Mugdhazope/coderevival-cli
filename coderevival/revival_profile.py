"""Optional revival.yaml / CLI overrides for package priority and test mode."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

try:
    import yaml  # type: ignore

    _HAS_YAML = True
except ImportError:
    _HAS_YAML = False


VALID_TEST_MODES = frozenset({"auto", "ci", "smoke", "custom", "app"})


@dataclass
class RevivalOverrides:
    """CLI / revival.yaml policy overrides (CLI wins over file)."""

    packages: list[str] | None = None
    test_mode: str = "auto"
    run: str | None = None
    max_packages: int | None = None
    source: str = "heuristics"  # heuristics | profile | cli

    def effective_test_mode(self) -> str:
        mode = (self.test_mode or "auto").lower()
        if mode not in VALID_TEST_MODES:
            return "auto"
        if mode == "custom" and not self.run:
            return "auto"
        return mode


def _parse_priority_csv(raw: str | None) -> list[str] | None:
    if not raw:
        return None
    pkgs = [p.strip().lower().replace("_", "-") for p in raw.split(",") if p.strip()]
    return pkgs or None


def load_revival_yaml(path: Path) -> dict[str, Any]:
    """Load revival.yaml with yaml.safe_load (Context7 / PyYAML)."""
    if not path.is_file():
        raise FileNotFoundError(f"revival profile not found: {path}")
    text = path.read_text(encoding="utf-8", errors="replace")
    if _HAS_YAML:
        data = yaml.safe_load(text)
    else:
        # Minimal fallback: no PyYAML — only support simple packages: lines
        data = {}
        pkgs: list[str] = []
        for line in text.splitlines():
            line = line.strip()
            if line.startswith("- ") and "packages" not in line.lower():
                pkgs.append(line[2:].strip().strip("\"'"))
            elif line.startswith("test_mode:"):
                data["test_mode"] = line.split(":", 1)[1].strip().strip("\"'")
            elif line.startswith("run:"):
                data["run"] = line.split(":", 1)[1].strip().strip("\"'")
            elif line.startswith("max_packages:"):
                try:
                    data["max_packages"] = int(line.split(":", 1)[1].strip())
                except ValueError:
                    pass
        if pkgs:
            data["packages"] = pkgs
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ValueError("revival.yaml must be a mapping")
    return data


def merge_overrides(
    *,
    profile_path: str | None = None,
    priority: str | None = None,
    test_mode: str | None = None,
    run: str | None = None,
    max_packages: int | None = None,
) -> RevivalOverrides:
    """Merge file profile then CLI flags (CLI wins)."""
    overrides = RevivalOverrides()

    if profile_path:
        data = load_revival_yaml(Path(profile_path))
        overrides.source = "profile"
        pkgs = data.get("packages")
        if isinstance(pkgs, list):
            overrides.packages = [
                str(p).strip().lower().replace("_", "-") for p in pkgs if str(p).strip()
            ]
        if data.get("test_mode"):
            overrides.test_mode = str(data["test_mode"]).lower()
        if data.get("run"):
            overrides.run = str(data["run"]).strip()
        if data.get("max_packages") is not None:
            try:
                overrides.max_packages = int(data["max_packages"])
            except (TypeError, ValueError):
                pass

    cli_touched = False
    if priority:
        overrides.packages = _parse_priority_csv(priority)
        cli_touched = True
    if test_mode:
        overrides.test_mode = test_mode.lower()
        cli_touched = True
    if run:
        overrides.run = run.strip()
        cli_touched = True
        if overrides.test_mode == "auto":
            overrides.test_mode = "custom"
    if max_packages is not None:
        overrides.max_packages = max_packages
        cli_touched = True

    if cli_touched:
        overrides.source = "cli" if not profile_path else "cli+profile"

    return overrides
