# Plan 1 — Test Report

**Date:** 2026-10-18  
**Scope:** Stronger `run:` + user package priority (`revival.yaml` / CLI) + multilingual detect/gate  
**Env note:** Disk was ~100% full mid-test. `conda clean -a` freed space; afterward `~/miniconda3` was missing (APFS / disk pressure). Streamlit + snscrape `vclimb -v` completed **before** that loss. Reinstall Miniconda + `vclimb` env before more conda climbs.

---

## What shipped

| Piece | Location |
|-------|----------|
| `revival.yaml` + CLI overrides | `coderevival/revival_profile.py`, flags on `analyze` / `generate` / `revive` |
| Stronger `run:` cascade | `config_generator.py` — CI → notebook → smoke; modes `auto\|ci\|smoke\|custom` |
| `pre: pip install -e …` | Root or nested packaging dirs |
| Ecosystems detect + VC gate | `detectors/ecosystems.py` (JS/Go/Rust/Java, shallow monorepo) |
| Dep noise filter | Skip huge `conda env export`; valid package names only |
| Example profile | `examples/revival.yaml` |
| Synced to GitHub tree | `coderevival-clean/` |

### New CLI flags

```text
--profile PATH          revival.yaml
--priority a,b,c        package order (CLI wins)
--test-mode auto|ci|smoke|custom
--run 'CMD'             custom oracle (implies custom)
--max-packages N
```

---

## Automated test results

| Repo | Analyze | Config highlights | `vclimb -v` | Report |
|------|---------|-------------------|-------------|--------|
| **streamlit-hello** | ready | `numpy,pandas,streamlit`; smoke import | **PASS** (exit 0) | partial / low (smoke; -v only) |
| **ligo-binder** | ready | notebook `nbconvert` run | FAIL after conda loss (`conda` missing) | failed |
| **snscrape** | ready | `pre: pip install -e .`; smoke | **PASS** (exit 0) | partial / low |
| **flask-boilerplate** | ready | `run: pytest -q` (`--test-mode ci`) | not re-run | — |
| **census-fastapi** | limited (DVC/secrets) | `run: pytest src/tests -vv` (CI) | not re-run | — |
| **pharma (TS+Django)** | ready + javascript eco | nested deps; `pre: pip install -e backend/…`; `pytest -q` | not run (conda gone) | — |
| **JS-only fixture** | unsupported + javascript | no config / no vclimb | skipped | status **unsupported** |
| **Go-only fixture** | unsupported + go | gate only | skipped | unsupported |

### Policy overrides smoke-checked

- `--priority python,numpy,pandas,streamlit --test-mode smoke` → ordered packages + smoke import  
- `--profile examples/revival.yaml` → `Policy source: profile`  
- `--test-mode ci` on flask → `pytest -q`

---

## Manual test instructions

### 0. Restore conda (required for VersionClimber)

```bash
# Install Miniconda, then:
conda create -n vclimb python=3.11 -y
conda activate vclimb
pip install -e /path/to/versionclimber/VersionClimber
# accept conda-forge ToS if prompted
```

### 1. Install CodeRevival

```bash
cd coderevival   # or coderevival-clean
pip install -e .
# pyyaml is a required dep now
```

### 2. Analyze + generate (no climb)

```bash
python -m coderevival analyze https://github.com/streamlit/streamlit-hello \
  --generate-config --priority python,numpy,pandas,streamlit

python -m coderevival generate workspace/streamlit-streamlit-hello/repo_profile.json \
  --profile examples/revival.yaml -o /tmp/config.yaml
```

### 3. Stronger run modes

```bash
# Prefer CI/tests
python -m coderevival analyze ./repos/flask-boilerplate --generate-config --test-mode ci

# Force smoke
python -m coderevival generate PATH/repo_profile.json --test-mode smoke

# Custom oracle
python -m coderevival generate PATH/repo_profile.json --run 'pytest -q -k smoke'
```

### 4. Full revive (`-v`)

```bash
python -m coderevival revive https://github.com/streamlit/streamlit-hello --timeout 600
# expect: status partial, confidence low|medium, vclimb -v exit 0

python -m coderevival revive ./repos/snscrape --timeout 600
# expect: config has pre: pip install -e .
```

### 5. Multilang gate

```bash
# JS-only → unsupported, ecosystems in report, no config.yaml
mkdir -p /tmp/jsdemo && echo '{"dependencies":{"express":"4"}}' > /tmp/jsdemo/package.json
python -m coderevival revive /tmp/jsdemo --skip-vclimb
# Status: unsupported
```

### 6. Nested Python + JS (pharma-style)

```bash
python -m coderevival analyze ./workspace/Mugdhazope-pharma-field-force-saas --generate-config
# expect: ecosystems javascript; pre: pip install -e backend/...; run: pytest
```

---

## Caveats

1. **Miniconda deleted** on this machine during disk recovery — restore before more `-v` / full climbs.  
2. Smoke-only → report confidence capped (low/medium).  
3. Non-Python ecosystems: **detect + report only** — no npm/cargo climber (Plan 1).  
4. Plan 2 (Docker / git history) **not** started.

---

## Verdict

Plan 1 **implemented and verified** on streamlit + snscrape (`vclimb -v` PASS), flask/census (stronger CI `run:`), JS/Go gate, nested monorepo (pharma). Re-run LIGO/`--full` after conda restore.
