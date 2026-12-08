"""Testy Pythona komponentu (unittest, katalog tests/) -> raport JUnit XML dla importu wynikow (qmetry_report.py).

Uruchamiane z katalogu repo komponentu, tak jak w ci.yml (python -m unittest discover -s tests):
    python .platform/scripts/cicd/junit.py --out ../reports/python.xml
Identyfikator testu = "tests.<modul>.<klasa>.<metoda>" (konwencja przypadkow "AT <komponent> <id>" w QMetry).
Kod wyjscia 1, gdy ktorys test nie przeszedl (raport i tak powstaje).
"""
from __future__ import annotations

import argparse
import os
import sys
import time
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

PREFIX = "tests."


class _Result(unittest.TextTestResult):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.rows, self._t0 = [], 0.0

    def startTest(self, test):
        self._t0 = time.perf_counter()
        super().startTest(test)

    def _row(self, test, outcome, msg=""):
        self.rows.append((test.id(), outcome, msg, time.perf_counter() - self._t0))

    def addSuccess(self, test):
        super().addSuccess(test)
        self._row(test, "pass")

    def addFailure(self, test, err):
        super().addFailure(test, err)
        self._row(test, "failure", self._exc_info_to_string(err, test))

    def addError(self, test, err):
        super().addError(test, err)
        self._row(test, "error", self._exc_info_to_string(err, test))

    def addSkip(self, test, reason):
        super().addSkip(test, reason)
        self._row(test, "skipped", reason)

    def addExpectedFailure(self, test, err):
        super().addExpectedFailure(test, err)
        self._row(test, "pass")

    def addUnexpectedSuccess(self, test):
        super().addUnexpectedSuccess(test)
        self._row(test, "failure", "unexpected success")


def to_xml(rows, suite: str = "tests") -> ET.Element:
    """[(id, outcome, msg, czas)] -> <testsuites>; id "test_app.AppTest.test_x" -> classname "tests.test_app.AppTest"."""
    root = ET.Element("testsuites")
    ts = ET.SubElement(root, "testsuite", name=suite, tests=str(len(rows)),
                       failures=str(sum(r[1] == "failure" for r in rows)),
                       errors=str(sum(r[1] == "error" for r in rows)),
                       skipped=str(sum(r[1] == "skipped" for r in rows)),
                       time=f"{sum(r[3] for r in rows):.3f}")
    for tid, outcome, msg, secs in rows:
        cls, _, name = (PREFIX + tid).rpartition(".")
        tc = ET.SubElement(ts, "testcase", classname=cls, name=name, time=f"{secs:.3f}")
        if outcome != "pass":
            el = ET.SubElement(tc, outcome, message=(msg.strip().splitlines() or [""])[-1][:200])
            el.text = msg
    return root


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default="tests")
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    if not Path(a.start).is_dir():
        print(f"brak katalogu {a.start} - bez testow Pythona")
        return 0
    sys.path.insert(0, os.getcwd())   # jak python -m unittest: importy z katalogu repo
    suite = unittest.defaultTestLoader.discover(a.start)
    runner = unittest.TextTestRunner(verbosity=2, resultclass=_Result)
    result = runner.run(suite)
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    ET.ElementTree(to_xml(result.rows)).write(out, encoding="utf-8", xml_declaration=True)
    print(f"JUnit: {out} ({len(result.rows)} testow)")
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
