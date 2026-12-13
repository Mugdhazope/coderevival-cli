"""Evaluate Python and npm candidates with a shared integration command."""

from __future__ import annotations

import json
import platform
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import yaml
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

from coderevival.analyze import analyze_repository
from coderevival.joint_discovery import discover_npm, discover_python
from coderevival.joint_http import component_paths, run_http_plan, validate_http_plan
from coderevival.runner import run_vclimb

PACKAGE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
NPM_PACKAGE = re.compile(r"(?:@[a-z0-9._-]+/)?[a-z0-9][a-z0-9._-]*")
EXACT_VERSION = re.compile(r"[0-9]+(?:\.[0-9]+){1,}(?:[a-zA-Z0-9.+-]*)")


def load_plan(path: Path, *, automatic: bool = False) -> dict:
    plan = json.loads(path.read_text())
    if not isinstance(plan, dict):
        raise ValueError("expected a JSON object")
    if "protocol" in plan:
        if plan["protocol"] != "http-json" or automatic:
            raise ValueError("protocol must be http-json and cannot be used with --auto")
        validate_http_plan(plan)
        return plan
    if not isinstance(plan.get("python_package"), str) or not PACKAGE.fullmatch(plan["python_package"]):
        raise ValueError("expected one Python package name")
    backend = plan.get("python_backend", "pypi")
    if backend not in ("pypi", "conda"):
        raise ValueError("python_backend must be pypi or conda")
    conda_fields = ("conda_channels", "conda_python")
    if backend == "conda":
        if automatic:
            raise ValueError("Conda plans require explicit python_versions and npm_candidates")
        channels = plan.get("conda_channels")
        if not isinstance(channels, list) or not channels or any(
            not isinstance(channel, str) or not PACKAGE.fullmatch(channel)
            for channel in channels
        ):
            raise ValueError("conda_channels must contain named channels, such as conda-forge")
        runtime = plan.get("conda_python")
        if not isinstance(runtime, str) or not re.fullmatch(r"3\.\d+(?:\.\d+)?", runtime):
            raise ValueError("conda_python must specify a Python 3 minor or patch version")
    elif any(field in plan for field in conda_fields):
        raise ValueError("conda_channels and conda_python require python_backend=conda")

    if automatic:
        if "python_versions" in plan or "npm_candidates" in plan:
            raise ValueError("--auto expects a plan without explicit candidate lists")
        npm_packages = plan.get("npm_packages")
        if not isinstance(npm_packages, list) or not npm_packages or any(
            not isinstance(name, str) or not NPM_PACKAGE.fullmatch(name) for name in npm_packages
        ):
            raise ValueError("--auto requires a nonempty list of npm_packages")
        if len(set(npm_packages)) != len(npm_packages):
            raise ValueError("npm_packages must contain unique names")
        if not isinstance(plan.get("python_specifier", ""), str):
            raise ValueError("python_specifier must be a PyPI version specifier string")
    else:
        versions = plan.get("python_versions")
        npm_candidates = plan.get("npm_candidates")
        if not isinstance(versions, list) or not versions:
            raise ValueError("python_versions must be a nonempty list")
        if not isinstance(npm_candidates, list) or not npm_candidates:
            raise ValueError("npm_candidates must be a nonempty list")
        if len(versions) * len(npm_candidates) > 24:
            raise ValueError("matrix exceeds the 24-trial limit")
        if any(not isinstance(version, str) or not EXACT_VERSION.fullmatch(version) for version in versions):
            raise ValueError("python_versions must contain exact versions")
        for candidate in npm_candidates:
            if not isinstance(candidate, dict) or not candidate or any(
                not NPM_PACKAGE.fullmatch(name)
                or not isinstance(version, str)
                or not EXACT_VERSION.fullmatch(version)
                for name, version in candidate.items()
            ):
                raise ValueError("each npm candidate must map package names to exact versions")
    for key, default in (("python_prerequisites", []), ("integration", None)):
        values = plan.get(key, default)
        if not isinstance(values, list) or any(not isinstance(value, str) or not value for value in values):
            raise ValueError(f"{key} must be a list of nonempty strings")
    if not plan["integration"]:
        raise ValueError("integration must name a command")
    if any(value.startswith("-") for value in plan.get("python_prerequisites", [])):
        raise ValueError("python_prerequisites cannot contain pip options")
    if backend == "conda":
        candidate = canonicalize_name(plan["python_package"])
        for spec in plan.get("python_prerequisites", []):
            helper = Requirement(spec)
            if canonicalize_name(helper.name) == candidate:
                raise ValueError("a pip prerequisite cannot replace the Conda candidate")
    if not isinstance(plan.get("npm_manifest"), str):
        raise ValueError("npm_manifest must be a repository-relative path")
    return plan


def run_logged(command: list[str], cwd: Path, log: Path, timeout: int) -> bool:
    with log.open("w") as stream:
        print("$ " + shlex.join(command), file=stream, flush=True)
        try:
            completed = subprocess.run(
                command, cwd=cwd, stdout=stream, stderr=subprocess.STDOUT, timeout=timeout
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            print(error, file=stream)
            return False
    return completed.returncode == 0


def integration_command(arguments: list[str], paths: dict[str, Path]) -> str:
    expanded = []
    for argument in arguments:
        for key, value in paths.items():
            argument = argument.replace("{" + key + "}", str(value))
        expanded.append(argument)
    return shlex.join(expanded)


def conda_trial_config(plan: dict, cell: Path, timeout: int) -> dict | None:
    """Make a fresh Conda prefix and return the package stanza for VersionClimber."""
    prefix = cell / "env"
    runtime = f"python={plan['conda_python']}"
    channels = plan["conda_channels"]
    create = ["conda", "create", "--yes", "--prefix", str(prefix),
              "--override-channels", "--no-default-packages"]
    for channel in channels:
        create.extend(["--channel", channel])
    create.append(runtime)
    if plan.get("python_prerequisites"):
        create.append("pip")
    if not run_logged(create, cell, cell / "conda-create.log", timeout):
        return None

    # VersionClimber appends channels, then package specs. A native pin
    # keeps the interpreter fixed without adding an earlier positional spec.
    (prefix / "conda-meta/pinned").write_text(runtime + "\n")
    install = ["conda", "install", "--yes", "--prefix", str(prefix), "--override-channels"]
    return {"vcs": "conda", "channels": channels, "cmd": shlex.join(install)}


def conda_candidate_record(prefix: Path, name: str, version: str) -> dict | None:
    """Verify the solver installed the exact candidate and capture its build."""
    for path in sorted((prefix / "conda-meta").glob(f"{name}-*.json")):
        record = json.loads(path.read_text())
        if record.get("name") == name and record.get("version") == version:
            return {key: record[key] for key in ("name", "version", "build", "channel")}
    return None


def trial(plan: dict, plan_dir: Path, source: Path, manifest: Path, cell: Path,
          npm: dict, version: str, timeout: int, *, automatic: bool = False) -> dict:
    cell.mkdir()
    shutil.copy2(manifest, cell / "package.json")
    npm_specs = [f"{name}@{pin}" for name, pin in npm.items()]
    if not run_logged(["npm", "install", "--ignore-scripts", "--no-audit", "--no-fund",
                       "--save-exact", *npm_specs], cell, cell / "npm.log", timeout):
        return {"status": "npm_setup_failed"}
    backend = plan.get("python_backend", "pypi")
    if backend == "conda":
        stanza = conda_trial_config(plan, cell, timeout)
        if stanza is None:
            return {"status": "python_setup_failed"}
    else:
        if not run_logged([sys.executable, "-m", "venv", str(cell / "env")],
                          cell, cell / "venv.log", timeout):
            return {"status": "python_setup_failed"}
        install = [str(cell / "env/bin/python"), "-m", "pip", "install"]
        if not automatic:
            install.append("--no-deps")
        stanza = {"vcs": "pypi", "cmd": shlex.join(install)}
    python = cell / "env/bin/python"
    prerequisites = plan.get("python_prerequisites", [])
    if backend == "pypi" and prerequisites and not run_logged(
        [str(python), "-m", "pip", "install", *prerequisites],
        cell, cell / "pip.log", timeout,
    ):
        return {"status": "python_setup_failed"}

    command = integration_command(plan["integration"], {
        "python": python, "source": source, "node_modules": cell / "node_modules",
        "artifacts": cell, "plan_dir": plan_dir,
    })
    if backend == "conda" and prerequisites:
        # Let Conda solve first, then install only the declared pip helpers.
        extras = shlex.join([str(python), "-m", "pip", "install", "--no-deps", *prerequisites])
        check = shlex.join([str(python), "-m", "pip", "check"])
        command = f"{extras} && {check} && {command}"
    if automatic:
        command = shlex.join([str(python), "-m", "pip", "check"]) + " && " + command
    config = {
        "packages": [{"name": plan["python_package"], "version": version, "hierarchy": 1, **stanza}],
        "run": f"cd {shlex.quote(str(source))} && {command}",
    }
    config_path = cell / "search.yaml"
    config_path.write_text(yaml.safe_dump(config, sort_keys=False))
    try:
        result = run_vclimb(config_path, version_only=False, timeout=timeout)
    except OSError as error:
        (cell / "runner-error.log").write_text(str(error) + "\n")
        return {"status": "runner_failed"}
    status = "passed" if result.success else "no_solution"
    metadata = {}
    if backend == "conda":
        recorded = run_logged(
            ["conda", "list", "--prefix", str(cell / "env"), "--explicit"],
            cell, cell / "conda-explicit.log", timeout,
        )
        try:
            candidate = conda_candidate_record(cell / "env", plan["python_package"], version)
        except (OSError, ValueError, KeyError) as error:
            (cell / "conda-record-error.log").write_text(str(error) + "\n")
            candidate = None
        if candidate is not None:
            metadata["conda_candidate"] = candidate
        if result.success:
            if candidate is None:
                status = "candidate_mismatch"
            elif not recorded:
                status = "manifest_failed"
    if result.timed_out:
        status = "timed_out"
    elif result.exit_code != 0:
        status = "runner_failed"
    return {"status": status, "vclimb_exit_code": result.exit_code, **metadata}


def cmd_joint(args) -> int:
    source, plan_path, output = (
        Path(value).resolve() for value in (args.target, args.plan, args.output_dir)
    )
    automatic = getattr(args, "auto", False)
    limit = getattr(args, "max_versions", 2)
    try:
        if not source.is_dir() or args.timeout <= 0:
            raise ValueError("target must be a local directory and timeout must be positive")
        if not 1 <= limit <= 4:
            raise ValueError("--max-versions must be between 1 and 4")
        plan = load_plan(plan_path, automatic=automatic)
        if plan.get("protocol") == "http-json":
            paths = component_paths(plan, source)
        else:
            manifest = (source / plan["npm_manifest"]).resolve()
            if not manifest.is_relative_to(source) or not manifest.is_file() or manifest.name != "package.json":
                raise ValueError("npm_manifest must select a package.json inside the target")
        if output.is_relative_to(source):
            raise ValueError("output must be separate from the target checkout")
        output.mkdir(parents=True, exist_ok=False)
    except (OSError, ValueError) as error:
        print(f"joint: {error}", file=sys.stderr)
        return 2

    if plan.get("protocol") == "http-json":
        return run_http_plan(plan, paths, output, args.timeout)

    if automatic:
        try:
            runtime = platform.python_version()
            python_versions = discover_python(
                plan["python_package"], plan.get("python_specifier", ""), runtime, args.timeout
            )[:limit]
            npm_candidates = discover_npm(manifest, plan["npm_packages"], args.timeout)[:limit]
            if not python_versions or not npm_candidates:
                raise ValueError("no eligible stable versions found in one or both registries")
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
            (output / "discovery-error.log").write_text(str(error) + "\n")
            print(f"joint discovery: {error}", file=sys.stderr)
            return 2
        plan.update(python_versions=python_versions, npm_candidates=npm_candidates)
        (output / "candidates.json").write_text(json.dumps({
            "ranking": "newest Python package first, then newest npm version",
            "python_runtime": runtime,
            "python_package": plan["python_package"],
            "python_specifier": plan.get("python_specifier", ""),
            "python_versions": python_versions,
            "npm_candidates": npm_candidates,
        }, indent=2) + "\n")
        print(f"Discovered {len(python_versions)} PyPI × {len(npm_candidates)} npm candidates", flush=True)

    backend = plan.get("python_backend", "pypi")
    if backend == "conda" and not shutil.which("conda"):
        print("joint: the Conda backend requires conda on PATH", file=sys.stderr)
        return 2
    analyze_repository(source).write_json(output / "repo_profile.json")
    print(f"CodeRevival profile: {output / 'repo_profile.json'}", flush=True)
    results = []
    if automatic:
        pairs = [(npm, version) for version in plan["python_versions"] for npm in plan["npm_candidates"]]
    else:
        pairs = [(npm, version) for npm in plan["npm_candidates"] for version in plan["python_versions"]]
    for npm, version in pairs:
        cell = output / f"trial-{len(results) + 1:02d}"
        print(f"VersionClimber trial {cell.name}: {plan['python_package']}=={version}, npm {npm}",
              flush=True)
        outcome = trial(plan, plan_path.parent, source, manifest, cell, npm, version, args.timeout,
                        automatic=automatic)
        row = {"python_version": version, "npm": npm, "artifacts": cell.name, **outcome}
        if backend == "conda":
            row["python_backend"] = backend
        results.append(row)
        pending = output / "results.tmp"
        pending.write_text(json.dumps(results, indent=2) + "\n")
        pending.replace(output / "results.json")
        print(f"  {outcome['status']} ({cell})", flush=True)
    if automatic:
        best = next((row for row in results if row["status"] == "passed"), None)
        (output / "best.json").write_text(json.dumps(best, indent=2) + "\n")
        if best is not None:
            print(f"Highest-ranked passing pair in the tested grid: {best}", flush=True)
        else:
            print("No pair passed in the tested grid", flush=True)
    return 0 if any(row["status"] == "passed" for row in results) else 1
