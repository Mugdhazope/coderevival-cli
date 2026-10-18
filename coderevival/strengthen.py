"""Post-climb validation + repair orchestration (steps 8–9)."""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from coderevival.app_check import write_check_script
from coderevival.repair import RepairResult, repair_from_logs
from coderevival.runner import _conda_base, _vclimb_env


@dataclass
class ValidationResult:
    kind: str
    passed: bool
    detail: str
    command: str
    exit_code: int


@dataclass
class StrengthenResult:
    validation: ValidationResult | None = None
    repair: RepairResult | None = None
    revalidation: ValidationResult | None = None
    changes: list[dict] = field(default_factory=list)


def _conda_run_python(repo: Path, script_args: list[str], timeout: int = 180) -> tuple[int, str]:
    """Run python in vclimb env with repo as cwd."""
    env = _vclimb_env()
    base = _conda_base()
    py = None
    if base:
        cand = base / "envs" / "vclimb" / "bin" / "python"
        if cand.is_file():
            py = str(cand)
    if not py:
        py = shutil.which("python3") or "python"
    cmd = [py, *script_args]
    try:
        completed = subprocess.run(
            cmd,
            cwd=str(repo),
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
            check=False,
        )
        out = (completed.stdout or "") + (completed.stderr or "")
        return completed.returncode, out
    except subprocess.TimeoutExpired as e:
        out = ((e.stdout or b"") if isinstance(e.stdout, bytes) else (e.stdout or ""))  # type: ignore
        err = ((e.stderr or b"") if isinstance(e.stderr, bytes) else (e.stderr or ""))  # type: ignore
        if isinstance(out, bytes):
            out = out.decode("utf-8", errors="replace")
        if isinstance(err, bytes):
            err = err.decode("utf-8", errors="replace")
        return -1, f"{out}\n{err}\nTimed out after {timeout}s"


def _ensure_web_deps(repo: Path, config_path: Path | None) -> str:
    """Best-effort install web frameworks into vclimb so app check can boot after -v-only."""
    import re

    from coderevival.app_check import (
        find_fastapi_app,
        find_flask_app,
        find_streamlit_entry,
    )

    names: list[str] = []
    if config_path and Path(config_path).is_file():
        for line in Path(config_path).read_text(encoding="utf-8", errors="replace").splitlines():
            m = re.match(r"\s*-\s*name\s*:\s*(\S+)", line)
            if m:
                n = m.group(1)
                if n != "python":
                    names.append(n)

    wanted = [n for n in names if n in {"flask", "fastapi", "uvicorn", "streamlit", "django"}]
    # Always include frameworks detected from source even if not climbed
    if find_streamlit_entry(repo) and "streamlit" not in wanted:
        wanted.append("streamlit")
    if find_flask_app(repo) and "flask" not in wanted:
        wanted.append("flask")
    if find_fastapi_app(repo):
        for pkg in ("fastapi", "uvicorn"):
            if pkg not in wanted:
                wanted.append(pkg)
    if not wanted:
        return "nothing-to-install"
    base = _conda_base()
    conda = shutil.which("conda")
    if not conda and base:
        c = base / "bin" / "conda"
        if c.is_file():
            conda = str(c)
    if not conda:
        return "no-conda"
    cmd = [conda, "install", "-y", "-n", "vclimb", "-c", "conda-forge", *wanted]
    try:
        completed = subprocess.run(cmd, capture_output=True, text=True, timeout=600, check=False)
        return f"conda-install exit={completed.returncode} pkgs={wanted}"
    except (subprocess.SubprocessError, OSError) as e:
        return f"install-error:{e}"


def run_app_validation(
    repo: Path,
    timeout: int = 180,
    *,
    config_path: Path | None = None,
    ensure_deps: bool = False,
) -> ValidationResult:
    """Start detected app and HTTP-probe (uses vclimb Python)."""
    repo = Path(repo).resolve()
    write_check_script(repo)
    note = ""
    if ensure_deps:
        note = _ensure_web_deps(repo, config_path)
    code, out = _conda_run_python(
        repo,
        [".coderevival_app_check.py", "--kind", "auto", "--root", "."],
        timeout=timeout,
    )
    if note:
        out = f"[{note}]\n{out}"
    # Parse kind from output if present
    kind = "app"
    for line in out.splitlines():
        if line.startswith("APP_CHECK kind="):
            # APP_CHECK kind=streamlit ok=True detail=...
            parts = dict(
                p.split("=", 1) for p in line.replace("APP_CHECK ", "").split() if "=" in p
            )
            kind = parts.get("kind", kind)
            break
    passed = code == 0
    return ValidationResult(
        kind=kind,
        passed=passed,
        detail=out[-800:] if out else "",
        command="python .coderevival_app_check.py --kind auto",
        exit_code=code,
    )


def strengthen_revival(
    repo: Path,
    *,
    log_paths: list[Path],
    force_app_check: bool = True,
    allow_repair: bool = True,
    validation_timeout: int = 180,
    config_path: Path | None = None,
    ensure_deps: bool = False,
) -> StrengthenResult:
    """
    After climb: optional app check; on failure apply patches and re-check once.
    Also apply repairs from climb logs even before check if logs show known issues.
    """
    repo = Path(repo).resolve()
    result = StrengthenResult()
    log_texts: list[str] = []
    for lp in log_paths:
        if lp and Path(lp).is_file():
            try:
                log_texts.append(Path(lp).read_text(encoding="utf-8", errors="replace"))
            except OSError:
                pass

    # Pre-emptive repair from climb logs (e.g. import failures during search)
    if allow_repair and log_texts:
        pre = repair_from_logs(repo, log_texts)
        if pre.changed:
            result.repair = pre
            for a in pre.applied:
                result.changes.append(
                    {
                        "type": "patch",
                        "rule": a.rule,
                        "path": a.path,
                        "replacements": a.replacements,
                    }
                )

    if not force_app_check:
        return result

    from coderevival.app_check import (
        find_fastapi_app,
        find_flask_app,
        find_streamlit_entry,
    )

    has_app = bool(
        find_streamlit_entry(repo) or find_flask_app(repo) or find_fastapi_app(repo)
    )
    if not has_app:
        result.validation = ValidationResult(
            kind="none",
            passed=True,
            detail="no web app entrypoint — skipped app check",
            command="(skipped)",
            exit_code=0,
        )
        return result

    val = run_app_validation(
        repo,
        timeout=validation_timeout,
        config_path=config_path,
        ensure_deps=ensure_deps,
    )
    result.validation = val

    if val.passed or not allow_repair:
        return result

    # Failed app check → repair from this output + logs, then one retry
    texts = log_texts + [val.detail]
    rep = repair_from_logs(repo, texts)
    if result.repair is None:
        result.repair = rep
    else:
        result.repair.applied.extend(rep.applied)
    for a in rep.applied:
        result.changes.append(
            {
                "type": "patch",
                "rule": a.rule,
                "path": a.path,
                "replacements": a.replacements,
            }
        )
    if not rep.changed and "No module named" in (val.detail or ""):
        # Missing dep — try ensure_deps once more then recheck
        reval = run_app_validation(
            repo,
            timeout=validation_timeout,
            config_path=config_path,
            ensure_deps=True,
        )
        result.revalidation = reval
        return result
    if not rep.changed:
        return result

    reval = run_app_validation(
        repo,
        timeout=validation_timeout,
        config_path=config_path,
        ensure_deps=False,
    )
    result.revalidation = reval
    return result
