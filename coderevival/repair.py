"""Step 9: observe failure → apply known safe patches → retest.

Deterministic regex repairs (no LLM). Backs up originals under .coderevival_bak/.
"""

from __future__ import annotations

import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path

# (name, file_glob_hint, pattern, replacement, flags)
# Applied to .py files under repo (skip .git, venv, node_modules)
PATCH_RULES: list[tuple[str, re.Pattern[str], str]] = [
    (
        "flask_ext_to_flask_",
        re.compile(r"from\s+flask\.ext\.(\w+)\s+import"),
        r"from flask_\1 import",
    ),
    (
        "collections_abc_mapping",
        re.compile(r"from\s+collections\s+import\s+Mapping\b"),
        "from collections.abc import Mapping",
    ),
    (
        "collections_abc_mutable",
        re.compile(r"from\s+collections\s+import\s+MutableMapping\b"),
        "from collections.abc import MutableMapping",
    ),
    (
        "collections_abc_sequence",
        re.compile(r"from\s+collections\s+import\s+Sequence\b"),
        "from collections.abc import Sequence",
    ),
    (
        "imp_load_source_importlib",
        re.compile(r"\bimport\s+imp\b"),
        "import importlib.util as imp  # coderevival: was import imp",
    ),
    (
        "np_float_alias",
        re.compile(r"\bnp\.float\b"),
        "np.float64",
    ),
    (
        "np_int_alias",
        re.compile(r"\bnp\.int\b(?![\w.])"),
        "np.int_",
    ),
    (
        "streamlit_beta_columns",
        re.compile(r"\bst\.beta_columns\b"),
        "st.columns",
    ),
    (
        "streamlit_beta_expander",
        re.compile(r"\bst\.beta_expander\b"),
        "st.expander",
    ),
    (
        "streamlit_experimental_rerun",
        re.compile(r"\bst\.experimental_rerun\b"),
        "st.rerun",
    ),
    (
        "uvicorn_app_import_style",
        re.compile(r"uvicorn\.run\(\s*[\"']app:app[\"']"),
        'uvicorn.run("app:app"',
    ),
]


SKIP_DIRS = {
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    ".coderevival_bak",
    "dist",
    "build",
    ".tox",
}


@dataclass
class PatchApplication:
    rule: str
    path: str
    replacements: int


@dataclass
class RepairResult:
    applied: list[PatchApplication] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    log_hints: list[str] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return bool(self.applied)


def diagnose_log(text: str) -> list[str]:
    """Extract actionable error hints from vclimb / app-check logs."""
    hints: list[str] = []
    patterns = [
        (r"ModuleNotFoundError: No module named ['\"]([^'\"]+)['\"]", "missing_module"),
        (r"ImportError: cannot import name ['\"]([^'\"]+)['\"]", "bad_import"),
        (r"AttributeError: .*?(has no attribute ['\"]\w+['\"])", "attr_error"),
        (r"flask\.ext", "flask_ext"),
        (r"np\.float\b", "np_float"),
        (r"st\.beta_", "streamlit_beta"),
        (r"collections\.Mapping", "collections_mapping"),
    ]
    for pat, label in patterns:
        if re.search(pat, text):
            hints.append(label)
    # missing modules list
    for m in re.finditer(
        r"ModuleNotFoundError: No module named ['\"]([^'\"]+)['\"]", text
    ):
        hints.append(f"missing:{m.group(1)}")
    return list(dict.fromkeys(hints))


def _iter_py_files(root: Path, max_files: int = 400) -> list[Path]:
    out: list[Path] = []
    for p in root.rglob("*.py"):
        if any(part in SKIP_DIRS for part in p.parts):
            continue
        out.append(p)
        if len(out) >= max_files:
            break
    return out


def _backup(root: Path, rel: Path) -> None:
    bak_root = root / ".coderevival_bak"
    dest = bak_root / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    if not dest.exists():
        shutil.copy2(root / rel, dest)


def apply_known_patches(root: Path, *, hints: list[str] | None = None) -> RepairResult:
    """Apply deterministic patches to Python sources."""
    root = Path(root).resolve()
    result = RepairResult(log_hints=list(hints or []))
    # Optionally filter rules by hints
    active = list(PATCH_RULES)
    if hints:
        wanted: set[str] = set()
        mapping = {
            "flask_ext": "flask_ext_to_flask_",
            "np_float": "np_float_alias",
            "streamlit_beta": "streamlit_beta_columns",
            "collections_mapping": "collections_abc_mapping",
        }
        for h in hints:
            if h in mapping:
                wanted.add(mapping[h])
            if h.startswith("streamlit"):
                wanted.update(
                    {
                        "streamlit_beta_columns",
                        "streamlit_beta_expander",
                        "streamlit_experimental_rerun",
                    }
                )
        if wanted:
            active = [r for r in PATCH_RULES if r[0] in wanted] or active

    for path in _iter_py_files(root):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        original = text
        file_hits: list[PatchApplication] = []
        for name, pat, repl in active:
            new_text, n = pat.subn(repl, text)
            if n:
                text = new_text
                try:
                    rel = str(path.relative_to(root))
                except ValueError:
                    rel = str(path)
                file_hits.append(PatchApplication(name, rel, n))
        if text != original:
            try:
                rel = path.relative_to(root)
                _backup(root, rel)
                path.write_text(text, encoding="utf-8")
                result.applied.extend(file_hits)
            except OSError as e:
                result.skipped.append(f"{path}: {e}")

    return result


def repair_from_logs(root: Path, log_texts: list[str]) -> RepairResult:
    """Diagnose combined logs and apply patches."""
    blob = "\n".join(log_texts)
    hints = diagnose_log(blob)
    return apply_known_patches(root, hints=hints or None)
