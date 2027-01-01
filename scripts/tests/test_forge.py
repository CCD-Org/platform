import io
import json
import os
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "cicd"))
import forge  # noqa: E402
import sbom  # noqa: E402
from common import config  # noqa: E402

LOCK = {"lockfileVersion": 3, "packages": {
    "": {"name": "app-release-checks", "version": "0.1.0"},
    "node_modules/@forge/api": {"version": "5.2.0"},
    "node_modules/react": {"version": "18.3.1"},
    "node_modules/a/node_modules/react": {"version": "17.0.2"},
    "node_modules/jest": {"version": "29.7.0", "dev": True}}}


def tgz(files: dict) -> Path:
    path = Path(tempfile.mkdtemp()) / "a.tgz"
    with tarfile.open(path, "w:gz") as tar:
        for n, body in files.items():
            ti = tarfile.TarInfo(n)
            ti.size = len(body)
            tar.addfile(ti, io.BytesIO(body))
    return path


class ForgeTest(unittest.TestCase):
    def test_detects_forge_artifact(self):
        self.assertTrue(forge.is_forge(tgz({"manifest.yml": b"app: {}", "src/index.js": b""})))
        self.assertFalse(forge.is_forge(tgz({"src/app.py": b""})))

    def test_environment_mapping(self):
        self.assertEqual([forge.forge_env(e, config()) for e in ("test", "uat", "prod")], ["development", "staging", "production"])

    def test_variable_args_never_carry_the_value(self):
        args = forge.variable_args("development", "QMETRY_API_KEY")
        self.assertIn("--read-secret-value", args)
        self.assertEqual(args[-1], "QMETRY_API_KEY")

    def test_app_variables_and_install_args(self):
        self.assertEqual(forge.app_variables({"FORGE_VAR_QMETRY_API_KEY": "k", "FORGE_VAR_EMPTY": "", "PATH": "x"}),
                         {"QMETRY_API_KEY": "k"})
        self.assertEqual(forge.install_args("x.atlassian.net", "staging", "jira", True)[:3], ["install", "--upgrade", "--site"])
        self.assertIn("--confirm-scopes", forge.install_args("x.atlassian.net", "staging", "jira", False))

    def test_only_declared_variables_are_set_others_unset(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(forge.declared_variables(Path(d)), [])                       # brak component.yaml
            Path(d, "component.yaml").write_text("name: app-x\nforgeVariables: [QMETRY_API_KEY]\n", encoding="utf-8")
            self.assertEqual(forge.declared_variables(Path(d)), ["QMETRY_API_KEY"])
        avail = {"QMETRY_API_KEY": "k", "OTHER": "o"}
        self.assertEqual(forge.plan_variables(["QMETRY_API_KEY"], avail), ({"QMETRY_API_KEY": "k"}, ["OTHER"]))
        self.assertEqual(forge.plan_variables([], avail), ({}, ["OTHER", "QMETRY_API_KEY"]))   # app bez zmiennych: usun wszystkie
        with self.assertRaises(SystemExit):
            forge.plan_variables(["MISSING"], avail)
        self.assertEqual(forge.unset_args("production", "OTHER"), ["variables", "unset", "--environment", "production", "OTHER"])

    def test_sites_list(self):
        self.assertEqual(forge.sites("https://a.atlassian.net/, b.atlassian.net ,a.atlassian.net,"), ["a.atlassian.net", "b.atlassian.net"])
        self.assertEqual(forge.sites("x.atlassian.net"), ["x.atlassian.net"])
        self.assertEqual(forge.sites(" , "), [])

    def test_exclusive_environments_uninstall_other_env_on_same_site(self):
        d = Path(tempfile.mkdtemp())
        self.assertEqual(forge.exclusive_environments(d, config()), [])
        (d / "component.yaml").write_text("forgeExclusiveEnvironments: [uat, prod]\n", encoding="utf-8")
        ex = forge.exclusive_environments(d, config())
        self.assertEqual(ex, ["staging", "production"])
        out = 'Fetching installations...\n' + json.dumps([
            {"environment": "production", "site": "hobly.atlassian.net", "product": "Jira"},
            {"environment": "development", "site": "hobly.atlassian.net", "product": "Jira"},
            {"environment": "production", "site": "other.atlassian.net", "product": "Jira"},
            {"environment": "staging", "site": "hobly.atlassian.net", "product": "Confluence"}])
        inst = forge.parse_installations(out)
        self.assertEqual(len(inst), 4)
        self.assertEqual(forge.to_uninstall(inst, "hobly.atlassian.net", "jira", "staging", ex), ["production"])
        self.assertEqual(forge.to_uninstall(inst, "hobly.atlassian.net", "jira", "production", ex), [])
        self.assertEqual(forge.to_uninstall(inst, "hobly.atlassian.net", "jira", "development", ex), [])   # poza grupa
        self.assertEqual(forge.to_uninstall(inst, "hobly.atlassian.net", "jira", "staging", []), [])
        self.assertEqual(forge.parse_installations("no json"), [])
        self.assertEqual(forge.uninstall_args("h.atlassian.net", "production", "jira"),
                         ["uninstall", "--site", "h.atlassian.net", "--product", "jira", "--environment", "production", "--non-interactive"])
        (d / "component.yaml").write_text("forgeExclusiveEnvironments: uat\n", encoding="utf-8")
        with self.assertRaises(SystemExit):
            forge.exclusive_environments(d, config())

    def test_licensed_app_production_is_installed_by_marketplace(self):
        d = Path(tempfile.mkdtemp())
        self.assertFalse(forge.licensed(d))
        (d / "manifest.yml").write_text("app:\n  id: x\n  licensing:\n    enabled: true\n", encoding="utf-8")
        self.assertTrue(forge.licensed(d))
        self.assertTrue(forge.marketplace_installs("production", True))
        self.assertFalse(forge.marketplace_installs("staging", True))
        self.assertFalse(forge.marketplace_installs("development", True))
        self.assertFalse(forge.marketplace_installs("production", False))
        for text in ("app:\n  id: x\n", "app:\n  licensing:\n    enabled: false\n", "app:\n  licensing: yes\n", "- a\n"):
            (d / "manifest.yml").write_text(text, encoding="utf-8")
            self.assertFalse(forge.licensed(d), text)

    def test_products_from_manifest_compatibility(self):
        d = Path(tempfile.mkdtemp())
        self.assertEqual(forge.products(d), ["jira"])
        (d / "manifest.yml").write_text("app:\n  id: x\n", encoding="utf-8")
        self.assertEqual(forge.products(d, "confluence"), ["confluence"])
        (d / "manifest.yml").write_text("app:\n  compatibility:\n    confluence:\n      required: false\n    jira:\n      required: true\n", encoding="utf-8")
        self.assertEqual(forge.products(d), ["jira", "confluence"])   # wymagany pierwszy
        (d / "manifest.yml").write_text("app:\n  compatibility:\n    jira:\n      required: true\n    bitbucket:\n      required: false\n", encoding="utf-8")
        self.assertEqual(forge.products(d), ["jira"])
        (d / "manifest.yml").write_text("app:\n  compatibility:\n    confluence:\n      required: false\n", encoding="utf-8")
        self.assertEqual(forge.products(d), ["jira"])   # bez wymaganego - domyslny

    def test_install_refusal_with_exit_code_zero_is_a_failure(self):
        import subprocess
        ok = subprocess.CompletedProcess([], 0, "Upgrade complete!", "")
        refused = subprocess.CompletedProcess([], 0, "Your app is already installed in Jira on x.atlassian.net.", "")
        self.assertTrue(forge.install_ok(ok))
        self.assertFalse(forge.install_ok(refused))
        self.assertFalse(forge.install_ok(subprocess.CompletedProcess([], 1, "", "err")))

    def test_npm_lock_sbom(self):
        pk = sbom.packages_npm(json.dumps(LOCK))
        self.assertEqual(pk, [("@forge/api", "5.2.0"), ("react", "17.0.2"), ("react", "18.3.1")])   # bez dev
        bom = sbom.cyclonedx("app-release-checks", "0.1.0", "s", [("npm", n, v, "package-lock.json") for n, v in pk])
        self.assertEqual(bom["components"][0]["purl"], "pkg:npm/%40forge/api@5.2.0")
        snap = sbom.snapshot("app-release-checks", "s", "refs/heads/main", "0.1.0", [("npm", "react", "18.3.1", "package-lock.json")])
        self.assertIn("package-lock.json", snap["manifests"])

class DeployArgsTest(unittest.TestCase):
    def test_deploy_approves_major_version_rule(self):
        args = forge.deploy_args("development")
        self.assertEqual(args[:4], ["deploy", "--environment", "development", "--non-interactive"])
        self.assertEqual(args[args.index("--approve") + 1:], ["MAJOR_VERSION_RULE"])

if __name__ == "__main__":
    unittest.main()
