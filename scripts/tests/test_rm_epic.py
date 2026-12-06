import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "cicd"))
import rm_epic  # noqa: E402
from common import config  # noqa: E402

CFG = config()
STEPS = rm_epic.order(CFG)       # Planning ... Done


class FakeJira:
    """Epik RM + Release zespolow pod nim. linear=True: tylko sasiednie statusy; False: all-to-all."""

    def __init__(self, epic_status, children, linear=False):
        self.st = {"RM-3": epic_status, **children}
        self.children, self.linear, self.comments, self.moves = children, linear, [], []

    def issue(self, key, fields="", expand=""):
        f = {"status": {"name": self.st[key]}}
        if key != "RM-3":
            f["parent"] = {"key": "RM-3"}
        return {"key": key, "fields": f}

    def search(self, jql, fields=""):
        return [{"key": k, "fields": {"status": {"name": self.st[k]}}} for k in self.children]

    def transitions(self, key):
        i = STEPS.index(self.st[key])
        names = [s for j, s in enumerate(STEPS) if not self.linear or abs(i - j) == 1]
        return [{"id": s, "to": {"name": s}} for s in names]

    def do_transition(self, key, tid):
        self.moves.append(tid)
        self.st[key] = tid

    def comment(self, key, text):
        self.comments.append((key, text))


class RmEpicTest(unittest.TestCase):
    def test_follows_least_advanced_release(self):
        j = FakeJira("Planning", {"CCD-15": "In UAT Test", "CCD2-9": "Ready for UAT Deployment"})
        rm_epic.sync(j, CFG, "CCD-15")
        self.assertEqual(j.st["RM-3"], "Ready for UAT Deployment")       # wszystkie odciete
        j.st["CCD2-9"] = "In UAT Test"
        rm_epic.sync(j, CFG, "CCD2-9")
        self.assertEqual(j.st["RM-3"], "In UAT Test")                    # wszystkie na UAT
        j.st.update({"CCD-15": "Done", "CCD2-9": "Done"})
        rm_epic.sync(j, CFG, "CCD-15")
        self.assertEqual(j.st["RM-3"], "Done")
        self.assertEqual(j.moves, ["Ready for UAT Deployment", "In UAT Test", "Done"])   # all-to-all: jeden skok

    def test_ready_for_cut_when_all_teams_are(self):
        j = FakeJira("Planning", {"CCD-15": "Ready for Cut", "CCD2-9": "Planning"})
        self.assertIn("bez zmian", rm_epic.sync(j, CFG, "CCD-15"))         # jeden zespol jeszcze planuje
        self.assertEqual((j.st["RM-3"], j.comments), ("Planning", []))
        j.st["CCD2-9"] = "Ready for Cut"
        rm_epic.sync(j, CFG, "CCD2-9")
        self.assertEqual(j.st["RM-3"], "Ready for Cut")                    # wszystkie zespoly w Ready for Cut
        j.st["CCD-15"] = "Ready for UAT Deployment"
        rm_epic.sync(j, CFG, "CCD-15")
        self.assertEqual(j.st["RM-3"], "Ready for Cut")                    # CCD2 jeszcze nie odciety

    def test_never_back_to_planning(self):
        j = FakeJira("Ready for Cut", {"CCD-15": "Ready for UAT Deployment", "CCD2-9": "Planning"})   # odciecie CCD2 zablokowane
        rm_epic.sync(j, CFG, "CCD2-9")
        self.assertEqual((j.st["RM-3"], j.moves), ("Ready for Cut", []))

    def test_rollback_moves_epic_back(self):
        j = FakeJira("Done", {"CCD-15": "Ready for PROD"})
        rm_epic.sync(j, CFG, "CCD-15")
        self.assertEqual(j.st["RM-3"], "Ready for PROD")

    def test_linear_workflow_steps_one_by_one(self):
        j = FakeJira("Ready for UAT Deployment", {"CCD-15": "Done"}, linear=True)
        msg = rm_epic.sync(j, CFG, "CCD-15")
        self.assertEqual(j.moves, ["In UAT Test", "Ready for PROD", "Done"])
        self.assertIn("-> Done", msg)

    def test_rejected_release_does_not_count(self):
        j = FakeJira("In UAT Test", {"CCD-15": "Done", "CCD-7": "Rejected"})
        rm_epic.sync(j, CFG, "CCD-15")
        self.assertEqual(j.st["RM-3"], "Done")

    def test_noop_no_parent_and_dry_run(self):
        j = FakeJira("Done", {"CCD-15": "Done"})
        self.assertIn("juz Done", rm_epic.sync(j, CFG, "CCD-15"))
        j2 = FakeJira("In UAT Test", {"CCD-15": "Done"})
        rm_epic.sync(j2, CFG, "CCD-15", dry=True)
        self.assertEqual(j2.st["RM-3"], "In UAT Test")
        j2.issue = lambda key, fields="", expand="": {"key": key, "fields": {}}
        self.assertIn("brak Epika", rm_epic.sync(j2, CFG, "CCD-99"))


if __name__ == "__main__":
    unittest.main()
