"""Plan 2: git history fallback when HEAD vclimb -v fails."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass, field
from pathlib import Path

DEP_PATHS = (
    "requirements.txt",
    "requirements-dev.txt",
    "environment.yml",
    "environment.yaml",
    "pyproject.toml",
    "setup.py",
    "setup.cfg",
)


@dataclass
class HistoryAttempt:
    commit_sha: str
    success: bool
    note: str = ""


@dataclass
class HistoryResult:
    used: bool = False
    original_sha: str | None = None
    final_sha: str | None = None
    attempts: list[HistoryAttempt] = field(default_factory=list)
    deepened: bool = False


def _git(repo: Path, *args: str, timeout: int = 120) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=False,
        timeout=timeout,
    )


def current_sha(repo: Path) -> str | None:
    r = _git(repo, "rev-parse", "HEAD")
    return r.stdout.strip() if r.returncode == 0 else None


def is_shallow(repo: Path) -> bool:
    r = _git(repo, "rev-parse", "--is-shallow-repository")
    return r.returncode == 0 and r.stdout.strip() == "true"


def deepen_history(repo: Path, deepen: int = 50) -> bool:
    """Fetch more commits when clone was --depth 1."""
    if not is_shallow(repo):
        return False
    # Prefer deepen; fall back to unshallow
    r = _git(repo, "fetch", f"--deepen={deepen}", "origin", timeout=300)
    if r.returncode == 0:
        return True
    r2 = _git(repo, "fetch", "--unshallow", "origin", timeout=600)
    return r2.returncode == 0


def candidate_commits(repo: Path, limit: int = 8) -> list[str]:
    """
    Commits that touched dependency manifests (newest first), skip HEAD.
    Also include annotated/lightweight tags as anchors.
    """
    head = current_sha(repo)
    seen: set[str] = set()
    out: list[str] = []

    # Tags (often = releases)
    tags = _git(repo, "tag", "--sort=-creatordate")
    if tags.returncode == 0:
        for tag in tags.stdout.splitlines():
            tag = tag.strip()
            if not tag:
                continue
            sha_r = _git(repo, "rev-list", "-n", "1", tag)
            if sha_r.returncode != 0:
                continue
            sha = sha_r.stdout.strip()
            if sha and sha != head and sha not in seen:
                seen.add(sha)
                out.append(sha)
            if len(out) >= limit:
                return out

    # git log on paths (works even if file missing in HEAD — still searches history)
    r = _git(
        repo,
        "log",
        "--pretty=%H",
        f"-n{limit * 3}",
        "--",
        *DEP_PATHS,
        timeout=180,
    )
    if r.returncode == 0:
        for sha in r.stdout.splitlines():
            sha = sha.strip()
            if not sha or sha == head or sha in seen:
                continue
            seen.add(sha)
            out.append(sha)
            if len(out) >= limit:
                break

    # Fallback: recent commits on default branch
    if len(out) < limit:
        r2 = _git(repo, "log", "--pretty=%H", f"-n{limit + 1}")
        if r2.returncode == 0:
            for sha in r2.stdout.splitlines():
                sha = sha.strip()
                if not sha or sha == head or sha in seen:
                    continue
                seen.add(sha)
                out.append(sha)
                if len(out) >= limit:
                    break

    return out[:limit]


def checkout_commit(repo: Path, sha: str) -> bool:
    r = _git(repo, "checkout", "--force", sha, timeout=120)
    return r.returncode == 0


def restore_commit(repo: Path, sha: str) -> bool:
    """Return tree to original SHA (detached or branch)."""
    if not sha:
        return False
    # Try previous branch tip first
    r = _git(repo, "symbolic-ref", "-q", "HEAD")
    # detached after our checkouts — reset to sha
    r2 = _git(repo, "checkout", "--force", sha, timeout=120)
    return r2.returncode == 0
