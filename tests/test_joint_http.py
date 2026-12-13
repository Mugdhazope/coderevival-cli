import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from coderevival.joint import load_plan
from coderevival.joint_http import component_paths, run_http_plan, validate_http_plan

PLAN = Path(__file__).resolve().parents[1] / "examples" / "http-json" / "plan.json"


class JointHttpTests(unittest.TestCase):
    def test_fixture_plan_loads_and_selects_all_three_manifests(self):
        plan = load_plan(PLAN)
        paths = component_paths(plan, PLAN.parent)
        self.assertEqual([path.name for path in paths], ["go", "rust", "maven"])
        with self.assertRaisesRegex(ValueError, "cannot be used with --auto"):
            load_plan(PLAN, automatic=True)

    def test_duplicate_names_and_paths_outside_target_are_rejected(self):
        plan = load_plan(PLAN)
        plan["components"].append(copy.deepcopy(plan["components"][0]))
        with self.assertRaisesRegex(ValueError, "duplicate component name"):
            validate_http_plan(plan)
        plan["components"].pop()
        plan["components"][0]["path"] = "../go"
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            (base / "go").mkdir()
            (base / "go/go.mod").touch()
            (base / "target").mkdir()
            with self.assertRaisesRegex(ValueError, "inside target"):
                component_paths(plan, base / "target")

    def test_resolution_and_build_failures_prevent_service_start(self):
        plan = load_plan(PLAN)
        paths = component_paths(plan, PLAN.parent)
        for failure in ("resolution_failed", "build_failed"):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as directory:
                output = Path(directory)
                with (patch("coderevival.joint_http.build_component", return_value=failure),
                      patch("coderevival.joint_http.run_services") as services):
                    self.assertEqual(run_http_plan(plan, paths, output, 5), 1)
                services.assert_not_called()
                self.assertEqual(json.loads((output / "results.json").read_text())["status"], failure)
