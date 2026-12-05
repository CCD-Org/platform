import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "cicd"))
import jira_link  # noqa: E402
from common import config  # noqa: E402

CFG = config()
BOT = CFG["github"]["platform_bot_login"]


def issue(itype="Story", status="In Progress"):
    return {"fields": {"issuetype": {"name": itype}, "status": {"name": status}}}


ISSUES = {
    "CCD-1": issue(),
    "CCD-2": issue("Bug", "Done"),
    "CCD-3": issue("Task"),
    "CCD-4": issue(status="Rejected"),
}


def run(title, author="dev"):
    return jira_link.evaluate(title, author, CFG, ISSUES.get)


class JiraLinkProjectTest(unittest.TestCase):
    def test_key_from_other_team_rejected(self):
        issues = {"CCD-1": issue(), "CCD2-7": issue()}
        skip, errors, ok = jira_link.evaluate("CCD2-7 zmiana", "dev", CFG, issues.get, "CCD")
        self.assertEqual(len(errors), 1)
        self.assertIn("projektu CCD2", errors[0])
        skip, errors, ok = jira_link.evaluate("CCD-1 zmiana", "dev", CFG, issues.get, "CCD")
        self.assertEqual(errors, [])
        # CCD2 nie jest prefiksem CCD (ani odwrotnie)
        skip, errors, ok = jira_link.evaluate("CCD-1 zmiana", "dev", CFG, issues.get, "CCD2")
        self.assertEqual(len(errors), 1)


class JiraLinkTest(unittest.TestCase):
    def test_ok(self):
        self.assertEqual(run("CCD-1 Opis")[1], [])
        self.assertEqual(run("CCD-2 Poprawka do zakonczonego")[1], [])   # Done dozwolone

    def test_missing_key_or_issue(self):
        self.assertIn("klucz", run("bez klucza")[1][0])
        self.assertIn("nie istnieje", run("CCD-99 x")[1][0])

    def test_wrong_type(self):
        self.assertIn("typ Task", run("CCD-3 x")[1][0])

    def test_rejected_blocked(self):
        self.assertIn("Rejected", run("CCD-4 x")[1][0])
        self.assertEqual(len(run("CCD-1 CCD-4 x")[1]), 1)                # jeden zly klucz wystarczy

    def test_only_platform_bot_skips(self):
        self.assertTrue(run("bez klucza", BOT)[0])
        skip, errors, _ = run("Bump dependency", "dependabot[bot]")
        self.assertFalse(skip)
        self.assertTrue(errors)


if __name__ == "__main__":
    unittest.main()
