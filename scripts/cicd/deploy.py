"""(Fake) deploy wersji na srodowisko: weryfikacja artefaktu, zapis env-state, smoke, auto-rollback."""
from __future__ import annotations

import argparse
import hashlib
import os
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

import yaml

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import env_state  # noqa: E402
import forge  # noqa: E402
from common import GitHub, config, current_repo_name, fail, http, log, now_iso, run_url, set_output  # noqa: E402


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def undeployed(comp: str, env: str, release_key: str) -> dict:
    """Stan 'nic nie wdrozone' (wersja none) - cel rollbacku pierwszego wdrozenia; previous() pomija 'none'."""
    return {"component": comp, "environment": env, "version": "none", "sha": "", "digest": "", "release": release_key,
            "deployedAt": now_iso(), "deployedBy": "platform (rollback)", "run": run_url(), "migrations": [], "flags": {}}


def attestation_cmd(path, owner: str, comp: str, cfg: dict) -> list:
    """Artefakt z repo komponentu, podpisany przez reusable workflow release-cut z repo platformy
    (bez --signer-workflow gh wymaga, by podpisujacy workflow byl z repo komponentu)."""
    signer = f"{owner}/{cfg['github']['platform_repo']}/.github/workflows/release-cut.yml"
    return ["gh", "attestation", "verify", str(path), "--repo", f"{owner}/{comp}", "--signer-workflow", signer]


def download_release(gh: GitHub, comp: str, version: str, workdir: Path):
    rel = gh.release_by_tag(comp, "v" + version)
    if not rel:
        fail(f"brak GitHub Release v{version} w {comp}")
    assets = {a["name"]: a for a in rel.get("assets", [])}
    tgz = next((n for n in assets if n.endswith(".tgz")), None)
    shaf = next((n for n in assets if n.endswith(".sha256")), None)
    if not tgz or not shaf:
        fail(f"Release v{version} bez assetu .tgz / .sha256")
    for n in (tgz, shaf):
        _, data, _ = http("GET", assets[n]["browser_download_url"], {"User-Agent": "cicd-platform"}, raw=True)
        (workdir / n).write_bytes(data)
    expected = (workdir / shaf).read_text(encoding="utf-8").split()[0]
    return workdir / tgz, "sha256:" + expected


def artifact_meta(path: Path, env: str):
    migrations, flags = [], {}
    with tarfile.open(path, "r:gz") as tar:
        names = tar.getnames()
        for n in names:
            if n.startswith("migrations/") and n.endswith(".sql"):
                migrations.append(Path(n).name.split("_", 1)[0])
        if "flags.yaml" in names:
            f = tar.extractfile("flags.yaml")
            data = yaml.safe_load(f.read()) if f else {}
            for k, v in ((data or {}).get("flags") or {}).items():
                flags[k] = bool((v or {}).get(env, False))
    return sorted(migrations), flags


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--env", required=True)
    ap.add_argument("--component")
    ap.add_argument("--version", default="")
    ap.add_argument("--file", help="lokalny artefakt (deploy TEST z builda main)")
    ap.add_argument("--digest", default="")
    ap.add_argument("--sha", default="")
    ap.add_argument("--mode", default="deploy", choices=["deploy", "rollback"])
    ap.add_argument("--release-key", default="")
    ap.add_argument("--simulate-failure", default="false")
    a = ap.parse_args()

    cfg, gh = config(), GitHub()
    comp, env = a.component or current_repo_name(), a.env
    prev = env_state.read(gh, env, comp)
    set_output("previous_sha", (prev or {}).get("sha", ""))
    version = a.version
    if a.mode == "rollback":
        target = env_state.previous(env_state.history(gh, env, comp), (prev or {}).get("version"))
        if not target:
            # pierwsze wdrozenie na tym srodowisku - nie ma do czego wracac: (fake) usuniecie komponentu
            if (prev or {}).get("version") in (None, "none"):
                log(f"rollback {env}/{comp}: nic nie jest wdrozone - bez zmian")
                return
            env_state.write(gh, env, comp, undeployed(comp, env, a.release_key), "undeploy")
            log(f"rollback {env}/{comp}: {(prev or {}).get('version')} -> none (brak poprzedniej wersji = undeploy)")
            return
        version = target["version"]
        log(f"rollback {env}/{comp}: {(prev or {}).get('version')} -> {version}")
    if not version:
        fail("brak --version")

    work = Path(tempfile.mkdtemp())
    if a.file:
        path = Path(a.file)
        digest = "sha256:" + sha256(path)
        if a.digest and a.digest != digest:
            fail(f"digest artefaktu {digest} != {a.digest}")
        sha = a.sha or os.environ.get("GITHUB_SHA", "")
    else:
        path, expected = download_release(gh, comp, version, work)
        digest = "sha256:" + sha256(path)
        if digest != expected:
            fail(f"digest {digest} != {expected} z Release (artefakt inny niz zbudowany)")
        if env in ("uat", "prod") and cfg["github"].get("verify_attestation", True):
            r = subprocess.run(attestation_cmd(path, gh.owner, comp, cfg), capture_output=True, text=True)
            log((r.stdout + r.stderr)[-3000:])
            if r.returncode != 0:
                fail("weryfikacja attestation nie powiodla sie")
        sha = gh.commit(comp, "v" + version)["sha"]

    if forge.is_forge(path):   # aplikacja Forge: prawdziwy deploy (forge deploy + install) przed zapisem env-state
        forge.deploy(path, env)
    migrations, flags = artifact_meta(path, env)
    record = {
        "component": comp, "environment": env, "version": version, "sha": sha, "digest": digest,
        "release": a.release_key, "deployedAt": now_iso(), "deployedBy": os.environ.get("GITHUB_ACTOR", ""),
        "run": run_url(), "migrations": migrations, "flags": flags,
    }
    env_state.write(gh, env, comp, record, "rollback" if a.mode == "rollback" else "deploy")
    log(f"(fake) wdrozono {comp} {version} na {env}; migracje: {', '.join(migrations) or 'brak'}")

    state = env_state.read(gh, env, comp)
    ok = bool(state) and state.get("version") == version and state.get("digest") == digest
    if a.simulate_failure.lower() == "true":
        log("simulate_failure=true - smoke celowo nieudany")
        ok = False
    if not ok:
        if prev and prev.get("version") not in (None, "none"):
            env_state.write(gh, env, comp, {**prev, "deployedAt": now_iso(), "run": run_url(), "deployedBy": "platform (auto-rollback)"}, "auto-rollback")
            log(f"auto-rollback {env}/{comp} -> {prev.get('version')}")
        else:
            env_state.write(gh, env, comp, undeployed(comp, env, a.release_key), "auto-rollback")
            log(f"auto-rollback {env}/{comp} -> none (pierwsze wdrozenie)")
        fail(f"smoke {env}/{comp} {version} nieudany")
    log("smoke OK")


if __name__ == "__main__":
    main()
