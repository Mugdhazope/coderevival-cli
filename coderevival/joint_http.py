"""Build manifest-defined services and verify one HTTP/JSON request across them."""

from __future__ import annotations

import http.client
import json
import math
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path
from threading import Event, Timer

MANIFESTS = {"go": "go.mod", "cargo": "Cargo.toml", "maven": "pom.xml"}
MAX_RESPONSE_BYTES = 1024 * 1024


def validate_http_plan(plan: dict) -> None:
    components = plan.get("components")
    if not isinstance(components, list) or not components:
        raise ValueError("HTTP plan requires a nonempty list of components")
    names = set()
    for component in components:
        if not isinstance(component, dict):
            raise ValueError("each component must be an object")
        name = component.get("name")
        if not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*", name):
            raise ValueError("component names must be letters, digits, underscores or hyphens")
        if name in names:
            raise ValueError(f"duplicate component name: {name}")
        names.add(name)
        if component.get("ecosystem") not in tuple(MANIFESTS):
            raise ValueError(f"{name}: ecosystem must be go, cargo or maven")
        path = component.get("path")
        if not isinstance(path, str) or not path or Path(path).is_absolute():
            raise ValueError(f"{name}: path must be relative to the target")
        start = component.get("start")
        if not isinstance(start, list) or not start or any(
            not isinstance(argument, str) or not argument or "\0" in argument for argument in start
        ):
            raise ValueError(f"{name}: start must be a list of nonempty argument strings")

    request, expected = plan.get("request"), plan.get("expect")
    if not isinstance(request, dict) or "json" not in request:
        raise ValueError("request must contain json and a path such as /transform")
    path = request.get("path")
    if (not isinstance(path, str) or not path.startswith("/") or path.startswith("//")
            or any(not 32 < ord(char) < 127 for char in path)):
        raise ValueError("request.path must be a local HTTP path")
    if not isinstance(expected, dict) or "json" not in expected:
        raise ValueError("expect must contain status and json")
    status = expected.get("status")
    if type(status) is not int or not 200 <= status < 600:
        raise ValueError("expect.status must be an HTTP status from 200 to 599")
    for value in (request["json"], expected["json"]):
        json.dumps(value, allow_nan=False)
    for field in ("startup_timeout", "response_timeout"):
        seconds = plan.get(field, 15)
        if type(seconds) not in (int, float) or seconds <= 0 or seconds > 86400 or not math.isfinite(seconds):
            raise ValueError(f"{field} must be positive and at most 86400 seconds")


def component_paths(plan: dict, source: Path) -> list[Path]:
    paths = []
    for component in plan["components"]:
        path = (source / component["path"]).resolve()
        manifest = (path / MANIFESTS[component["ecosystem"]]).resolve()
        if not path.is_relative_to(source) or not manifest.is_relative_to(source) or not manifest.is_file():
            raise ValueError(f"{component['name']}: missing {MANIFESTS[component['ecosystem']]} inside target")
        paths.append(path)
    return paths


@contextmanager
def logged_process(command, cwd, log, env=None):
    with log.open("w") as stream:
        print("$ " + shlex.join(command), file=stream, flush=True)
        try:
            process = subprocess.Popen(command, cwd=cwd, env=env, stdout=stream,
                                       stderr=subprocess.STDOUT, start_new_session=True)
        except (OSError, ValueError) as error:
            print(error, file=stream)
            raise
    try:
        yield process
    finally:
        # Stop the process group as build tools and services may spawn children.
        try:
            os.killpg(process.pid, signal.SIGTERM)
            process.wait(timeout=1)
        except (ProcessLookupError, subprocess.TimeoutExpired):
            pass
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait()


def run_step(command, cwd, log, timeout):
    step = {"command": command, "log": log.name}
    try:
        with logged_process(command, cwd, log) as process:
            code = process.wait(timeout=timeout)
        return {**step, "status": "passed" if code == 0 else "failed", "exit_code": code}
    except subprocess.TimeoutExpired:
        return {**step, "status": "timed_out"}
    except (OSError, ValueError) as error:
        return {**step, "status": "failed", "error": str(error)}


def commands(ecosystem, artifacts):
    if ecosystem == "go":
        return (["go", "version"], ["go", "mod", "download", "all"],
                ["go", "list", "-mod=readonly", "-m", "-json", "all"],
                ["go", "build", "-mod=readonly", "-o", str(artifacts / "service"), "."])
    if ecosystem == "cargo":
        return (["cargo", "--version"], ["cargo", "fetch", "--locked"],
                ["cargo", "metadata", "--locked", "--offline", "--format-version", "1"],
                ["cargo", "build", "--locked", "--offline", "--target-dir", str(artifacts / "cargo-target")])
    plugin = "org.apache.maven.plugins:maven-dependency-plugin:3.8.1"
    mvn = ["mvn", "-B", "-ntp"]
    return (["mvn", "--version"],
            [*mvn, f"{plugin}:tree", f"{plugin}:build-classpath",
             f"-Dmdep.outputFile={artifacts / 'classpath.txt'}"],
            None, [*mvn, "-DskipTests", "compile"])


def build_component(component, source, artifacts, row, timeout):
    artifacts.mkdir()
    workdir = artifacts / "source"
    ecosystem = component["ecosystem"]
    ignored = (".git",) if ecosystem == "go" else (".git", "target")
    shutil.copytree(source, workdir, symlinks=True, ignore=shutil.ignore_patterns(*ignored))
    toolchain, resolve, inventory, build = commands(ecosystem, artifacts)
    for stage, command in (("toolchain", toolchain), ("resolution", resolve),
                           ("versions", inventory), ("build", build)):
        if command is None:
            continue
        row[stage] = run_step(command, workdir, artifacts / f"{stage}.log", timeout)
        if row[stage]["status"] != "passed":
            return f"{stage}_{row[stage]['status']}"
    return None


def start_command(component, artifacts):
    classpath = artifacts / "classpath.txt"
    paths = {
        "{artifacts}": str(artifacts),
        "{workdir}": str(artifacts / "source"),
    }
    if any("{classpath}" in argument for argument in component["start"]):
        dependencies = classpath.read_text().strip() if classpath.is_file() else ""
        entries = [str(artifacts / "source" / "target" / "classes")]
        if dependencies:
            entries.append(dependencies)
        paths["{classpath}"] = os.pathsep.join(entries)
    command = []
    for argument in component["start"]:
        for token, value in paths.items():
            argument = argument.replace(token, value)
        command.append(argument)
    return command


@contextmanager
def bounded_http_connection(port, timeout):
    """Bound the whole exchange, including a response that keeps sending partial data."""
    deadline = time.monotonic() + timeout
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    timer = None
    try:
        connection.connect()
        connected_socket = connection.sock
        expired = Event()

        def interrupt_io():
            expired.set()
            try:
                connected_socket.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

        timer = Timer(max(0, deadline - time.monotonic()), interrupt_io)
        timer.start()
        try:
            yield connection
        except (OSError, http.client.HTTPException, ValueError):
            if expired.is_set():
                raise TimeoutError("HTTP exchange deadline exceeded") from None
            raise
        if expired.is_set() or time.monotonic() >= deadline:
            raise TimeoutError("HTTP exchange deadline exceeded")
    finally:
        if timer is not None:
            timer.cancel()
            timer.join()
        connection.close()


def await_readiness(process, port, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        code = process.poll()
        if code is not None:
            return {"status": "failed", "exit_code": code}
        left = deadline - time.monotonic()
        if left <= 0:
            break
        try:
            with bounded_http_connection(port, min(0.25, left)) as connection:
                connection.request("GET", "/health")
                with connection.getresponse() as response:
                    ready = response.status == 204
            if ready and process.poll() is None:
                return {"status": "passed"}
        except (OSError, http.client.HTTPException):
            pass
        time.sleep(min(0.05, max(0, deadline - time.monotonic())))
    return {"status": "timed_out"}


def verify_response(plan, port):
    request, expected = plan["request"], plan["expect"]
    observed = {}
    try:
        with bounded_http_connection(port, plan.get("response_timeout", 15)) as connection:
            connection.request("POST", request["path"], body=json.dumps(request["json"]).encode(),
                               headers={"Content-Type": "application/json"})
            with connection.getresponse() as response:
                observed["status"] = response.status
                observed["content_type"] = response.headers.get_content_type()
                body = response.read(MAX_RESPONSE_BYTES + 1)
        if len(body) > MAX_RESPONSE_BYTES:
            raise ValueError("response exceeds the 1 MiB limit")
        decoded = json.loads(body)
        actual = json.dumps(decoded, sort_keys=True, allow_nan=False)
        observed["json"] = decoded
        wanted = json.dumps(expected["json"], sort_keys=True, allow_nan=False)
    except (OSError, http.client.HTTPException, ValueError) as error:
        status = "response_timed_out" if isinstance(error, TimeoutError) else "response_failed"
        return status, {**observed, "error": str(error)}
    passed = (observed["status"] == expected["status"]
              and observed["content_type"] == "application/json" and actual == wanted)
    return "passed" if passed else "response_failed", observed


def run_services(plan, output, result):
    with ExitStack() as stack:
        reservations = []
        for _ in plan["components"]:
            listener = stack.enter_context(socket.socket())
            listener.bind(("127.0.0.1", 0))
            reservations.append(listener)
        ports = [listener.getsockname()[1] for listener in reservations]
        path = plan["request"]["path"]
        processes = {}
        for index in reversed(range(len(ports))):
            component = plan["components"][index]
            row = result["components"][index]
            artifacts = output / row["name"]
            next_url = f"http://127.0.0.1:{ports[index + 1]}{path}" if index + 1 < len(ports) else ""
            env = dict(os.environ, PORT=str(ports[index]), NEXT_URL=next_url)
            reservations[index].close()
            try:
                process = stack.enter_context(logged_process(
                    start_command(component, artifacts), artifacts / "source", artifacts / "service.log", env
                ))
                processes[index] = process
                startup = await_readiness(process, ports[index], plan.get("startup_timeout", 15))
            except (OSError, ValueError) as error:
                startup = {"status": "failed", "error": str(error)}
            row["startup"] = {"log": "service.log", "port": ports[index], **startup}
            if startup["status"] != "passed":
                return f"startup_{startup['status']}"
        status, result["response"] = verify_response(plan, ports[0])
        for index, process in processes.items():
            code = process.poll()
            if code is not None:
                result["components"][index]["premature_exit_code"] = code
                status = "service_exited" if status == "passed" else status
        return status


def run_http_plan(plan: dict, paths: list[Path], output: Path, timeout: int) -> int:
    result = {"protocol": plan["protocol"], "request": plan["request"], "expected": plan["expect"],
              "components": [{"name": component["name"], "ecosystem": component["ecosystem"]}
                             for component in plan["components"]]}
    try:
        for component, source, row in zip(plan["components"], paths, result["components"]):
            print(f"Resolving and building {row['name']} ({row['ecosystem']})", flush=True)
            failure = build_component(component, source, output / row["name"], row, timeout)
            if failure:
                result["status"] = failure
                break
        else:
            print("Starting services and checking the HTTP/JSON response", flush=True)
            result["status"] = run_services(plan, output, result)
    except OSError as error:
        result.update(status="runner_failed", error=str(error))
    (output / "results.json").write_text(json.dumps(result, indent=2) + "\n")
    print(f"  {result['status']} ({output / 'results.json'})", flush=True)
    return 0 if result["status"] == "passed" else 1
