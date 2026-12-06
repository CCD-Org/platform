import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "cicd"))
import rm_epic  # noqa: E402
from common import config  # noqa: E402

CFG = config()
STEPS = rm_epic.order(CFG)       # Planning ... Done
NEXT = {a: b for a, b in zip(STEPS, STEPS[1:])}


class FakeJira:
    """Epik RM z liniowym workflow (tylko nastepny status) + Release zespolow pod nim."""

    def __init__(self, epic_status, children):
        self.st = {"RM-3": epic_status, **{k: s for k, s in children.items()}}
        self.children, self.comments = children, []

    def issue(self, key, fields="", expand=""):
        f = {"status": {"name": self.st[key]}}
        if key != "RM-3":
            f["parent"] = {"key": "RM-3"}
        return {"key": key, "fields": f}

    def search(self, jql, fields=""):
        return [{"key": k, "fields": {"status": {"name": self.st[k]}}} for k in self.children]

    def transitions(self, key):
        nxt = NEXT.get(self.st[key])
        return [{"id": nxt, "to": {"name": nxt}}] if nxt else []

    def do_transition(self, key, tid):
        self.st[key] = tid

    def comment(self, key, text):
        self.comments.append((key, text))


class RmEpicTest(unittest.TestCase):
    def test_all_done_walks_epic_to_done_step_by_step(self):
        j = FakeJira("In UAT Test", {"CCD-15": "Done", "CCD2-9": "Done"})
        msg = rm_epic.sync(j, CFG, "CCD-15")
        self.assertEqual(j.st["RM-3"], "Done")
        self.assertIn("Ready for PROD -> Done", msg)
        self.assertEqual(j.comments[0][0], "RM-3")

    def test_waits_for_other_team(self):
        j = FakeJira("In UAT Test", {"CCD-15": "Done", "CCD2-9": "In UAT Test"})
        msg = rm_epic.sync(j, CFG, "CCD-15")
        self.assertEqual(j.st["RM-3"], "In UAT Test")
        self.assertIn("CCD2-9 (In UAT Test)", msg)
        self.assertEqual(j.comments, [])

    def test_rejected_release_does_not_block(self):
        j = FakeJira("Ready for UAT Deployment", {"CCD-15": "Done", "CCD-7": "Rejected"})
        rm_epic.sync(j, CFG, "CCD-15")
        self.assertEqual(j.st["RM-3"], "Done")

    def test_already_done_is_noop_and_no_parent_is_skipped(self):
        j = FakeJira("Done", {"CCD-15": "Done"})
        self.assertIn("juz Done", rm_epic.sync(j, CFG, "CCD-15"))
        j.issue = lambda key, fields="", expand="": {"key": key, "fields": {}}
        self.assertIn("brak Epika", rm_epic.sync(j, CFG, "CCD-99"))

    def test_dry_run_changes_nothing(self):
        j = FakeJira("In UAT Test", {"CCD-15": "Done"})
        rm_epic.sync(j, CFG, "CCD-15", dry=True)
        self.assertEqual(j.st["RM-3"], "In UAT Test")


if __name__ == "__main__":
    unittest.main()
