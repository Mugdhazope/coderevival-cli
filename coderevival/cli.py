"""CLI for CodeRevival."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from coderevival.analyze import analyze_repository, write_outputs
from coderevival.clone import clone_github, resolve_local_path
from coderevival.config_generator import generate_config_to_file
from coderevival.deliverables import write_deliverables
from coderevival.history import (
    HistoryAttempt,
    HistoryResult,
    candidate_commits,
    checkout_commit,
    current_sha,
    deepen_history,
    restore_commit,
)
from coderevival.profile import RepoProfile
from coderevival.report import _now_iso, build_report, write_report_files
from coderevival.revival_profile import merge_overrides
from coderevival.runner import run_vclimb
from coderevival.strengthen import strengthen_revival


def _default_workspace() -> Path:
    return Path(__file__).resolve().parent.parent / "workspace"


def _resolve_target(target: str, workspace: Path, depth: int):
    if target.startswith("http://") or target.startswith("https://") or "github.com" in target:
        return clone_github(target, workspace, depth=depth)
    return resolve_local_path(target)


def _add_policy_flags(parser: argparse.ArgumentParser) -> None:
    """Shared --profile / --priority / --test-mode / --run flags."""
    parser.add_argument(
        "--profile",
        dest="revival_profile",
        default=None,
        help="Path to revival.yaml (packages, test_mode, run, max_packages)",
    )
    parser.add_argument(
        "--priority",
        default=None,
        help="Comma-separated package priority (overrides heuristics / profile list)",
    )
    parser.add_argument(
        "--test-mode",
        choices=["auto", "ci", "smoke", "custom", "app"],
        default=None,
        help="Oracle: auto (CI→app→notebook→smoke), ci, smoke, app, or custom (--run)",
    )
    parser.add_argument(
        "--run",
        dest="run_cmd",
        default=None,
        help="Custom run: command (sets test-mode=custom if not set)",
    )
    parser.add_argument(
        "--max-packages",
        type=int,
        default=None,
        help="Cap packages climbed (default: 5)",
    )


def _overrides_from_args(args: argparse.Namespace):
    return merge_overrides(
        profile_path=getattr(args, "revival_profile", None),
        priority=getattr(args, "priority", None),
        test_mode=getattr(args, "test_mode", None),
        run=getattr(args, "run_cmd", None),
        max_packages=getattr(args, "max_packages", None),
    )


def cmd_analyze(args: argparse.Namespace) -> int:
    target = args.target.strip()
    workspace = Path(args.output_dir)
    result = _resolve_target(target, workspace, args.depth)
    profile = analyze_repository(
        result.path, repo_url=result.repo_url, commit_sha=result.commit_sha
    )
    json_path, md_path = write_outputs(profile, json_only=args.json_only)

    print(f"Wrote {json_path}")
    if md_path:
        print(f"Wrote {md_path}")
    print(f"Primary language: {profile.languages.primary}")
    print(f"Python pipeline readiness: {profile.revival_readiness.python_pipeline}")
    if profile.ecosystems:
        print(f"Other ecosystems: {', '.join(e.id for e in profile.ecosystems)}")
    if profile.blockers:
        print(f"Blockers: {', '.join(profile.blockers)}")

    if args.generate_config:
        if profile.revival_readiness.python_pipeline == "unsupported":
            print(
                "Skipping config.yaml: Python VersionClimber unsupported for this repo.",
                file=sys.stderr,
            )
        else:
            overrides = _overrides_from_args(args)
            config_path, test_mode = generate_config_to_file(profile, overrides=overrides)
            print(f"Wrote {config_path} (test_mode={test_mode})")

    return 0


def cmd_generate(args: argparse.Namespace) -> int:
    """Generate config.yaml from existing repo_profile.json"""
    profile_path = Path(args.profile_path)

    if not profile_path.exists():
        print(f"Error: {profile_path} not found", file=sys.stderr)
        return 1

    try:
        profile = RepoProfile.from_json(profile_path)
    except Exception as e:
        print(f"Error reading profile: {e}", file=sys.stderr)
        return 1

    if profile.revival_readiness.python_pipeline == "unsupported":
        print(
            "Error: Python VersionClimber unsupported "
            f"(primary={profile.languages.primary}, ecosystems="
            f"{[e.id for e in profile.ecosystems]})",
            file=sys.stderr,
        )
        return 1

    overrides = _overrides_from_args(args)
    output_path = Path(args.output) if args.output else None
    config_path, test_mode = generate_config_to_file(profile, output_path, overrides=overrides)

    print(f"Generated: {config_path} (test_mode={test_mode})")
    print(
        f"Selected {len([line for line in config_path.read_text().splitlines() if '- name' in line])} packages"
    )
    if overrides.source != "heuristics":
        print(f"Policy source: {overrides.source}")

    return 0


def cmd_revive(args: argparse.Namespace) -> int:
    """analyze → config → vclimb -v [history retry] [→ full] → deliverables → report."""
    started_at = _now_iso()
    target = args.target.strip()
    workspace = Path(args.output_dir)
    result = _resolve_target(target, workspace, args.depth)
    repo_path = result.path

    profile = analyze_repository(
        repo_path, repo_url=result.repo_url, commit_sha=result.commit_sha
    )
    json_path, md_path = write_outputs(profile, json_only=False)
    print(f"Wrote {json_path}")
    if md_path:
        print(f"Wrote {md_path}")
    if profile.ecosystems:
        print(f"Other ecosystems: {', '.join(e.id for e in profile.ecosystems)}")

    unsupported = profile.revival_readiness.python_pipeline == "unsupported"
    overrides = _overrides_from_args(args)
    config_path = None
    test_mode = "n/a"
    history = HistoryResult(original_sha=current_sha(repo_path) or result.commit_sha)

    if unsupported:
        print(
            "Python VersionClimber unsupported — skipping config + vclimb. "
            "Ecosystems recorded in profile/report only."
        )
    else:
        config_path, test_mode = generate_config_to_file(profile, overrides=overrides)
        print(f"Wrote {config_path} (test_mode={test_mode})")

    v_result = None
    full_result = None
    skipped = bool(args.skip_vclimb) or unsupported
    allow_history = not getattr(args, "no_history", False)
    history_retries = int(getattr(args, "history_retries", 3) or 0)

    if unsupported:
        print("Skipping VersionClimber (unsupported language pipeline)")
    elif not skipped:
        timeout_v = args.timeout if args.timeout is not None else 600
        print(f"Running vclimb -v (timeout={timeout_v}s)…")
        try:
            v_result = run_vclimb(config_path, version_only=True, timeout=timeout_v)
        except FileNotFoundError as e:
            print(f"Error: {e}", file=sys.stderr)
            return 1
        print(
            f"vclimb -v exit={v_result.exit_code} "
            f"timed_out={v_result.timed_out} log={v_result.log_path}"
        )

        # Plan 2: if HEAD -v fails → deepen + try older dep-touching commits
        if (
            not v_result.success
            and allow_history
            and history_retries > 0
            and (repo_path / ".git").is_dir()
        ):
            print("vclimb -v failed on HEAD — trying git history fallback…")
            history.used = True
            if deepen_history(repo_path):
                history.deepened = True
                print("Deepened shallow clone for history search.")
            candidates = candidate_commits(repo_path, limit=history_retries)
            print(f"History candidates ({len(candidates)}): {[c[:8] for c in candidates]}")
            for sha in candidates:
                if not checkout_commit(repo_path, sha):
                    history.attempts.append(
                        HistoryAttempt(sha, False, note="checkout failed")
                    )
                    continue
                print(f"Retry at commit {sha[:12]}…")
                profile = analyze_repository(
                    repo_path, repo_url=result.repo_url, commit_sha=sha
                )
                write_outputs(profile, json_only=False)
                if profile.revival_readiness.python_pipeline == "unsupported":
                    history.attempts.append(
                        HistoryAttempt(sha, False, note="unsupported at commit")
                    )
                    continue
                config_path, test_mode = generate_config_to_file(
                    profile, overrides=overrides
                )
                try:
                    v_result = run_vclimb(
                        config_path, version_only=True, timeout=timeout_v
                    )
                except FileNotFoundError as e:
                    print(f"Error: {e}", file=sys.stderr)
                    restore_commit(repo_path, history.original_sha or sha)
                    return 1
                ok = bool(v_result.success)
                history.attempts.append(
                    HistoryAttempt(
                        sha,
                        ok,
                        note=f"vclimb -v exit={v_result.exit_code}",
                    )
                )
                print(
                    f"  → exit={v_result.exit_code} success={ok} "
                    f"log={v_result.log_path}"
                )
                if ok:
                    history.final_sha = sha
                    profile.commit_sha = sha
                    break
            else:
                # All failed — restore original HEAD
                if history.original_sha:
                    restore_commit(repo_path, history.original_sha)
                    print(f"Restored HEAD {history.original_sha[:12]}")

        if args.full and v_result is not None and v_result.success:
            timeout_full = args.timeout if args.timeout is not None else 7200
            print(f"Running full vclimb (timeout={timeout_full}s)…")
            full_result = run_vclimb(
                config_path, version_only=False, timeout=timeout_full
            )
            print(
                f"vclimb full exit={full_result.exit_code} "
                f"timed_out={full_result.timed_out} log={full_result.log_path}"
            )
        elif args.full and (v_result is None or not v_result.success):
            print("Skipping full search because vclimb -v did not succeed.")
    else:
        print("Skipping VersionClimber (--skip-vclimb)")

    # Steps 8–9: app validation + deterministic repair
    strengthen = None
    full_ok = full_result is not None and full_result.success
    v_ok = v_result is not None and v_result.success
    do_strengthen = (
        not skipped
        and not unsupported
        and not getattr(args, "no_app_check", False)
        and (full_ok or v_ok or (full_result is not None and not full_ok))
    )
    if do_strengthen:
        log_paths: list[Path] = []
        if v_result and v_result.log_path:
            log_paths.append(Path(v_result.log_path))
        if full_result and full_result.log_path:
            log_paths.append(Path(full_result.log_path))
        cap = repo_path / "vclimb-capture.log"
        if cap.is_file():
            log_paths.append(cap)
        print("Running app validation / repair strengthen…")
        strengthen = strengthen_revival(
            repo_path,
            log_paths=log_paths,
            force_app_check=not getattr(args, "no_app_check", False),
            allow_repair=not getattr(args, "no_repair", False),
            validation_timeout=int(getattr(args, "app_timeout", 180) or 180),
            config_path=config_path,
            # After -v-only, packages may not be installed yet — install web deps for probe
            ensure_deps=not full_ok,
        )
        if strengthen.validation:
            v = strengthen.validation
            print(f"App check: kind={v.kind} passed={v.passed} exit={v.exit_code}")
        if strengthen.repair and strengthen.repair.changed:
            print(f"Applied {len(strengthen.repair.applied)} patch hit(s)")
        if strengthen.revalidation:
            print(
                f"Re-check after repair: passed={strengthen.revalidation.passed} "
                f"exit={strengthen.revalidation.exit_code}"
            )
        # If full climb failed but repair applied, one more full attempt
        if (
            full_result is not None
            and not full_result.success
            and strengthen.repair
            and strengthen.repair.changed
            and config_path
            and not getattr(args, "no_repair", False)
        ):
            timeout_full = args.timeout if args.timeout is not None else 7200
            print("Re-running full vclimb after repair…")
            full_result = run_vclimb(
                config_path, version_only=False, timeout=timeout_full
            )
            print(
                f"vclimb full (post-repair) exit={full_result.exit_code} "
                f"success={full_result.success}"
            )
            full_ok = full_result.success

    # Plan 2 deliverables on climb success
    deliverables: dict[str, str | None] = {}
    if not getattr(args, "no_docker", False) and (full_ok or v_ok):
        deliverables = write_deliverables(repo_path, full_success=full_ok or v_ok)
        if deliverables.get("environment_yml"):
            print(f"Wrote {deliverables['environment_yml']}")
        if deliverables.get("dockerfile"):
            print(f"Wrote {deliverables['dockerfile']}")

    hist_dict = {
        "used": history.used,
        "original_sha": history.original_sha,
        "final_sha": history.final_sha or (current_sha(repo_path) if v_ok else None),
        "deepened": history.deepened,
        "attempts": [
            {"commit_sha": a.commit_sha, "success": a.success, "note": a.note}
            for a in history.attempts
        ],
    }

    report = build_report(
        profile,
        config_path,
        started_at=started_at,
        v_result=v_result,
        full_result=full_result,
        skipped_vclimb=skipped,
        overrides=overrides,
        resolved_test_mode=test_mode if test_mode != "n/a" else None,
        unsupported=unsupported,
        history=hist_dict if history.used else None,
        deliverables=deliverables,
        strengthen=strengthen,
    )
    out_dir = Path(profile.clone_path)
    md_report, json_report = write_report_files(report, out_dir)
    print(f"Wrote {md_report}")
    print(f"Wrote {json_report}")
    print(f"Status: {report['status']}  Confidence: {report['confidence']}")

    if report["status"] == "failed":
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="coderevival", description="CodeRevival repository tools")
    sub = parser.add_subparsers(dest="command", required=True)

    analyze_p = sub.add_parser("analyze", help="Phase 1: clone or scan repo and emit RepoProfile")
    analyze_p.add_argument("target", help="GitHub URL or local path to repository")
    analyze_p.add_argument(
        "--output-dir",
        default=str(_default_workspace()),
        help="Directory for git clones (default: coderevival/workspace)",
    )
    analyze_p.add_argument("--depth", type=int, default=1, help="Git clone depth (default: 1)")
    analyze_p.add_argument("--json-only", action="store_true", help="Write repo_profile.json only")
    analyze_p.add_argument(
        "--generate-config",
        action="store_true",
        help="Also generate config.yaml for VersionClimber",
    )
    _add_policy_flags(analyze_p)
    analyze_p.set_defaults(func=cmd_analyze)

    generate_p = sub.add_parser("generate", help="Generate config.yaml from repo_profile.json")
    generate_p.add_argument("profile_path", help="Path to repo_profile.json")
    generate_p.add_argument(
        "--output",
        "-o",
        help="Output path for config.yaml (default: same dir as profile)",
    )
    _add_policy_flags(generate_p)
    generate_p.set_defaults(func=cmd_generate)

    revive_p = sub.add_parser(
        "revive",
        help="Full pipeline: analyze → config.yaml → vclimb -v → Revival Report",
    )
    revive_p.add_argument("target", help="GitHub URL or local path to repository")
    revive_p.add_argument(
        "--output-dir",
        default=str(_default_workspace()),
        help="Directory for git clones (default: workspace/)",
    )
    revive_p.add_argument("--depth", type=int, default=1, help="Git clone depth (default: 1)")
    revive_p.add_argument(
        "--full",
        action="store_true",
        help="After successful -v, run full vclimb search (may take hours)",
    )
    revive_p.add_argument(
        "--skip-vclimb",
        action="store_true",
        help="Only analyze + generate config + report (no VersionClimber)",
    )
    revive_p.add_argument(
        "--timeout",
        type=int,
        default=None,
        help="Seconds timeout for vclimb (default: 600 for -v, 7200 for --full)",
    )
    revive_p.add_argument(
        "--history-retries",
        type=int,
        default=3,
        help="On -v fail: try N older dep-touching commits (default 3; 0=off)",
    )
    revive_p.add_argument(
        "--no-history",
        action="store_true",
        help="Disable git history fallback when HEAD vclimb -v fails",
    )
    revive_p.add_argument(
        "--no-docker",
        action="store_true",
        help="Skip Dockerfile.revival / environment.yml deliverables",
    )
    revive_p.add_argument(
        "--no-app-check",
        action="store_true",
        help="Skip post-climb app HTTP validation (step 8)",
    )
    revive_p.add_argument(
        "--no-repair",
        action="store_true",
        help="Skip deterministic code repair loop (step 9)",
    )
    revive_p.add_argument(
        "--app-timeout",
        type=int,
        default=180,
        help="Seconds for app boot+HTTP check (default 180)",
    )
    _add_policy_flags(revive_p)
    revive_p.set_defaults(func=cmd_revive)

    from coderevival.joint import cmd_joint

    joint_p = sub.add_parser("joint", help="Evaluate a bounded npm and Python integration matrix")
    joint_p.add_argument("target", help="Local repository checkout")
    joint_p.add_argument("--plan", required=True, help="JSON matrix and integration command")
    joint_p.add_argument("--output-dir", required=True, help="New directory for trial evidence")
    joint_p.add_argument("--timeout", type=int, default=180, help="Per-step timeout in seconds")
    joint_p.add_argument("--auto", action="store_true", help="Discover and rank npm/PyPI candidates")
    joint_p.add_argument("--max-versions", type=int, default=2, help="Auto candidates per side (1–4)")
    joint_p.set_defaults(func=cmd_joint)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
