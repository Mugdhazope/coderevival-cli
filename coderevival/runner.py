"""Run VersionClimber (vclimb) as a subprocess and capture results."""

from __future__ import annotations

import ast
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path


@dataclass
class VClimbResult:
    exit_code: int
    stdout: str
    stderr: str
    cmd: list[str]
    log_path: Path | None
    timed_out: bool
    version_only: bool

    @property
    def success(self) -> bool:
        if self.timed_out or self.exit_code != 0:
            return False
        if self.version_only:
            return True

        # Prefer live capture; log file may append across runs
        live = "\n".join([self.stdout or "", self.stderr or ""])
        log_tail = ""
        if self.log_path and self.log_path.is_file():
            try:
                full_log = self.log_path.read_text(encoding="utf-8", errors="replace")
                # Last ~80 lines = this run (VC appends)
                log_tail = "\n".join(full_log.splitlines()[-80:])
            except OSError:
                pass

        blob = live + "\n" + log_tail

        if "No configuration found that works" in live or "No configuration found that works" in log_tail:
            return False
        # Rejected candidates can fail to import before a later one succeeds.
        # Require a validated final marker in this invocation's live output;
        # an appended log from an older run must not override a current error.
        if re.search(r"ModuleNotFoundError|ImportError", live) and not _has_final_configuration(live):
            return False

        return _has_real_solution(blob)


def _has_final_configuration(blob: str) -> bool:
    markers = re.findall(r"best final configuration[^\n]*?:\s*(\[.*\])", blob)
    if not markers:
        return False
    try:
        value = ast.literal_eval(markers[-1])
    except (ValueError, SyntaxError):
        return False
    return isinstance(value, list) and bool(value) and all(
        isinstance(pair, (list, tuple)) and len(pair) == 2
        and all(isinstance(item, str) and bool(item) for item in pair)
        for pair in value
    )


def _has_real_solution(blob: str) -> bool:
    """True only if VC found a non-empty winning config."""
    if _has_final_configuration(blob):
        return True
    # "Solution is:" followed by at least one package/version line
    m = re.search(
        r"Solution is:\s*\n((?:.*\n){0,20})",
        blob,
    )
    if not m:
        # also accept compact Solution is: [['python', ...
        if re.search(r"Solution is:\s*\[\[", blob):
            return True
        return False
    body = m.group(1)
    if "No configuration" in body:
        return False
    if re.search(r"\bpython\b.+\d+\.\d+", body, re.I) or "[['" in body or '[["python"' in body:
        return True
    # non-empty indented package lines
    if any(line.strip() and not line.strip().startswith("#") for line in body.splitlines()[:10]):
        # empty Solution is:\n\n\n → false
        if body.strip():
            return True
    return False


def _conda_base() -> Path | None:
    conda = shutil.which("conda")
    if not conda:
        for candidate in (
            Path.home() / "miniconda3" / "bin" / "conda",
            Path.home() / "anaconda3" / "bin" / "conda",
        ):
            if candidate.is_file():
                conda = str(candidate)
                break
    if not conda:
        return None
    try:
        base = subprocess.run(
            [conda, "info", "--base"],
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
        ).stdout.strip()
        return Path(base) if base else Path(conda).resolve().parent.parent
    except (subprocess.SubprocessError, OSError):
        return Path(conda).resolve().parent.parent


def resolve_vclimb_cmd() -> list[str]:
    """Resolve vclimb inside conda env `vclimb` (same Python as installs).

    Do not use a bare PATH `vclimb` — that is often a Frameworks/Homebrew
    install whose shebang does not match where `conda install` writes packages.
    """
    base = _conda_base()
    if base:
        env_vclimb = base / "envs" / "vclimb" / "bin" / "vclimb"
        if env_vclimb.is_file():
            return [str(env_vclimb)]
        conda = shutil.which("conda") or str(base / "bin" / "conda")
        return [conda, "run", "-n", "vclimb", "--no-capture-output", "vclimb"]

    which = shutil.which("vclimb")
    if which:
        return [which]
    raise FileNotFoundError(
        "vclimb not found in conda env `vclimb` and not on PATH. "
        "Install VersionClimber into conda env `vclimb`."
    )


def _vclimb_env() -> dict[str, str]:
    """Env so conda install + python oracle share the `vclimb` prefix."""
    env = os.environ.copy()
    base = _conda_base()
    if not base:
        return env

    env_prefix = base / "envs" / "vclimb"
    env_bin = env_prefix / "bin"
    conda_bin = base / "bin"

    path_parts = []
    if env_bin.is_dir():
        path_parts.append(str(env_bin))
    if conda_bin.is_dir():
        path_parts.append(str(conda_bin))
    path_parts.append(env.get("PATH", ""))
    env["PATH"] = os.pathsep.join(path_parts)

    if env_prefix.is_dir():
        env["CONDA_PREFIX"] = str(env_prefix)
        env["CONDA_DEFAULT_ENV"] = "vclimb"
        # Help conda target this env for bare `conda install`
        env["CONDA_PROMPT_MODIFIER"] = "(vclimb) "

    return env


def run_vclimb(
    config_path: Path,
    *,
    version_only: bool = True,
    log_path: Path | None = None,
    timeout: int | None = None,
) -> VClimbResult:
    """
    Invoke vclimb against a config.yaml.

    version_only=True  → vclimb --conf … -v
    version_only=False → vclimb --conf … --log <log>
    """
    config_path = config_path.resolve()
    if not config_path.is_file():
        raise FileNotFoundError(f"config not found: {config_path}")

    cwd = config_path.parent
    if log_path is None:
        log_path = cwd / ("vclimb-v.log" if version_only else "vclimb.log")
    else:
        log_path = Path(log_path)
        if not log_path.is_absolute():
            log_path = cwd / log_path

    base = resolve_vclimb_cmd()
    cmd = [*base, "--conf", str(config_path)]
    if version_only:
        cmd.append("-v")
    else:
        cmd.extend(["--log", str(log_path)])
        # Fresh log so prior runs do not pollute success detection
        try:
            log_path.write_text("", encoding="utf-8")
        except OSError:
            pass

    env = _vclimb_env()

    timed_out = False
    try:
        completed = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            cwd=str(cwd),
            timeout=timeout,
            check=False,
            env=env,
        )
        exit_code = completed.returncode
        stdout = completed.stdout or ""
        stderr = completed.stderr or ""
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        exit_code = -1
        stdout = (exc.stdout or "") if isinstance(exc.stdout, str) else (exc.stdout or b"").decode(
            "utf-8", errors="replace"
        )
        stderr = (exc.stderr or "") if isinstance(exc.stderr, str) else (exc.stderr or b"").decode(
            "utf-8", errors="replace"
        )
        stderr = (stderr + f"\nTimed out after {timeout}s").strip()

    # Always persist captured output for -v; full mode also has --log from vclimb
    capture_path = cwd / ("vclimb-v.log" if version_only else "vclimb-capture.log")
    capture_path.write_text(
        f"# cmd: {' '.join(cmd)}\n# exit_code: {exit_code}\n# timed_out: {timed_out}\n\n"
        f"===== STDOUT =====\n{stdout}\n\n===== STDERR =====\n{stderr}\n",
        encoding="utf-8",
    )
    if version_only:
        log_path = capture_path

    return VClimbResult(
        exit_code=exit_code,
        stdout=stdout,
        stderr=stderr,
        cmd=cmd,
        log_path=log_path,
        timed_out=timed_out,
        version_only=version_only,
    )
