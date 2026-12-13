# Go, Rust, and Java HTTP/JSON integration

The [fixture](../examples/http-json) contains three small services with real
registry dependencies. Go uses chi to route HTTP requests. The Rust service
uses tiny_http, serde_json, and ureq. Java uses the JDK HTTP server and Gson.
The same harness can run each service on its own or run all three in a chain.

## Run the demo

From the CodeRevival repository root, use the installed CodeRevival
environment and put Go, Cargo with rustc, Maven, and a JDK on `PATH`.
The Java fixture compiles for Java 17. The first run needs registry access
and all runs need loopback networking.

```bash
output="$(mktemp -d)"
python -m coderevival joint examples/http-json \
  --plan examples/http-json/plan.json \
  --output-dir "$output/chain"
cat "$output/chain/results.json"
```

The plan sends `{"value":40,"visited":[]}`. Go adds two, Rust multiplies by
three, and Java subtracts four. Each service appends its name and forwards
the request to the next service when there is one. The harness expects
HTTP 200 with `application/json` and this body:

```json
{"value":122,"visited":["go","rust","java"]}
```

The report has separate fields for dependency resolution, build, startup,
and the observed response. In each component directory, `resolution.log`
records dependency resolution, `versions.log` contains the resolved Go
modules or Cargo metadata, and `build.log` and `service.log` show the actual
build and runtime commands. Maven's resolved dependency tree is in
`resolution.log` and its runtime dependency paths are in `classpath.txt`.

## Run the standalone and failure checks

```bash
python tests/joint_http_live.py "$(mktemp -d)/cases"
python -m unittest discover -s tests
```

The live script selects different components from the same plan and invokes
the same CLI. It also removes Java while retaining the full chain's
expected response, checks an early service exit, and exercises a
response deadline while a server slowly sends data. Invalid Go dependency
and source files exercise resolution and compilation failures in separate
copies. The script checks that started ports close after each run and that
the original fixture files stay unchanged.

## Observed runs

On Apple Silicon macOS, the standalone services all returned HTTP 200.
Go returned 42, Rust returned 120, and Java returned 36. Each response
listed only the service handling that request. The combined run
returned 122 with all three services in order. When the plan omitted
Java, the request still returned HTTP 200 with 126 and two service
names. The integration check rejected that response. The deliberate
resolution, build, and startup errors were reported in their own
stages. The slow response was reported as a timeout.

The resolved direct dependencies were chi v5.2.3 for Go, serde_json
1.0.145, tiny_http 0.12.0, and ureq 2.12.1 for Rust, and Gson 2.12.1 for
Java. The run used Go 1.27.5, Cargo and rustc 1.89.0, Maven 3.9.15,
and OpenJDK 25.0.2.

## Plan behavior

Each component has a unique `name`, an `ecosystem` (`go`, `cargo`, or
`maven`), a target-relative `path`, and a `start` argument list. The path
selects a component directory with its manifest and the files it needs to
build. The runner copies that directory to the evidence directory.
`{artifacts}` points at the component's evidence directory, `{workdir}`
at its copied source, and `{classpath}` for Maven includes the compiled
classes and resolved dependencies.

Services bind to their assigned `PORT` on loopback and return 204 from
`GET /health` when ready. Components start from last to first so downstream
services are ready when the first starts. `NEXT_URL` contains the next
service's URL for the planned request path. The harness sends one JSON POST
and checks the exact expected status and JSON content. Set
`startup_timeout` per service, `response_timeout` for the request and
`--timeout` per toolchain, resolution or build step. Run with trusted
source and trusted start commands in a new output directory outside the
target.

This protocol runs one manifest-defined configuration per plan. The
fixture exercises Go, Cargo, and Maven resolution and cross-language
integration. Package candidate discovery, user-defined priority, and
VersionClimber search for these three ecosystems are future work. The
existing Python/npm and Conda modes still use their own plans and
integration commands. See the [python-react regression](joint-demo.md).

## Python/npm and Conda regression

The separate `python-react` runs used commit
`ce571b56c210e728a54cf88366ebdcabbb943f8d` and the original eight
live HTTP checks. The explicit PyPI/npm matrix passed 1 of 4 pairs.
The explicit Conda/npm matrix passed 1 of 2. In both, the passing
pair was Requests 2.32.5 with React and React DOM 0.14.10, with
8 of 8 live checks passing. The Conda run imported Requests build
`pyhcf101f3_1` from a fresh conda-forge prefix. The automatic PyPI/npm
matrix passed 4 of 4 pairs, with 8 of 8 live checks in each pair.
Its highest-ranked passing pair was Requests 2.34.2 with React and
React DOM 0.14.10.

For the winning Conda pair, the full 12-test upstream suite passed
11 tests. Its remaining failure was the mock timeout assertion.
