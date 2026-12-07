"""Evaluate an explicit PyPI-by-npm matrix with a shared integration command."""

from __future__ import annotations

import json
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import yaml

from coderevival.analyze import analyze_repository
from coderevival.runner import run_vclimb

PACKAGE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
NPM_PACKAGE = re.compile(r"(?:@[a-z0-9._-]+/)?[a-z0-9][a-z0-9._-]*")
EXACT_VERSION = re.compile(r"[0-9]+(?:\.[0-9]+){1,}(?:[a-zA-Z0-9.+-]*)")


def load_plan(path: Path) -> dict:
    plan = json.loads(path.read_text())
    if not isinstance(plan, dict):
        raise ValueError("expected a JSON object")
    if not isinstance(plan.get("python_package"), str) or not PACKAGE.fullmatch(plan["python_package"]):
        raise ValueError("expected one PyPI package name")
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
          npm: dict, version: str, timeout: int) -> dict:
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
    config = {
        "packages": [{
            "name": plan["python_package"], "vcs": "pypi", "version": version,
            "hierarchy": 1, "cmd": shlex.join([str(python), "-m", "pip", "install", "--no-deps"]),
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
    try:
        if not source.is_dir() or args.timeout <= 0:
            raise ValueError("target must be a local directory and timeout must be positive")
        plan = load_plan(plan_path)
        manifest = (source / plan["npm_manifest"]).resolve()
        if not manifest.is_relative_to(source) or not manifest.is_file() or manifest.name != "package.json":
            raise ValueError("npm_manifest must select a package.json inside the target")
        if output.is_relative_to(source):
            raise ValueError("output must be separate from the target checkout")
        output.mkdir(parents=True, exist_ok=False)
    except (OSError, ValueError) as error:
        print(f"joint: {error}", file=sys.stderr)
        return 2

    analyze_repository(source).write_json(output / "repo_profile.json")
    print(f"CodeRevival profile: {output / 'repo_profile.json'}", flush=True)
    results = []
    for npm in plan["npm_candidates"]:
        for version in plan["python_versions"]:
            cell = output / f"trial-{len(results) + 1:02d}"
            print(f"VersionClimber trial {cell.name}: {plan['python_package']}=={version}, npm {npm}",
                  flush=True)
            outcome = trial(plan, plan_path.parent, source, manifest, cell, npm, version, args.timeout)
            results.append({"python_version": version, "npm": npm, "artifacts": cell.name, **outcome})
            pending = output / "results.tmp"
            pending.write_text(json.dumps(results, indent=2) + "\n")
            pending.replace(output / "results.json")
            print(f"  {outcome['status']} ({cell})", flush=True)
    return 0 if any(row["status"] == "passed" for row in results) else 1
