# platform

Platforma CI/CD (symulacja): wspolne workflowy (reusable), orkiestrator wydan, bramki, onboarding komponentow.
Wszystko dziala z `main` tego repo. Opis: `cicd_v1_manifest.md`.

- `config.yaml` - konfiguracja platformy (nazwy statusow Jira, repo, zatwierdzajacy PROD)
- `catalog.yaml` - katalog komponentow (zrodlo prawdy, uzupelniany przez onboarding)
- `.github/workflows/` - workflowy reusable (wolane z komponentow) i wlasne (orchestrate, onboard, drift, backfill, platform-ci)
- `scripts/cicd/` - logika w Pythonie, `scripts/tests/` - testy jednostkowe
