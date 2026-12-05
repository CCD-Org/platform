import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "cicd"))
import onboard  # noqa: E402


class OnboardNameTest(unittest.TestCase):
    def test_prefix_required(self):
        self.assertEqual(onboard.name_error("app-api"), "")
        self.assertEqual(onboard.name_error("app-web-2"), "")
        self.assertIn("app-", onboard.name_error("comp-api"))
        self.assertIn("app-", onboard.name_error("platform"))
        self.assertIn("app-", onboard.name_error("app-"))

    def test_basic_rules(self):
        self.assertIn("nieprawidlowa", onboard.name_error("App-Api"))
        self.assertIn("nieprawidlowa", onboard.name_error("app_api"))
        self.assertIn("nieprawidlowa", onboard.name_error(""))


if __name__ == "__main__":
    unittest.main()
