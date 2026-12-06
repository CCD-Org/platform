import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "cicd"))
import common  # noqa: E402


class RacingJira(common.Jira):
    """Status zmienia rownolegly przebieg miedzy odczytem a POST (dwa PR-y tej samej Story otwarte naraz)."""

    def __init__(self, after_post_status):
        self.status, self.after = "To Do", after_post_status

    def issue(self, key, fields="", expand=""):
        return {"key": key, "fields": {"status": {"name": self.status}}}

    def req(self, method, path, body=None):
        if method == "GET":
            return {"transitions": [{"id": "21", "to": {"name": "In Progress"}}]}
        self.status = self.after
        raise common.HttpError(400, "Can't move", path)


class TransitionRaceTest(unittest.TestCase):
    def test_concurrent_move_to_same_status_is_ok(self):
        self.assertFalse(RacingJira("In Progress").transition_to("CCD2-8", "In Progress"))

    def test_other_failure_still_raises(self):
        with self.assertRaises(common.HttpError):
            RacingJira("To Do").transition_to("CCD2-8", "In Progress")


if __name__ == "__main__":
    unittest.main()
