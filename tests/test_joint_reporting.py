import tempfile
import unittest
from pathlib import Path

from coderevival.runner import VClimbResult


MARKER = "Here is the best final configuration using a complete lexicographic sort: [['markupsafe', '2.0.1']]\n"


class Reporting(unittest.TestCase):
    def result(self, text, code=0, timed_out=False, log=None):
        return VClimbResult(code, text, "", ["vclimb"], log, timed_out, False)

    def test_failed_candidate_then_final_solution(self):
        self.assertTrue(self.result('ImportError: previous candidate\n'+MARKER).success)

    def test_import_failure_without_solution(self):
        self.assertFalse(self.result('ImportError: no working candidate\n').success)

    def test_empty_final_configuration(self):
        self.assertFalse(self.result('ImportError\nbest final configuration: []\nSolution is:\n').success)

    def test_failed_process_cannot_pass(self):
        self.assertFalse(self.result(MARKER, code=1).success)

    def test_timeout_cannot_pass(self):
        self.assertFalse(self.result(MARKER, timed_out=True).success)

    def test_old_log_cannot_override_current_import_failure(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "old.log"
            path.write_text(MARKER)
            self.assertFalse(self.result('ImportError: current run failed',log=path).success)


if __name__ == "__main__":
    unittest.main()
