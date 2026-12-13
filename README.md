# CodeRevival


<img width="625" height="350" alt="image" src="https://github.com/user-attachments/assets/08cc3cdc-96e8-4b8f-a29f-b330c167d9a8" />

Autonomous repository revival tool for Python projects. Automatically analyzes GitHub repositories and generates VersionClimber configurations to find working dependency combinations.

## Installation

```bash
pip install -e .
```

## Quick Start

### 1. Analyze a Repository

```bash
python -m coderevival analyze <github-url>
```

**Output:**
- `repo_profile.json` - Machine-readable analysis
- `PHASE1_SUMMARY.md` - Human-readable summary

### 2. Generate VersionClimber Config

```bash
# Option 1: Generate from existing profile
python -m coderevival generate repo_profile.json

# Option 2: One-shot (analyze + generate)
python -m coderevival analyze <github-url> --generate-config
```

**Output:**
- `config.yaml` - Ready for VersionClimber

### 3. One-shot revive (analyze + config + vclimb -v + report)

```bash
python -m coderevival revive <github-url>
# Optional: --full   (full VersionClimber search; may take hours)
# Optional: --skip-vclimb
```

**Output:**
- `repo_profile.json`, `PHASE1_SUMMARY.md`, `config.yaml`
- `vclimb-v.log`
- `REVIVAL_REPORT.md`, `revival_log.json`

### 4. Run VersionClimber manually

```bash
vclimb --conf config.yaml -v  # Quick version check
vclimb --conf config.yaml     # Full search
```

## Features

### Smart Repository Analysis
- **Language detection**: Primary language and confidence markers
- **Dependency extraction**: From requirements.txt, pyproject.toml, environment.yml, setup.py
- **CI parsing**: Test commands and Python versions from GitHub Actions workflows
- **Test framework detection**: pytest, unittest, nose, etc.
- **Blocker identification**: DVC, secrets, heavy ML dependencies

### Intelligent Config Generation
- **Package selection**: Priority-based heuristics (scientific → web → specialized)
- **User priority**: `revival.yaml` or `--priority` / `--test-mode` / `--run`
- **Version discovery**: Extracts pinned versions from dependency files
- **VCS inference**: Automatically chooses conda vs pypi
- **Run command cascade**: CI → notebook → test framework → smoke import
- **pre: steps**: `pip install -e .` (root or nested package dirs)
- **Notebook auto-detection**: Adds notebook packages and execution commands
- **Multilang gate**: Detect JS/Go/Rust/Java manifests; VersionClimber only when Python deps exist
- **Deliverables (Plan 2)**: `environment.yml` + `Dockerfile.revival` after climb success
- **History fallback (Plan 2)**: If HEAD `vclimb -v` fails, deepen clone and retry older dep-touching commits
- **App validation (step 8)**: Boot Streamlit/Flask/FastAPI and HTTP-probe
- **Code repair (step 9)**: Deterministic patches from failure logs + retest

## CLI Commands

### `analyze`

Analyze a GitHub repository or local path.

```bash
python -m coderevival analyze <url|path> [options]

Options:
  --output-dir DIR        Output directory (default: workspace/)
  --depth N               Git clone depth (default: 1)
  --json-only             Skip PHASE1_SUMMARY.md generation
  --generate-config       Also generate config.yaml
  --profile PATH          Optional revival.yaml policy file
  --priority a,b,c        Package climb order override
  --test-mode MODE        auto | ci | smoke | custom
  --run 'CMD'             Custom oracle command
  --max-packages N        Cap packages climbed (default 5)
```

### `generate`

Generate VersionClimber config from repo_profile.json.

```bash
python -m coderevival generate <profile_path> [options]

Options:
  -o, --output PATH       Output path for config.yaml
  --profile / --priority / --test-mode / --run / --max-packages
                          Same policy flags as analyze
```

### `revive`

End-to-end: analyze → config.yaml → `vclimb -v` → Revival Report.

```bash
python -m coderevival revive <url|path> [options]

Options:
  --output-dir DIR        Clone/output directory (default: workspace/)
  --depth N               Git clone depth (default: 1)
  --full                  After -v succeeds, run full vclimb search
  --skip-vclimb           Skip VersionClimber; still write report
  --timeout SECONDS       Override timeout (default 600 for -v, 7200 for --full)
  --history-retries N     On -v fail, try N older dep commits (default 3)
  --no-history            Disable git history fallback
  --no-docker             Skip Dockerfile.revival / environment.yml
  --profile / --priority / --test-mode / --run / --max-packages
```

See `examples/revival.yaml`, `PLAN1_TEST_REPORT.md`, `PLAN2_TEST_REPORT.md`.

## Examples

### Example 1: Jupyter Notebook Project

```bash
python -m coderevival analyze https://github.com/pradal/ligo-binder --generate-config
```

**Generated config:**
- 8 packages: python, numpy, scipy, matplotlib, seaborn, notebook, nbconvert, h5py
- All from conda-forge
- Run command: `jupyter-nbconvert --execute index.ipynb`

### Example 2: Web Application

```bash
python -m coderevival analyze https://github.com/streamlit/streamlit-hello --generate-config
```

**Generated config:**
- 6 packages: python, numpy, pandas, streamlit, altair, pydeck
- Mix of conda (numpy, pandas) and pypi (streamlit, altair, pydeck)
- Run command: smoke import test

### Example 3: ML Project with Tests

```bash
python -m coderevival analyze https://github.com/user/ml-project --generate-config
```

**Generated config:**
- Packages with exact version pins from requirements.txt
- Run command from CI: `pytest src/tests -vv`
- Blockers flagged: DVC data requirements

## Architecture

### Phase 1: Repository Analysis
- Clone repository
- Detect languages, package managers, build systems
- Extract dependencies from multiple sources
- Parse CI workflows for test commands
- Identify blockers and external services

### Phase 2: Config Generation
- Select core packages (cap at 8)
- Infer VCS (conda vs pypi) per package
- Extract version pins (only exact ==)
- Generate run command using cascade logic
- Output VersionClimber-compatible YAML

### Phase 3: VersionClimber Integration
- Pass config to VersionClimber
- Run version discovery (`vclimb -v`)
- Execute full search for working environment
- Export environment on success

## Package Selection Logic

**Priority Tiers:**
1. Python (always included)
2. Core scientific: numpy, scipy, pandas, matplotlib, seaborn
3. Web frameworks: fastapi, flask, django, streamlit
4. Specialized: jupyter, notebook, nbconvert, h5py, pytorch, tensorflow

**Exclusions:** pytest, flake8, black, mypy, pylint (dev/test tools)

**Special Cases:**
- Auto-adds notebook packages when `.ipynb` files detected
- Caps at 8 packages for tractable search space

## Run Command Automation

**Priority Cascade:**
1. CI test command (from `.github/workflows/*.yml`)
2. Notebook execution (if `.ipynb` files found)
3. README run hints (test-related commands)
4. Detected test framework (pytest, unittest, nose)
5. Smoke import fallback

## Version Field Strategy

- **Exact pins (==)**: Included in config
- **Partial constraints (>=, ~=)**: Omitted (let VersionClimber search)
- **No version**: VersionClimber searches from latest

This prevents errors from non-existent version strings.

## Development

### Project Structure

```
coderevival/
├── coderevival/              # Main package
│   ├── __init__.py
│   ├── __main__.py
│   ├── analyze.py            # Phase 1 orchestration
│   ├── cli.py                # Command-line interface
│   ├── clone.py              # Git cloning logic
│   ├── config_generator.py   # Config YAML generation
│   ├── deps.py               # Dependency extraction
│   ├── profile.py            # RepoProfile data structures
│   ├── walk.py               # File tree walking
│   └── detectors/            # Detection modules
│       ├── languages.py
│       ├── package_managers.py
│       ├── build_systems.py
│       ├── tests.py
│       ├── ci.py
│       ├── readme.py
│       ├── runtime.py
│       └── blockers.py
├── pyproject.toml            # Package configuration
├── extract_deps.py           # Standalone dep extraction
├── tests/                    # Test repositories
└── README.md
```

### Running Tests

```bash
# Test on example repositories
python -m coderevival analyze https://github.com/pradal/ligo-binder --generate-config
python -m coderevival analyze https://github.com/streamlit/streamlit-hello --generate-config
```

## Requirements

- Python 3.11+
- PyYAML (required for `revival.yaml`)
- VersionClimber in conda env `vclimb` (for running generated configs)

## License

MIT

## Contributing

Contributions welcome! This project is under active development.

## Related Tools

- **VersionClimber**: Smart dependency version search tool
- **pip-tools**: Python dependency management
- **conda/mamba**: Package and environment management

### Repeat a Python/npm integration matrix

`coderevival joint CHECKOUT --plan PLAN.json --output-dir NEW_DIRECTORY`
evaluates a bounded set of paired environments and writes every trial to
`results.json`. The explicit JSON plan selects one PyPI package, its exact
`python_versions`, an `npm_manifest` path relative to the checkout,
`npm_candidates` as a list of package-to-exact-version objects, optional
`python_prerequisites`, and an `integration` argument list. The integration
command receives `{python}`, `{source}`, `{node_modules}`, `{artifacts}`, and
`{plan_dir}` substitutions. It runs from the checkout and must return nonzero
when the candidate fails.

By default, the runner uses the controller's Python version, a fresh virtual environment
and npm tree per trial, and VersionClimber to install and evaluate the specified
PyPI candidate. npm lifecycle scripts are disabled. This initial command
supports standalone npm manifests and exact version choices, with a maximum
of 24 trials. Run it against a trusted checkout and integration command.

Use `--auto` to discover candidates from PyPI and npm in place of explicit
version lists. In automatic mode, provide `python_package`, an optional
PEP 440 `python_specifier`, and `npm_packages` (a group that should share one
version). The command honors the selected npm manifest's ranges, checks PyPI
release metadata against the active interpreter, and tests the newest stable
candidates. `--max-versions` selects 1–4 versions per side (default 2).
The selection order prioritizes the Python package version, then the npm
version. `candidates.json` records the grid and `best.json` records its
highest-ranked passing pair, or null when no pair passed.

See the [python-react walkthrough](docs/joint-demo.md) for the example plans,
setup commands, experiment results, and current scope.

Use `"python_backend": "conda"` in an explicit plan to install the Python
candidate from Conda. Set `conda_channels` to a list of named channels and
`conda_python` to a Python minor or patch version. Each trial creates a separate
Conda prefix and VersionClimber installs the candidate there. The integration
command uses that prefix's Python. Conda builds and channels are recorded in
`conda-explicit.log`. PyPI remains the default and supports `--auto`.

### Test Go, Cargo, and Maven services together

Use a `"protocol": "http-json"` plan with ordered components, a JSON request,
and an expected response. `joint` resolves and builds each component from its
manifest, starts the services on loopback, and checks the response through
the chain. See the [HTTP/JSON demo](docs/joint-http-json.md) for commands,
test cases, and results.
