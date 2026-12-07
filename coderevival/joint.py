"""Evaluate an explicit PyPI-by-npm matrix with a shared integration command."""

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

from coderevival.analyze import analyze_repository
from coderevival.joint_discovery import discover_npm, discover_python
from coderevival.runner import run_vclimb

PACKAGE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
NPM_PACKAGE = re.compile(r"(?:@[a-z0-9._-]+/)?[a-z0-9][a-z0-9._-]*")
EXACT_VERSION = re.compile(r"[0-9]+(?:\.[0-9]+){1,}(?:[a-zA-Z0-9.+-]*)")


def load_plan(path: Path, *, automatic: bool = False) -> dict:
    plan = json.loads(path.read_text())
    if not isinstance(plan, dict):
        raise ValueError("expected a JSON object")
    if not isinstance(plan.get("python_package"), str) or not PACKAGE.fullmatch(plan["python_package"]):
        raise ValueError("expected one PyPI package name")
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


def trial(plan: dict, plan_dir: Path, source: Path, manifest: Path, cell: Path,
          npm: dict, version: str, timeout: int, *, automatic: bool = False) -> dict:
    cell.mkdir()
    shutil.copy2(manifest, cell / "package.json")
    npm_specs = [f"{name}@{pin}" for name, pin in npm.items()]
    if not run_logged(["npm", "install", "--ignore-scripts", "--no-audit", "--no-fund",
                       "--save-exact", *npm_specs], cell, cell / "npm.log", timeout):
        return {"status": "npm_setup_failed"}
    if not run_logged([sys.executable, "-m", "venv", str(cell / "env")],
                      cell, cell / "venv.log", timeout):
        return {"status": "python_setup_failed"}
    python = cell / "env/bin/python"
    prerequisites = plan.get("python_prerequisites", [])
    if prerequisites and not run_logged(
        [str(python), "-m", "pip", "install", *prerequisites],
        cell, cell / "pip.log", timeout,
    ):
        return {"status": "python_setup_failed"}

    command = integration_command(plan["integration"], {
        "python": python, "source": source, "node_modules": cell / "node_modules",
        "artifacts": cell, "plan_dir": plan_dir,
    })
    install = [str(python), "-m", "pip", "install"]
    if automatic:
        command = shlex.join([str(python), "-m", "pip", "check"]) + " && " + command
    else:
        install.append("--no-deps")
    config = {
        "packages": [{
            "name": plan["python_package"], "vcs": "pypi", "version": version,
            "hierarchy": 1, "cmd": shlex.join(install),
        }],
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
    if result.timed_out:
        status = "timed_out"
    elif result.exit_code != 0:
        status = "runner_failed"
    return {"status": status, "vclimb_exit_code": result.exit_code}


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
        manifest = (source / plan["npm_manifest"]).resolve()
        if not manifest.is_relative_to(source) or not manifest.is_file() or manifest.name != "package.json":
            raise ValueError("npm_manifest must select a package.json inside the target")
        if output.is_relative_to(source):
            raise ValueError("output must be separate from the target checkout")
        output.mkdir(parents=True, exist_ok=False)
    except (OSError, ValueError) as error:
        print(f"joint: {error}", file=sys.stderr)
        return 2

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
        results.append({"python_version": version, "npm": npm, "artifacts": cell.name, **outcome})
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
