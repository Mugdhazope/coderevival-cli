import argparse
import json
from pathlib import Path
import shlex
import tempfile
import unittest
from unittest.mock import patch

from coderevival.joint import cmd_joint, integration_command, load_plan


PLAN = {
    "npm_manifest": "package.json",
    "python_package": "requests",
    "python_versions": ["2.7.0", "2.32.5"],
    "npm_candidates": [{"react": "0.14.10"}, {"react": "19.2.0"}],
    "integration": ["{python}", "{source}/check.py"],
}


class JointTests(unittest.TestCase):
    def test_plan_rejects_versions_that_are_not_exact(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "plan.json"
            path.write_text(json.dumps(dict(PLAN, python_versions=["2.7.0; echo unintended"])))
            with self.assertRaisesRegex(ValueError, "exact versions"):
                load_plan(path)

    def test_expanded_paths_preserve_argument_boundaries(self):
        path = Path("/example with spaces")
        command = integration_command(PLAN["integration"], {"python": path / "python", "source": path})
        self.assertEqual(shlex.split(command), [str(path / "python"), str(path / "check.py")])

    def test_grid_keeps_rejections_and_trials_after_a_pass(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "source"
            target.mkdir()
            (target / "package.json").write_text("{}")
            plan = root / "plan.json"
            plan.write_text(json.dumps(PLAN))
            output = root / "results"
            args = argparse.Namespace(target=target, plan=plan, output_dir=output, timeout=30)
            statuses = ["npm_setup_failed", "passed", "no_solution", "timed_out"]
            with patch("coderevival.joint.analyze_repository"), patch(
                "coderevival.joint.trial", side_effect=[{"status": status} for status in statuses]
            ) as run:
                self.assertEqual(cmd_joint(args), 0)
                self.assertEqual(run.call_count, 4)
            results = json.loads((output / "results.json").read_text())
            self.assertEqual([row["status"] for row in results], statuses)


if __name__ == "__main__":
    unittest.main()
