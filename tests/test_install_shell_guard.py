import subprocess
import unittest


class InstallerShellGuardTest(unittest.TestCase):
    def test_dash_reports_bash_invocation_before_parsing_bash_syntax(self):
        result = subprocess.run(["dash", "install.sh"], text=True, capture_output=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn("run this installer with bash:", result.stderr)
        self.assertNotIn("Syntax error", result.stderr)


if __name__ == "__main__":
    unittest.main()
