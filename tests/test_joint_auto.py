import argparse
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from coderevival.joint import cmd_joint, load_plan
from coderevival.joint_discovery import discover_npm, discover_python


class AutoJointTests(unittest.TestCase):
    def test_pypi_filters_and_sorts_stable_runtime_compatible_releases(self):
        releases = {
            "1.2.0": [{}],
            "1.10.0": [{}],
            "1.11.0": [{"yanked": True}],
            "1.12.0rc1": [{}],
            "1.13.0": [{"requires_python": ">=3.12"}],
            "1.14.0": [],
        }
        with patch("coderevival.joint_discovery.urlopen",
                   return_value=io.StringIO(json.dumps({"releases": releases}))):
            self.assertEqual(discover_python("requests", ">=1,<2", "3.11.9", 10),
                             ["1.10.0", "1.2.0"])

    def test_npm_group_uses_versions_shared_under_each_manifest_range(self):
        with tempfile.TemporaryDirectory() as directory:
            manifest = Path(directory) / "package.json"
            manifest.write_text('{"dependencies": {"react": "^0.14.2", "react-dom": "^0.14.3"}}')
            with patch("coderevival.joint_discovery.npm_range_versions",
                       side_effect=[{"0.14.10", "0.14.9", "0.14.2"}, {"0.14.10", "0.14.9"}]) as lookup:
                self.assertEqual(discover_npm(manifest, ["react", "react-dom"], 10), [
                    {"react": "0.14.10", "react-dom": "0.14.10"},
                    {"react": "0.14.9", "react-dom": "0.14.9"},
                ])
                self.assertEqual([call.args for call in lookup.call_args_list],
                                 [("react", "^0.14.2", 10), ("react-dom", "^0.14.3", 10)])

    def test_auto_reports_highest_ranked_passing_pair_after_rejection(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "source"
            target.mkdir()
            (target / "package.json").write_text("{}")
            plan = root / "plan.json"
            plan.write_text(json.dumps({
                "npm_manifest": "package.json", "python_package": "requests",
                "npm_packages": ["react"], "integration": ["{python}", "check.py"],
            }))
            output = root / "results"
            args = argparse.Namespace(target=target, plan=plan, output_dir=output,
                                      timeout=30, auto=True, max_versions=2)
            # The top Python candidate only works with the older npm candidate.
            verdicts = [{"status": status} for status in
                        ("no_solution", "passed", "passed", "timed_out")]
            with patch("coderevival.joint.analyze_repository"), patch(
                "coderevival.joint.discover_python", return_value=["2.32.5", "2.32.4", "2.31.0"]
            ), patch("coderevival.joint.discover_npm",
                     return_value=[{"react": "19.2.0"}, {"react": "0.14.10"}]), patch(
                "coderevival.joint.trial", side_effect=verdicts
            ) as run:
                self.assertEqual(cmd_joint(args), 0)
                self.assertEqual(run.call_count, 4)
            best = json.loads((output / "best.json").read_text())
            self.assertEqual((best["python_version"], best["npm"]), ("2.32.5", {"react": "0.14.10"}))
            candidates = json.loads((output / "candidates.json").read_text())
            self.assertEqual(candidates["python_versions"], ["2.32.5", "2.32.4"])

    def test_auto_rejects_a_mixture_of_manual_and_discovered_candidates(self):
        with tempfile.TemporaryDirectory() as directory:
            plan = Path(directory) / "plan.json"
            plan.write_text('{"python_package": "requests", "python_versions": ["2.32.5"]}')
            with self.assertRaisesRegex(ValueError, "without explicit candidate lists"):
                load_plan(plan, automatic=True)


if __name__ == "__main__":
    unittest.main()
