"""Multilingual revival: install + test for JS / Go / Rust / Java (no VersionClimber).

VersionClimber stays Python-only. These runners revive other ecosystems in-place.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from coderevival.profile import EcosystemEntry, RepoProfile


@dataclass
class MultilangStep:
    command: list[str]
    exit_code: int
    timed_out: bool
    output_tail: str


@dataclass
class MultilangTargetResult:
    ecosystem: str
    workdir: str
    success: bool
    steps: list[MultilangStep] = field(default_factory=list)
    note: str = ""


@dataclass
class MultilangRevivalResult:
    targets: list[MultilangTargetResult] = field(default_factory=list)

    @property
    def any_success(self) -> bool:
        return any(t.success for t in self.targets)

    @property
    def all_success(self) -> bool:
        return bool(self.targets) and all(t.success for t in self.targets)

    def to_dict(self) -> dict:
        return {
            "targets": [
                {
                    "ecosystem": t.ecosystem,
                    "workdir": t.workdir,
                    "success": t.success,
                    "note": t.note,
                    "steps": [
                        {
                            "command": s.command,
                            "exit_code": s.exit_code,
                            "timed_out": s.timed_out,
                            "output_tail": s.output_tail[-500:],
                        }
                        for s in t.steps
                    ],
                }
                for t in self.targets
            ],
            "any_success": self.any_success,
            "all_success": self.all_success,
        }


def _run(
    cmd: list[str],
    cwd: Path,
    timeout: int,
    env: dict | None = None,
) -> MultilangStep:
    import os

    full_env = os.environ.copy()
    if env:
        full_env.update(env)
    try:
        completed = subprocess.run(
            cmd,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            env=full_env,
        )
        out = (completed.stdout or "") + (completed.stderr or "")
        return MultilangStep(cmd, completed.returncode, False, out[-2000:])
    except FileNotFoundError as e:
        return MultilangStep(cmd, 127, False, str(e))
    except subprocess.TimeoutExpired as e:
        out = ""
        if e.stdout:
            out += e.stdout if isinstance(e.stdout, str) else e.stdout.decode("utf-8", "replace")
        if e.stderr:
            out += e.stderr if isinstance(e.stderr, str) else e.stderr.decode("utf-8", "replace")
        return MultilangStep(cmd, -1, True, out[-2000:] + f"\nTimed out after {timeout}s")


def _workdir_from_file(repo: Path, rel_file: str) -> Path:
    p = repo / rel_file
    return p.parent if p.is_file() else repo


def _js_scripts(package_json: Path) -> dict:
    try:
        data = json.loads(package_json.read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError):
        return {}
    scripts = data.get("scripts") or {}
    return scripts if isinstance(scripts, dict) else {}


def _pick_js_pm(workdir: Path) -> tuple[str, list[str]]:
    """Return (pm_name, install_cmd). Prefer lockfile-native install."""
    if (workdir / "pnpm-lock.yaml").is_file() and shutil.which("pnpm"):
        return "pnpm", ["pnpm", "install", "--frozen-lockfile"]
    if (workdir / "yarn.lock").is_file() and shutil.which("yarn"):
        return "yarn", ["yarn", "install", "--frozen-lockfile"]
    if (workdir / "package-lock.json").is_file() and shutil.which("npm"):
        return "npm", ["npm", "ci"]
    if shutil.which("npm"):
        return "npm", ["npm", "install"]
    if shutil.which("yarn"):
        return "yarn", ["yarn", "install"]
    if shutil.which("pnpm"):
        return "pnpm", ["pnpm", "install"]
    return "npm", ["npm", "install"]


def revive_javascript(workdir: Path, timeout: int = 600) -> MultilangTargetResult:
    pj = workdir / "package.json"
    if not pj.is_file():
        return MultilangTargetResult("javascript", str(workdir), False, note="no package.json")

    pm, install_cmd = _pick_js_pm(workdir)
    if not shutil.which(install_cmd[0]):
        return MultilangTargetResult(
            "javascript",
            str(workdir),
            False,
            note=f"{install_cmd[0]} not found on PATH",
        )

    steps: list[MultilangStep] = []
    # Install
    inst = _run(install_cmd, workdir, timeout=timeout)
    steps.append(inst)
    if inst.exit_code != 0:
        # npm ci often fails on old lockfiles — fall back to npm install
        if install_cmd[:2] == ["npm", "ci"]:
            fallback = _run(["npm", "install"], workdir, timeout=timeout)
            steps.append(fallback)
            if fallback.exit_code != 0:
                return MultilangTargetResult(
                    "javascript", str(workdir), False, steps, note="npm install failed"
                )
        else:
            return MultilangTargetResult(
                "javascript", str(workdir), False, steps, note="install failed"
            )

    scripts = _js_scripts(pj)
    # Prefer test → build → lint → start dry (node --check main)
    ran_verify = False
    for key in ("test", "build", "lint", "ci"):
        if key in scripts:
            if pm == "npm":
                cmd = ["npm", "run", key, "--if-present"]
            elif pm == "yarn":
                cmd = ["yarn", key]
            else:
                cmd = ["pnpm", "run", key]
            # test may hang — shorter default for test? keep timeout
            step = _run(cmd, workdir, timeout=timeout)
            steps.append(step)
            ran_verify = True
            # test failures still count as "tried"; success if exit 0
            if step.exit_code == 0:
                return MultilangTargetResult(
                    "javascript", str(workdir), True, steps, note=f"{pm} {key} ok"
                )
            # if test failed, try build as secondary signal
            if key == "test" and "build" in scripts:
                continue
            break

    if not ran_verify:
        # No scripts — install alone is a weak success for lockfile projects
        return MultilangTargetResult(
            "javascript",
            str(workdir),
            True,
            steps,
            note=f"{pm} install ok (no test/build script)",
        )

    # Install succeeded but verify failed
    last = steps[-1]
    return MultilangTargetResult(
        "javascript",
        str(workdir),
        False,
        steps,
        note=f"install ok but verify failed (exit={last.exit_code})",
    )


def revive_go(workdir: Path, timeout: int = 600) -> MultilangTargetResult:
    if not (workdir / "go.mod").is_file():
        return MultilangTargetResult("go", str(workdir), False, note="no go.mod")
    if not shutil.which("go"):
        return MultilangTargetResult("go", str(workdir), False, note="go not on PATH")

    steps: list[MultilangStep] = []
    for cmd in (
        ["go", "mod", "download"],
        ["go", "test", "./..."],
    ):
        step = _run(cmd, workdir, timeout=timeout)
        steps.append(step)
        if step.exit_code != 0 and cmd[1] == "mod":
            return MultilangTargetResult("go", str(workdir), False, steps, note="go mod download failed")
        if step.exit_code != 0 and cmd[1] == "test":
            # fallback: build only
            build = _run(["go", "build", "./..."], workdir, timeout=timeout)
            steps.append(build)
            ok = build.exit_code == 0
            return MultilangTargetResult(
                "go",
                str(workdir),
                ok,
                steps,
                note="go test failed; build " + ("ok" if ok else "failed"),
            )
    return MultilangTargetResult("go", str(workdir), True, steps, note="go test ok")


def revive_rust(workdir: Path, timeout: int = 900) -> MultilangTargetResult:
    if not (workdir / "Cargo.toml").is_file():
        return MultilangTargetResult("rust", str(workdir), False, note="no Cargo.toml")
    if not shutil.which("cargo"):
        return MultilangTargetResult("rust", str(workdir), False, note="cargo not on PATH")

    steps: list[MultilangStep] = []
    fetch = _run(["cargo", "fetch"], workdir, timeout=timeout)
    steps.append(fetch)
    if fetch.exit_code != 0:
        return MultilangTargetResult("rust", str(workdir), False, steps, note="cargo fetch failed")

    test = _run(["cargo", "test", "--", "--test-threads=1"], workdir, timeout=timeout)
    steps.append(test)
    if test.exit_code == 0:
        return MultilangTargetResult("rust", str(workdir), True, steps, note="cargo test ok")

    build = _run(["cargo", "build"], workdir, timeout=timeout)
    steps.append(build)
    ok = build.exit_code == 0
    return MultilangTargetResult(
        "rust",
        str(workdir),
        ok,
        steps,
        note="cargo test failed; build " + ("ok" if ok else "failed"),
    )


def revive_java(workdir: Path, timeout: int = 900) -> MultilangTargetResult:
    pom = workdir / "pom.xml"
    gradle = workdir / "build.gradle"
    gradle_kts = workdir / "build.gradle.kts"
    steps: list[MultilangStep] = []

    if pom.is_file():
        mvn = shutil.which("mvn")
        if not mvn:
            return MultilangTargetResult("java", str(workdir), False, note="mvn not on PATH")
        step = _run(["mvn", "-B", "-q", "test", "-DskipITs"], workdir, timeout=timeout)
        steps.append(step)
        if step.exit_code == 0:
            return MultilangTargetResult("java", str(workdir), True, steps, note="mvn test ok")
        pkg = _run(["mvn", "-B", "-q", "package", "-DskipTests"], workdir, timeout=timeout)
        steps.append(pkg)
        ok = pkg.exit_code == 0
        return MultilangTargetResult(
            "java", str(workdir), ok, steps, note="mvn test failed; package " + ("ok" if ok else "failed")
        )

    if gradle.is_file() or gradle_kts.is_file():
        wrapper = workdir / "gradlew"
        if wrapper.is_file():
            cmd = [str(wrapper), "test", "--no-daemon"]
        elif shutil.which("gradle"):
            cmd = ["gradle", "test", "--no-daemon"]
        else:
            return MultilangTargetResult("java", str(workdir), False, note="gradle/gradlew not found")
        step = _run(cmd, workdir, timeout=timeout)
        steps.append(step)
        ok = step.exit_code == 0
        return MultilangTargetResult(
            "java", str(workdir), ok, steps, note="gradle test " + ("ok" if ok else "failed")
        )

    return MultilangTargetResult("java", str(workdir), False, note="no pom.xml/build.gradle")


def _targets_from_ecosystems(repo: Path, ecosystems: list[EcosystemEntry]) -> list[tuple[str, Path]]:
    """Map ecosystems to unique workdirs."""
    found: list[tuple[str, Path]] = []
    seen: set[tuple[str, str]] = set()
    for eco in ecosystems:
        for f in eco.files:
            wd = _workdir_from_file(repo, f)
            key = (eco.id, str(wd.resolve()))
            if key in seen:
                continue
            seen.add(key)
            found.append((eco.id, wd))
    return found


def revive_multilang(
    profile: RepoProfile,
    *,
    timeout: int = 600,
    ecosystems_filter: set[str] | None = None,
) -> MultilangRevivalResult:
    """Run install+verify for each detected non-Python ecosystem workspace."""
    repo = Path(profile.clone_path).resolve()
    result = MultilangRevivalResult()
    allow = ecosystems_filter or {"javascript", "go", "rust", "java"}

    targets = _targets_from_ecosystems(repo, profile.ecosystems)
    # Also scan if ecosystems empty but manifests exist at root
    if not targets:
        from coderevival.detectors.ecosystems import detect_ecosystems

        ecos = detect_ecosystems(repo)
        targets = _targets_from_ecosystems(repo, ecos)

    for eco_id, workdir in targets:
        if eco_id not in allow:
            continue
        print(f"Multilang revive: {eco_id} in {workdir.relative_to(repo) if workdir != repo else '.'}")
        if eco_id == "javascript":
            result.targets.append(revive_javascript(workdir, timeout=timeout))
        elif eco_id == "go":
            result.targets.append(revive_go(workdir, timeout=timeout))
        elif eco_id == "rust":
            result.targets.append(revive_rust(workdir, timeout=timeout))
        elif eco_id == "java":
            result.targets.append(revive_java(workdir, timeout=timeout))

    return result
