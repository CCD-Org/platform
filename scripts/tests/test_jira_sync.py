import os
import sys
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "cicd"))
import jira_sync  # noqa: E402
from common import config  # noqa: E402

JC = config()["jira"]


class FakeJira:
    def __init__(self, issues):
        self.issues, self.moves = issues, []

    def issue(self, key, fields=None):
        return self.issues.get(key)

    def transition_to(self, key, status):
        self.moves.append((key, status))


def issue(itype, status):
    return {"fields": {"issuetype": {"name": itype}, "status": {"name": status}}}


class JiraSyncTest(unittest.TestCase):
    def test_pr_opened_moves_only_story_bug_in_todo(self):
        j = FakeJira({"AB-1": issue("Story", JC["todo"]), "AB-2": issue("Task", JC["todo"]),
                      "AB-3": issue("Bug", JC["in_progress"]), "AB-4": issue("Bug", JC["todo"])})
        jira_sync.pr_opened(SimpleNamespace(title="AB-1 AB-2 AB-3 AB-4 AB-9 x"), j, JC)
        self.assertEqual(j.moves, [("AB-1", JC["in_progress"]), ("AB-4", JC["in_progress"])])


if __name__ == "__main__":
    unittest.main()
