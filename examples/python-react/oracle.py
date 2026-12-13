"""Run upstream python-react integration tests against its real Node server."""
import importlib.metadata
import importlib.util
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
import traceback
from types import ModuleType
import unittest

source, js_modules, evidence = (Path(item).resolve() for item in sys.argv[1:])
os.chdir(source)
sys.path.insert(0, str(source))

with socket.socket() as listener:
    listener.bind(("127.0.0.1", 0))
    port = listener.getsockname()[1]

env = dict(os.environ, NODE_PATH=str(js_modules), NODE_ENV="production")
with (evidence / "node.log").open("w") as log:
    with subprocess.Popen(
        ["node", "tests/test_server.js", "--address", "127.0.0.1", "--port", str(port)],
        stdout=log, stderr=subprocess.STDOUT, env=env,
    ) as server:
        try:
            for _ in range(100):
                if server.poll() is not None:
                    raise RuntimeError(f"Node exited: {server.returncode}")
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                        break
                except OSError:
                    time.sleep(0.05)
            else:
                raise RuntimeError("Node startup timed out")

            # Use the project's own runtime setting and tests.
            from react.conf import settings
            settings.configure(RENDER_URL=f"http://127.0.0.1:{port}/render")
            # The upstream tests package starts a fixed-port server in __init__.
            # Use the server we already started and load the original test module.
            package = ModuleType("tests")
            package.__path__ = [str(source / "tests")]
            sys.modules["tests"] = package
            state = {
                "python_executable": sys.executable,
                "python_prefix": sys.prefix,
                "requests": importlib.metadata.version("requests"),
                "react": json.loads((js_modules / "react/package.json").read_text())["version"],
                "react_dom": json.loads((js_modules / "react-dom/package.json").read_text())["version"],
            }
            try:
                spec = importlib.util.spec_from_file_location(
                    "tests.test_rendering", source / "tests/test_rendering.py")
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
            except Exception as error:
                traceback.print_exc()
                state.update(stage="test_import", tests=0, passed=False,
                             failure=f"{type(error).__name__}: {error}")
            else:
                import requests

                module_path = Path(requests.__file__).resolve()
                state["requests_module"] = str(module_path)
                if not module_path.is_relative_to(Path(sys.prefix).resolve()):
                    raise RuntimeError("requests was imported from outside the trial environment")
                # These original tests send requests to the live renderer.
                integration_names = (
                    "test_can_render_a_component_in_js",
                    "test_can_render_a_component_in_jsx",
                    "test_can_render_a_component_requiring_another_component",
                    "test_can_render_a_component_to_a_string_with_props",
                    "test_render_component_returns_a_rendered_component",
                    "test_can_get_a_components_serialized_props",
                    "test_component_js_rendering_errors_raise_an_exception",
                    "test_components_with_syntax_errors_raise_exceptions",
                )
                full_suite = unittest.defaultTestLoader.loadTestsFromModule(module)
                with (evidence / "full-suite.log").open("w") as full_log:
                    full = unittest.TextTestRunner(stream=full_log, verbosity=2).run(full_suite)
                suite = unittest.TestSuite(
                    module.TestRendering(name) for name in integration_names
                )
                result = unittest.TextTestRunner(verbosity=2).run(suite)
                state.update(stage="integration_tests", tests=result.testsRun,
                             failures=len(result.failures), errors=len(result.errors),
                             skipped=len(result.skipped),
                             expected_failures=len(result.expectedFailures),
                             passed=(result.wasSuccessful()
                                     and result.testsRun == len(integration_names)
                                     and not result.skipped and not result.expectedFailures),
                             full_suite={"tests": full.testsRun,
                                         "failures": len(full.failures), "errors": len(full.errors)})
            (evidence / "oracle.json").write_text(json.dumps(state, indent=2) + "\n")
            sys.exit(0 if state["passed"] else 1)
        finally:
            if server.poll() is None:
                server.terminate()
            try:
                server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()
