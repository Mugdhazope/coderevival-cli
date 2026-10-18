# Plan 2 — Test Report

**Date:** 2026-10-19  
**Scope:** Docker/`environment.yml` deliverables on climb success + git history fallback when HEAD `vclimb -v` fails  
**Docs:** Context7 Docker (`COPY`, `SHELL`, `conda env create` pattern)

---

## What shipped

| Module | Role |
|--------|------|
| `coderevival/deliverables.py` | `environment.yml` export + `Dockerfile.revival` + `.dockerignore` |
| `coderevival/history.py` | deepen shallow clone, dep-touching commit candidates, checkout/restore |
| `cli.py` revive | history retry loop; deliverables after success |
| `report.py` | `history` + Dockerfile in outputs |

### New flags

```text
--history-retries N   default 3 (0 = off)
--no-history          disable fallback
--no-docker           skip Dockerfile / env export
```

### Policy

1. **Success path:** after `-v` or `--full` win → write/refresh `environment.yml` + `Dockerfile.revival`  
2. **Fail path:** HEAD `-v` fail → deepen shallow clone → try older commits that touched deps → re-analyze + config + `-v` → on win keep that commit; else restore HEAD

---

## Tests

| Check | Result |
|-------|--------|
| streamlit `--full` | **success** + wrote `environment.yml` + `Dockerfile.revival` |
| snscrape `-v` | **partial** + Docker deliverables |
| deepen + candidates (streamlit) | shallow→deepened; 5+ commit SHAs |
| checkout older → analyze → restore HEAD | **PASS** |

### Dockerfile (Context7-aligned)

```dockerfile
FROM continuumio/miniconda3:latest
COPY environment.yml /tmp/environment.yml
RUN conda env create -f /tmp/environment.yml && conda clean -afy
COPY . .
SHELL ["conda", "run", "-n", "<env>", "/bin/bash", "-c"]
CMD ["conda", "run", "--no-capture-output", "-n", "<env>", "python", "--version"]
```

Build (optional local):

```bash
cd workspace/streamlit-streamlit-hello
docker build -f Dockerfile.revival -t coderevival-streamlit .
```

---

## Manual retest

```bash
conda activate vclimb
cd coderevival
pip install -e .

# Deliverables
python -m coderevival revive workspace/streamlit-streamlit-hello --full --timeout 1800
ls workspace/streamlit-streamlit-hello/{environment.yml,Dockerfile.revival}

# History (needs -v fail on HEAD — rare on streamlit; force with broken pin / --no-history off)
python -m coderevival revive <hard-repo> --history-retries 5 --timeout 600
```

---

## Left / not in Plan 2

- Nix deliverable  
- Auto `docker build` in CI  
- Multi-service compose revival  
- Repair loop / code patches  

Synced → `coderevival-clean/`.
