"""Opt-in integration checks using real toolchains, package registries, and loopback."""

import argparse
import copy
import json
import shutil
import socket
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "examples" / "http-json"

SLOW_SERVICE = """
import os
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(204)
        self.end_headers()

    def do_POST(self):
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', '100')
        self.end_headers()
        for i in range(100):
            self.wfile.write(b' ')
            self.wfile.flush()
            time.sleep(.04)

HTTPServer(('127.0.0.1', int(os.environ['PORT'])), Handler).serve_forever()
"""


def trial(output, label, plan, expected_status, source=FIXTURE):
    plan_path = output / f"{label}.json"
    plan_path.write_text(json.dumps(plan, indent=2) + "\n")
    with (output / f"{label}.log").open("w") as log:
        run = subprocess.run(
            [sys.executable, "-m", "coderevival", "joint", str(source),
             "--plan", str(plan_path), "--output-dir", str(output / label), "--timeout", "360"],
            cwd=ROOT, stdout=log, stderr=subprocess.STDOUT, timeout=900,
        )
    result = json.loads((output / label / "results.json").read_text())
    if result["status"] != expected_status or run.returncode != int(expected_status != "passed"):
        raise AssertionError(f"{label}: unexpected status or exit code: {result}, {run.returncode}")
    for component in result["components"]:
        if "startup" in component:
            with socket.socket() as probe:
                probe.settimeout(0.25)
                if probe.connect_ex(("127.0.0.1", component["startup"]["port"])) == 0:
                    raise AssertionError(f"{label}: service still listening: {component}")
    if expected_status == "passed":
        assert result["response"]["status"] == 200
        assert result["response"]["json"] == plan["expect"]["json"]
        for component in result["components"]:
            assert all(component[stage]["status"] == "passed"
                       for stage in ("resolution", "build", "startup"))
    print(f"{label}: {expected_status} {result.get('response', '')}", flush=True)
    return result


def verify(output):
    originals = {path: path.read_bytes() for path in FIXTURE.rglob("*") if path.is_file()}
    plan = json.loads((FIXTURE / "plan.json").read_text())
    trial(output, "chain", plan, "passed")

    for component, value in zip(plan["components"], (42, 120, 36)):
        name = component["name"]
        standalone = {**plan, "components": [component],
                      "expect": {"status": 200, "json": {"value": value, "visited": [name]}}}
        trial(output, f"{name}-only", standalone, "passed")

    missing_java = {**plan, "components": plan["components"][:-1]}
    result = trial(output, "missing-java", missing_java, "response_failed")
    assert result["response"]["json"] == {"value": 126, "visited": ["go", "rust"]}

    bad_start = copy.deepcopy(plan)
    bad_start["components"][-1]["start"] = [sys.executable, "-c", "raise SystemExit(17)"]
    result = trial(output, "bad-startup", bad_start, "startup_failed")
    assert result["components"][-1]["startup"]["exit_code"] == 17 and "response" not in result

    slow = {**plan, "components": [dict(plan["components"][0], start=[sys.executable, "-c", SLOW_SERVICE])],
            "response_timeout": 0.25}
    result = trial(output, "slow-response", slow, "response_timed_out")
    assert "deadline exceeded" in result["response"]["error"]

    go_only = {**plan, "components": plan["components"][:1]}
    for label, file, contents, status in (
        ("bad-resolution", "go/go.mod", "invalid go.mod\n", "resolution_failed"),
        ("bad-build", "go/main.go", "package main\nfunc invalid(\n", "build_failed"),
    ):
        source = output / f"{label}-source"
        shutil.copytree(FIXTURE, source)
        (source / file).write_text(contents)
        result = trial(output, label, go_only, status, source)
        assert "response" not in result

    assert originals == {path: path.read_bytes() for path in FIXTURE.rglob("*") if path.is_file()}
    print("Verified exact responses, failure stages, service cleanup, and unchanged sources.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="New directory for plans, results, and logs")
    args = parser.parse_args()
    output = args.output.resolve()
    if not __debug__:
        parser.error("run without Python optimization so assertions are enabled")
    if output.is_relative_to(FIXTURE):
        parser.error("output must be separate from the fixture")
    output.mkdir(parents=True)
    verify(output)
