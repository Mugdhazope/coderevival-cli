import argparse
import json
from pathlib import Path
import shlex
import tempfile
import unittest
from unittest.mock import patch

import yaml

from coderevival.joint import cmd_joint, conda_candidate_record, integration_command, load_plan, trial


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


class CondaJointTests(unittest.TestCase):
    def test_conda_requires_named_channels(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "plan.json"
            plan = dict(PLAN, python_backend="conda", conda_python="3.11",
                        conda_channels=["conda-forge ; invalid"])
            path.write_text(json.dumps(plan))
            with self.assertRaisesRegex(ValueError, "named channels"):
                load_plan(path)

    def test_pip_prerequisite_cannot_replace_conda_candidate(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "plan.json"
            plan = dict(PLAN, python_backend="conda", conda_python="3.11",
                        conda_channels=["conda-forge"], python_prerequisites=["Requests==2.7.0"])
            path.write_text(json.dumps(plan))
            with self.assertRaisesRegex(ValueError, "cannot replace the Conda candidate"):
                load_plan(path)

    def test_conda_trial_uses_its_own_prefix_for_install_and_tests(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manifest = root / "package.json"
            manifest.write_text("{}")
            cell = root / "trial-01"
            plan = dict(PLAN, python_backend="conda", conda_python="3.11",
                        conda_channels=["conda-forge"], python_prerequisites=["mock==1.0.1"])

            def run_logged(args, *_):
                if args[:2] == ["conda", "create"]:
                    metadata = Path(args[4]) / "conda-meta"
                    metadata.mkdir(parents=True)
                    (metadata / "requests-2.32.5-fixture.json").write_text(json.dumps({
                        "name": "requests", "version": "2.32.5", "build": "fixture",
                        "channel": "conda-forge",
                    }))
                return True

            with patch("coderevival.joint.run_logged", side_effect=run_logged) as command, patch(
                "coderevival.joint.run_vclimb",
            ) as climb:
                climb.return_value.success = True
                climb.return_value.timed_out = False
                climb.return_value.exit_code = 0
                result = trial(plan, root, root, manifest, cell, {"react": "0.14.10"}, "2.32.5", 60)

            self.assertEqual(result["status"], "passed")
            self.assertEqual(result["conda_candidate"]["build"], "fixture")
            self.assertIsNone(conda_candidate_record(cell / "env", "requests", "2.32.4"))
            config = yaml.safe_load((cell / "search.yaml").read_text())
            package = config["packages"][0]
            prefix = str(cell / "env")
            self.assertEqual(package["vcs"], "conda")
            self.assertEqual(package["channels"], ["conda-forge"])
            self.assertEqual(package["version"], "2.32.5")
            self.assertEqual(shlex.split(package["cmd"]), [
                "conda", "install", "--yes", "--prefix", prefix,
                "--override-channels",
            ])
            self.assertEqual((cell / "env/conda-meta/pinned").read_text(), "python=3.11\n")
            self.assertIn(str(cell / "env/bin/python"), config["run"])
            self.assertIn("pip install --no-deps mock==1.0.1", config["run"])
            self.assertEqual(command.call_args_list[1].args[0][:5],
                             ["conda", "create", "--yes", "--prefix", prefix])
            self.assertEqual(command.call_args_list[-1].args[0],
                             ["conda", "list", "--prefix", prefix, "--explicit"])

            # A successful runner verdict cannot conceal a different resolved version.
            with patch("coderevival.joint.run_logged", side_effect=run_logged), patch(
                "coderevival.joint.run_vclimb", return_value=climb.return_value,
            ):
                mismatch = trial(plan, root, root, manifest, root / "trial-02",
                                 {"react": "0.14.10"}, "2.32.4", 60)
            self.assertEqual(mismatch["status"], "candidate_mismatch")


if __name__ == "__main__":
    unittest.main()
