# Steps 8–9 — App validation + code repair

**Date:** 2026-10-19  
**Goal:** Stronger “does the app actually run?” proof + automatic safe code patches

---

## What shipped

| Module | Role |
|--------|------|
| `app_check.py` | Start Streamlit/Flask/FastAPI, HTTP probe, tear down |
| `repair.py` | Deterministic patches (`flask.ext`→`flask_`, `np.float`, `st.beta_*`, `collections.abc`, …) |
| `strengthen.py` | After climb: app check; on fail → patch → re-check; ensure web deps if `-v` only |
| Config / CLI | `--test-mode app`; auto cascade **CI → app → notebook → smoke** |

### Flags

```text
--test-mode app|auto|ci|smoke|custom
--no-app-check
--no-repair
--app-timeout SECONDS   (default 180)
```

---

## Results

| Repo | Command | Outcome |
|------|---------|---------|
| **streamlit-hello** | `--full --test-mode app` | **success / high** — full climb + HTTP 200 on Streamlit |
| **flask-boilerplate** | `--test-mode app` | **partial / medium** — `-v` OK + Flask HTTP check **passed** (no `--full`) |

Repair unit test: `flask.ext` / `np.float` / `st.beta_columns` patches apply correctly.

---

## What “strong” means now

1. **Step 8:** Not only `import pkg` — boots the real server and checks HTTP.  
2. **Step 9:** On failure logs / failed app check, applies **known safe** source fixes (backed up under `.coderevival_bak/`), then re-probes.  
3. Report records validation exit codes + any patches under `changes`.

**Still not:** LLM rewriting whole apps, fixing business logic, or non-Python stacks.

---

## Try it

```bash
conda activate vclimb
cd coderevival
pip install -e .

# Strongest streamlit path
python -m coderevival revive https://github.com/streamlit/streamlit-hello \
  --full --test-mode app --timeout 1800
# expect: Status success  Confidence high

# Flask app boot check
python -m coderevival revive repos/flask-boilerplate --test-mode app
```

Synced modules → `coderevival-clean/`.
