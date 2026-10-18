"""Generate Revival Report (markdown + JSON) from a revival run."""

from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from coderevival.profile import RepoProfile
from coderevival.revival_profile import RevivalOverrides
from coderevival.runner import VClimbResult

BLOCKING = {"dvc_data", "ci_secrets", "ci_secrets_aws"}


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _packages_from_config(config_path: Path) -> list[str]:
    names: list[str] = []
    for line in config_path.read_text(encoding="utf-8", errors="replace").splitlines():
        m = re.match(r"\s*-\s*name\s*:\s*(\S+)", line)
        if m:
            names.append(m.group(1))
    return names


def _run_commands_from_config(config_path: Path) -> list[str]:
    lines = config_path.read_text(encoding="utf-8", errors="replace").splitlines()
    cmds: list[str] = []
    in_run = False
    for line in lines:
        if line.strip().startswith("run:"):
            in_run = True
            continue
        if in_run:
            if line.startswith("    - "):
                cmds.append(line[6:].strip())
            elif line.strip() and not line.startswith(" "):
                break
    return cmds


def _infer_test_mode(run_cmds: list[str]) -> str:
    joined = " ".join(run_cmds).lower()
    if "coderevival_app_check" in joined or "app_check" in joined:
        return "app_check"
    if "pytest" in joined or "unittest" in joined:
        return "ci_test"
    if "nbconvert" in joined or "jupyter" in joined:
        return "notebook"
    if "import " in joined or "python -c" in joined:
        return "smoke_import"
    return "custom"


def build_report(
    profile: RepoProfile,
    config_path: Path | None,
    *,
    started_at: str,
    finished_at: str | None = None,
    v_result: VClimbResult | None = None,
    full_result: VClimbResult | None = None,
    skipped_vclimb: bool = False,
    overrides: RevivalOverrides | None = None,
    resolved_test_mode: str | None = None,
    unsupported: bool = False,
    history: dict[str, Any] | None = None,
    deliverables: dict[str, str | None] | None = None,
    strengthen: Any = None,
) -> dict[str, Any]:
    """Build machine-readable revival log dict (roadmap schema)."""
    packages = _packages_from_config(config_path) if config_path and config_path.is_file() else []
    run_cmds = _run_commands_from_config(config_path) if config_path and config_path.is_file() else []
    test_mode = resolved_test_mode or (_infer_test_mode(run_cmds) if run_cmds else "n/a")
    blockers = list(profile.blockers)
    hard_block = bool(set(blockers) & BLOCKING)
    eco_ids = [e.id for e in profile.ecosystems]
    history = history or {}
    deliverables = deliverables or {}

    actions: list[dict[str, Any]] = []
    if v_result is not None:
        actions.append(
            {
                "tool": "vclimb",
                "args": v_result.cmd,
                "log_path": str(v_result.log_path) if v_result.log_path else None,
                "exit_code": v_result.exit_code,
                "timed_out": v_result.timed_out,
            }
        )
    if full_result is not None:
        actions.append(
            {
                "tool": "vclimb",
                "args": full_result.cmd,
                "log_path": str(full_result.log_path) if full_result.log_path else None,
                "exit_code": full_result.exit_code,
                "timed_out": full_result.timed_out,
            }
        )
    for att in history.get("attempts") or []:
        actions.append(
            {
                "tool": "git_history_retry",
                "args": [att.get("commit_sha")],
                "log_path": None,
                "exit_code": 0 if att.get("success") else 1,
                "timed_out": False,
                "note": att.get("note"),
            }
        )

    validation = [{"command": c, "exit_code": None, "passed": None} for c in run_cmds]
    changes: list[dict[str, Any]] = []

    # Merge strengthen (app check + repair)
    app_passed: bool | None = None
    if strengthen is not None:
        for label, vr in (
            ("app_check", getattr(strengthen, "validation", None)),
            ("app_recheck", getattr(strengthen, "revalidation", None)),
        ):
            if vr is None:
                continue
            validation.append(
                {
                    "command": vr.command,
                    "exit_code": vr.exit_code,
                    "passed": vr.passed,
                    "kind": vr.kind,
                    "detail": (vr.detail or "")[:500],
                    "phase": label,
                }
            )
            if label == "app_check" or (label == "app_recheck" and vr.passed):
                app_passed = vr.passed if app_passed is not False else app_passed
            if label == "app_recheck":
                app_passed = vr.passed
        changes.extend(getattr(strengthen, "changes", None) or [])

    # Status / confidence
    if unsupported:
        status = "unsupported"
        confidence = "low"
        limitations = [
            "No Python VersionClimber pipeline for this repo",
            "Non-Python ecosystems recorded only (no npm/cargo/go climber)",
        ]
    elif skipped_vclimb:
        status = "partial"
        confidence = "low"
        limitations = ["VersionClimber skipped (--skip-vclimb)"]
    elif v_result is None:
        status = "failed"
        confidence = "low"
        limitations = ["VersionClimber did not run"]
    elif not v_result.success:
        status = "failed"
        confidence = "low"
        limitations = ["vclimb -v failed or timed out"]
        if history.get("used"):
            limitations.append(
                f"Git history retries exhausted "
                f"({len(history.get('attempts') or [])} commits tried)"
            )
    elif full_result is not None:
        if full_result.success:
            status = "success"
            if test_mode in ("app_check", "ci_test", "notebook", "custom"):
                confidence = "high"
            else:
                confidence = "medium"
            limitations = []
        else:
            status = "failed"
            confidence = "medium" if not hard_block else "low"
            limitations = ["Full vclimb search failed or timed out"]
    else:
        # -v only
        if hard_block:
            status = "blocked"
            confidence = "low"
            limitations = [f"Blockers present: {', '.join(sorted(set(blockers) & BLOCKING))}"]
        else:
            status = "partial"
            confidence = "medium" if test_mode in ("ci_test", "notebook", "custom", "app_check") else "low"
            limitations = ["Only vclimb -v ran; full search not executed"]

    # App check can raise or lower confidence / status nuance
    if app_passed is True and status == "success":
        confidence = "high"
        limitations = [lim for lim in limitations if "Smoke test only" not in lim]
    elif app_passed is True and status == "partial":
        confidence = "medium"
        limitations.append("App HTTP check passed; full search not executed")
    elif app_passed is False and status in ("success", "partial"):
        status = "partial"
        confidence = "low"
        limitations.append("App HTTP validation failed after climb")

    if test_mode == "smoke_import" and status != "unsupported" and app_passed is not True:
        if "Smoke test only" not in " ".join(limitations):
            limitations.append("Smoke test only; app/server not started")

    if eco_ids and status != "unsupported":
        limitations.append(
            f"Also detected non-Python ecosystems ({', '.join(eco_ids)}); not climbed"
        )

    # Cap confidence when smoke-only without app proof
    if test_mode == "smoke_import" and confidence == "high" and app_passed is not True:
        confidence = "medium"

    if history.get("used") and history.get("final_sha") and status in ("success", "partial"):
        limitations.append(
            f"Revived at historical commit {history.get('final_sha')[:12]} "
            f"(HEAD was {str(history.get('original_sha') or '')[:12]})"
        )

    autonomy = "heuristics"
    if overrides and overrides.source != "heuristics":
        autonomy = overrides.source

    env_yml = deliverables.get("environment_yml")
    if not env_yml and config_path:
        cand = config_path.parent / "environment.yml"
        env_yml = str(cand) if cand.is_file() else None
    dockerfile = deliverables.get("dockerfile")

    commit_sha = history.get("final_sha") or profile.commit_sha

    report: dict[str, Any] = {
        "revival_id": str(uuid.uuid4()),
        "repo_url": profile.repo_url,
        "commit_sha": commit_sha,
        "started_at": started_at,
        "finished_at": finished_at or _now_iso(),
        "status": status,
        "confidence": confidence,
        "detected": {
            "languages": [profile.languages.primary]
            + [e.id for e in profile.languages.detected if e.id != profile.languages.primary],
            "dependency_files": [df.path for df in profile.python.dependency_files],
            "ecosystems": [
                {"id": e.id, "files": e.files, "package_count": len(e.packages)}
                for e in profile.ecosystems
            ],
            "python_version_hint": (
                profile.python.ci_python_versions[0]
                if profile.python.ci_python_versions
                else profile.python.requires_python
            ),
            "ci_test_command": profile.python.ci_test_command,
            "blockers": blockers,
        },
        "policy": {
            "autonomy_mode": autonomy,
            "packages_climbed": packages,
            "test_mode": test_mode,
            "priority_packages": overrides.packages if overrides else None,
        },
        "history": history or None,
        "actions": actions,
        "validation": validation,
        "changes": changes,
        "outputs": {
            "config_yaml": str(config_path) if config_path else None,
            "environment_yml": env_yml,
            "dockerfile": dockerfile,
            "revival_report_md": "REVIVAL_REPORT.md",
            "revival_log_json": "revival_log.json",
        },
        "limitations": limitations,
    }
    return report


def write_revival_report_md(report: dict[str, Any], path: Path) -> None:
    """Human-readable Revival Report."""
    status = report["status"]
    conf = report["confidence"]
    det = report["detected"]
    pol = report["policy"]
    ecos = det.get("ecosystems") or []
    eco_line = ", ".join(
        f"{e.get('id')}({e.get('package_count', 0)} pkgs)" for e in ecos
    ) or "(none)"
    lines = [
        f"# Revival Report",
        "",
        f"- **Revival ID:** `{report['revival_id']}`",
        f"- **Repo:** {report.get('repo_url') or '(local)'}",
        f"- **Commit:** `{report.get('commit_sha') or 'unknown'}`",
        f"- **Started:** {report['started_at']}",
        f"- **Finished:** {report['finished_at']}",
        f"- **Status:** {status}",
        f"- **Confidence:** {conf}",
        "",
        "## Detected",
        f"- **Languages:** {', '.join(det.get('languages') or [])}",
        f"- **Dependency files:** {', '.join(det.get('dependency_files') or []) or '(none)'}",
        f"- **Other ecosystems:** {eco_line}",
        f"- **Python hint:** {det.get('python_version_hint') or '(none)'}",
        f"- **CI test command:** `{det.get('ci_test_command') or '(none)'}`",
        f"- **Blockers:** {', '.join(det.get('blockers') or []) or '(none)'}",
        "",
        "## Policy",
        f"- **Autonomy:** {pol.get('autonomy_mode')}",
        f"- **Packages climbed:** {', '.join(pol.get('packages_climbed') or []) or '(none)'}",
        f"- **Priority override:** {', '.join(pol.get('priority_packages') or []) or '(none)'}",
        f"- **Test mode:** {pol.get('test_mode')}",
        "",
        "## Actions",
    ]
    if report.get("actions"):
        for a in report["actions"]:
            lines.append(
                f"- `{a.get('tool')}` exit={a.get('exit_code')} "
                f"log=`{a.get('log_path') or 'n/a'}`"
            )
            lines.append(f"  - args: `{' '.join(str(x) for x in (a.get('args') or []))}`")
    else:
        lines.append("- (none)")

    lines.extend(["", "## Validation (oracle commands)"])
    vals = report.get("validation") or []
    if vals:
        for v in vals:
            lines.append(f"- `{v.get('command')}`")
    else:
        lines.append("- (none)")

    hist = report.get("history") or {}
    if hist.get("used"):
        lines.extend(
            [
                "",
                "## Git history fallback",
                f"- **Original HEAD:** `{hist.get('original_sha') or 'unknown'}`",
                f"- **Final commit:** `{hist.get('final_sha') or 'unknown'}`",
                f"- **Deepened shallow clone:** {hist.get('deepened')}",
                f"- **Attempts:** {len(hist.get('attempts') or [])}",
            ]
        )
        for att in hist.get("attempts") or []:
            ok = "ok" if att.get("success") else "fail"
            lines.append(f"  - `{att.get('commit_sha')}` → {ok}: {att.get('note') or ''}")

    lines.extend(["", "## Outputs"])
    outs = report.get("outputs") or {}
    lines.append(f"- config: `{outs.get('config_yaml') or '(none)'}`")
    lines.append(f"- environment.yml: `{outs.get('environment_yml') or '(not created)'}`")
    lines.append(f"- Dockerfile: `{outs.get('dockerfile') or '(not created)'}`")
    lines.append(f"- report: `{outs.get('revival_report_md')}`")
    lines.append(f"- log JSON: `{outs.get('revival_log_json')}`")

    lines.extend(["", "## Limitations"])
    lims = report.get("limitations") or []
    if lims:
        for lim in lims:
            lines.append(f"- {lim}")
    else:
        lines.append("- (none)")

    lines.extend(["", "## Changes"])
    ch = report.get("changes") or []
    if ch:
        for c in ch:
            lines.append(
                f"- patch `{c.get('rule')}` on `{c.get('path')}` "
                f"({c.get('replacements')} replacement(s))"
            )
    else:
        lines.append("- (none — or history checkout only)")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_report_files(report: dict[str, Any], out_dir: Path) -> tuple[Path, Path]:
    """Write REVIVAL_REPORT.md and revival_log.json into out_dir."""
    out_dir = Path(out_dir)
    md_path = out_dir / "REVIVAL_REPORT.md"
    json_path = out_dir / "revival_log.json"
    write_revival_report_md(report, md_path)
    json_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return md_path, json_path
