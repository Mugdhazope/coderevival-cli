# CodeRevival joint command and python-react demo

CodeRevival can inspect a repository and generate a Python dependency plan. It also has ecosystem-specific runners, including an npm runner. A mixed project can still fail where the languages meet even if each side installs. The `joint` command evaluates explicitly selected Python and npm versions with one integration command and preserves the outcome of every trial.

## The project and the integration test

The demonstration uses [python-react at ce571b5](https://github.com/markfinger/python-react/tree/ce571b56c210e728a54cf88366ebdcabbb943f8d), a June 2023 snapshot of a library that renders React components on a Node server. The Python code uses `requests` to send a component path and its props over localhost HTTP. Node renders the component and returns HTML or an error. The upstream tests exercise the result, including JavaScript and JSX components, props, nested components, and JavaScript errors returned to Python.

The selected dependencies are `requests` from PyPI and matched versions of `react` and `react-dom` from npm. The repository's historical requirements include `requests 2.7.0` and its npm manifest declares React 0.14. React 19.2.0 is an explicit probe beyond the declared range. The runtime used for the recorded experiment was Python 3.11.9, Node 22.16.0, and npm 10.9.2 on macOS. VersionClimber was at [0fc03f6](https://github.com/VersionClimber/VersionClimber/tree/0fc03f64db68dbb477f612dd04403f50be31ced0).

## Run the example

From the CodeRevival checkout, use a Python 3.11+ environment with CodeRevival's dependencies installed, and make `node`, `npm`, and `vclimb` available. If Conda is on PATH, CodeRevival's existing runner prefers the Conda environment named `vclimb`. Registry and GitHub access are needed for the commands below.

```sh
python -m pip install 'pyyaml>=6' 'packaging>=23'
work="$(mktemp -d)"
git clone https://github.com/markfinger/python-react.git "$work/source"
git -C "$work/source" checkout --detach ce571b56c210e728a54cf88366ebdcabbb943f8d
python -m coderevival joint "$work/source" \
  --plan examples/python-react/joint-plan.json \
  --output-dir "$work/results"
cat "$work/results/trial-02/oracle.json"
git -C "$work/source" diff --exit-code HEAD
```

The source must be a local checkout. The output directory must be new and outside that checkout. stdout identifies each trial and its verdict. Inspect `results.json` for the full matrix and the trial folders for generated YAML, npm lockfiles, installation logs, VersionClimber logs, and the oracle report. The command exits zero if at least one pair succeeds. Keep the logs to see which of the other pairs failed and why.

## Let CodeRevival choose the versions

From the same checkout, use the same pinned source and a separate output directory:

```sh
python -m coderevival joint "$work/source" --auto \
  --plan examples/python-react/auto-plan.json \
  --output-dir "$work/auto-results"
cat "$work/auto-results/candidates.json"
cat "$work/auto-results/best.json"
```

The automatic plan names the packages and integration command. Its Python
constraint (`requests>=2.5.0`) comes from the project's runtime requirement
in `setup.py`. The plan has no lists of candidate versions. The npm lookup
uses the ranges from the selected `package.json` and chooses shared stable
versions for the named React and ReactDOM packages. PyPI candidates require
a non-yanked release file compatible with the active Python according to its
published Python requirement. pip resolves Python dependencies for each
automatic candidate and runs `pip check` before the integration command.

The default grid takes the two newest eligible versions on each side. The
command ranks by newest `requests` first, then by newest matching React pair.
It tests the whole grid and writes the first passing row in that ranking to
`best.json`. This is the best passing pair found within the tested policy
and budget. Registry contents and the runtime can change candidate selection.
The user still selects the packages, optional Python constraint, and the
integration check. npm packages in one group must share the same version.

The automatic demo discovered requests **2.34.2 and 2.34.1**, and matched
React/ReactDOM **0.14.10 and 0.14.9**, on Python 3.11.9. The ranking selected
**requests 2.34.2 + React/ReactDOM 0.14.10**, which passed **8 of 8 live HTTP
tests**. The 12-test rendering module still had its one mocked timeout
assertion failure. The explicit plan below is useful for showing deliberately
incompatible versions, including the out-of-range React 19 upgrade probe.

## How it works

1. The JSON plan selects a repository-relative npm manifest, one PyPI package, a list of exact versions for that package, matched npm candidate sets, optional fixed Python prerequisites, and the integration command's arguments. CodeRevival validates the plan and limits the grid to 24 trials.
2. The analyzer records its repository profile. The explicit manifest and package choices define the experiment. This matters because broad analysis of the renderer repo also surfaces Flask from an example and other Python manifests that are irrelevant to the root standalone rendering path.
3. The command forms the Cartesian product. Each cell gets an npm directory with a copy of the selected manifest and its own Python virtual environment. npm installs exact candidate pins and writes a lockfile in the trial folder. Python prerequisites are installed in the trial environment. npm lifecycle scripts are disabled for this prototype.
4. CodeRevival writes a VersionClimber YAML with one exact PyPI package version. VersionClimber installs it into that environment and executes the integration command. The placeholders `{python}`, `{source}`, `{node_modules}`, `{artifacts}`, and `{plan_dir}` let the command refer to its files and interpreter. CodeRevival safely quotes the arguments when building the shell command. Run the example with trusted code and plans.
5. The included oracle starts the upstream Node test server on a temporary loopback port and points the Python client at it. It bypasses the upstream test package initializer, which would otherwise start a second server on a fixed port. It loads the original test methods and uses the eight that make actual HTTP requests as the acceptance check. It also saves the entire 12-test rendering module's outcome. The server is stopped after each trial.
6. The runner records the result after every cell, including cells after the first pass. VersionClimber can return process exit code zero for a search with no solution. The result parser checks the actual solution, including a valid final marker for a package other than Python, and tolerates import errors from rejected candidates when the same run reports a valid winner.

## Results and challenges

| Trial | requests | React and ReactDOM | Outcome |
| --- | --- | --- | --- |
| 01 | 2.7.0 | 0.14.10 | Import failed before tests |
| 02 | 2.32.5 | 0.14.10 | 8 of 8 live HTTP tests passed |
| 03 | 2.7.0 | 19.2.0 | Import failed before tests |
| 04 | 2.32.5 | 19.2.0 | 2 of 8 passed, 6 rendering errors |

Both old requests trials stopped because the package imports `Mapping` from `collections`, which no longer works on Python 3.11. Those rows provide no conclusion about whether their JavaScript side renders. The newer requests version lets Python reach Node. React 0.14.10 still has the API that the upstream component code expects. React 19.2.0 lacks `React.createClass`, leading to the six rendering errors on the last row.

On trial 02, 11 of the full 12 rendering tests passed. The remaining mocked assertion expects an HTTP call without `timeout`, while the upstream implementation supplies `timeout=5.0`. The report retains that failure alongside the clean eight-test integration result. Django-specific tests and performance tests are outside this run. Tracked upstream source and test files stayed unchanged.

## Present it

Start with “Python sends props to Node, and Node renders HTML. I added a CodeRevival command that checks which dependency combinations let that exchange work.” Then switch to Terminal and run the command above, or launch the prepared local command `./run-native.sh` from the demo project folder. The first trial shows a Python failure. Pause at trial 02 to explain why the older React still works with the newer Python library. Trial 04 isolates the JavaScript failure after Python succeeds. Open the winning `oracle.json` at the end and explain the distinction between the eight live checks and the full rendering module. Use the recorded transcript if registry access stalls.

## What to contribute next

The command moves the loop, setup, and reporting into CodeRevival. It supports explicit version lists and automatic discovery. Both modes enumerate a finite grid and delegate the Python selection for each npm environment to VersionClimber.

- Add multiple PyPI packages, npm workspace support, and lockfile-aware environments. Record the resolved dependency graph and runtime versions for each cell.
- Add clearer result categories for service startup, import errors, assertions, and timeouts. The current runner gives setup statuses and records details in per-trial logs.
- Use manifest scope and historical lockfiles to propose candidates. Measure search time and missed passing configurations against the exhaustive bounded grid before adding pruning.
- Keep install, build, and test outcomes separate in the existing JavaScript runner. A separately tested patch addresses a build succeeding after a failed test. It can be reviewed on its own.

## Run the same live integration checks with Conda

With Conda on PATH and VersionClimber available to CodeRevival's runner, use
the same pinned checkout and the supplied explicit Conda plan:

```sh
python -m coderevival joint "$work/source" \
  --plan examples/python-react/conda-plan.json \
  --output-dir "$work/conda-results" --timeout 480
```

The plan asks Conda for Python 3.11 and requests 2.32.5 from conda-forge.
The two npm choices and the original eight HTTP checks match the corresponding
PyPI trials. Each trial receives its own Conda prefix under its output
directory. VersionClimber explicitly targets that prefix when it installs the
Python candidate. The two pip helpers used by the upstream test module are
installed without dependencies after Conda finishes. The command runs
`pip check` before running the integration test.

Read the trial's `conda-explicit.log` for the resolved Conda artifacts and build
identifiers. The generated `search.yaml` and VersionClimber log show which
prefix was installed and tested. A passing trial also needs a Conda package
record for the requested exact version. The verdict includes that record's
version, build, and channel. The example's `oracle.json` records which Python
ran the original tests and where it imported requests. A skipped or expected
failure in the eight live tests cannot count as a pass.

The Conda path takes exact candidates. Automatic candidate discovery currently
uses PyPI and npm. To repeat the two original PyPI/npm regressions with this
checkout:

```sh
python -m coderevival joint "$work/source" \
  --plan examples/python-react/joint-plan.json --output-dir "$work/pypi-results"
python -m coderevival joint "$work/source" \
  --auto --plan examples/python-react/auto-plan.json --output-dir "$work/auto-results"
```

The Conda comparison was verified on macOS arm64 with Conda 25.11.1. It
resolved conda-forge Python 3.11.18 (build `hd05a0c4_0_cpython`) and requests
2.32.5 (build `pyhcf101f3_1`). React/ReactDOM 0.14.10 passed all eight live
HTTP checks. React/ReactDOM 19.2.0 passed two and produced six errors from the
removed `React.createClass` API. The full rendering module on the passing pair
still had the separate mocked `timeout` assertion failure. The explicit PyPI
matrix reproduced its original verdicts and the automatic PyPI/npm matrix
passed its four discovered candidates in the same verification.
