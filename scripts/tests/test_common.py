import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "cicd"))
from common import first_line, keys_in, semver_key, topo_sort, version_ge  # noqa: E402


class CommonTest(unittest.TestCase):
    def test_keys(self):
        self.assertEqual(keys_in("CICD-12 fix CICD-12 i AB2-7 (#5)"), ["CICD-12", "AB2-7"])
        self.assertEqual(keys_in("Revert \"CICD-3 opis\""), ["CICD-3"])
        self.assertEqual(keys_in("bez klucza"), [])

    def test_first_line(self):
        self.assertEqual(first_line("a\nb"), "a")
        self.assertEqual(first_line(""), "")

    def test_semver(self):
        self.assertEqual(semver_key("v1.4.2"), (1, 4, 2))
        self.assertEqual(semver_key("1.4.0-main.7"), (1, 4, 0))
        self.assertTrue(version_ge("1.4.0", "1.3.9"))
        self.assertFalse(version_ge("1.2.0", "1.3.0"))

    def test_topo(self):
        order = topo_sort(["web", "api", "batch"], {"web": ["api"], "batch": ["api"]})
        self.assertLess(order.index("api"), order.index("web"))
        self.assertLess(order.index("api"), order.index("batch"))
        with self.assertRaises(ValueError):
            topo_sort(["a", "b"], {"a": ["b"], "b": ["a"]})


if __name__ == "__main__":
    unittest.main()
