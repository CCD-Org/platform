# Forge: przejscie z konta micpic na Martel Cloud Creations (FRG-63)

Cel: CI nie wdraza juz z osobistego konta micpic, tylko z dedykowanego konta Martel Cloud Creations, a aplikacje Forge
sa w przestrzeni deweloperskiej Martel (vendor 778150578, przestrzen *Martel Cloud Creations*
57d846f1-b4e4-4c29-aa8d-15bf7fcfa580).

## Co dzis dziala na koncie micpic

| Gdzie | Co | Uzywa |
|---|---|---|
| Org var `FORGE_EMAIL` + secret `FORGE_API_TOKEN` | deploy Forge wszystkich aplikacji (`scripts/cicd/forge.py`) | wszystkie repo aplikacji Forge |
| Admin stron | `forge install` / upgrade wymaga admina strony | POC, hobly.atlassian.net (work-attributes i sprint-summary PROD), hobly-uat.atlassian.net (sprint-summary UAT) |
| Org var `JIRA_USER` + secret `JIRA_API_TOKEN` | jira-sync, przejscia w Jira z CI | wszystkie repo |
| Secret `QMETRY_API_KEY` | wyniki testow do QMetry (klucz zwykle przypisany do osoby) | nightly-tests |
| Zmienne srodowiskowe uzytkownika `FORGE_EMAIL` / `FORGE_API_TOKEN` | lokalne `forge logs`, `forge developer-spaces list` | lokalnie |

Nadpisania w repo (zostaja bez zmian): app-work-attributes `prod` FORGE_SITE=hobly.atlassian.net; app-sprint-summary
`prod` FORGE_SITE=hobly.atlassian.net, `uat` FORGE_SITE=hobly-uat.atlassian.net.

## Sprawdzenie kont: workflow `credentials`

`.github/workflows/credentials.yml` + `scripts/cicd/credentials.py` (tylko odczyt, bez e-maili i tokenow w logu):

| Sprawdzenie | Co |
|---|---|
| `jira` | logowanie JIRA_USER; BROWSE_PROJECTS, EDIT_ISSUES, TRANSITION_ISSUES, ADD_COMMENTS w projektach z katalogu + domyslnym + RM |
| `forge-sites` | konto FORGE_EMAIL jest adminem stron z FORGE_SITE + `forge.check_sites` (hobly, hobly-uat) |
| `forge-spaces` | `forge developer-spaces list` widzi przestrzenie z `forge.developer_spaces` - po id (nazwa moze sie zmienic) albo nazwie; brak = ostrzezenie |
| `qmetry` | QMETRY_API_KEY czyta foldery cykli w projektach z `qmetry.projects` |

Uruchamiaj recznie (Actions -> credentials -> Run workflow) **przed** i **po** kazdej zmianie zmiennych/sekretow; co
poniedzialek uruchamia sie sam (wygasly token = czerwony run zanim zatrzyma deploy). Stan na koncie micpic 2027-01-02
(lokalnie): wszystko ok.

## Faza 0 - nowe konto CI

1. [ ] Jedno konto Atlassian Martel dla calego CI: deploy Forge, jira-sync i QMetry (decyzja 2027-01-02)
2. [ ] Rola **Developer** w przestrzeni Martel (Admin tylko jesli CI ma przenosic aplikacje)
3. [ ] **Admin strony** na POC oraz na hobly i hobly-uat (dla aplikacji, ktore tam sie instaluja)
4. [ ] Dostep do projektow CCD, CCD2, RM, FRG, MDP z uprawnieniami jak micpic (jira-sync) i uzytkownik QMetry
6. [ ] Dostep do przestrzeni deweloperskiej vendora **hobly** (dla app-sprint-summary) - rola Developer
5. [ ] Token API i klucz QMetry - zapisuje wlasciciel, nigdy przez czat

## Faza 1 - przeniesienie aplikacji

*Transfer app* w konsoli deweloperskiej (aplikacja -> Settings -> Transfer app). Trzeba byc **Adminem w obu**
przestrzeniach; nie 1-2 dnia miesiaca. App id i `manifest.yml` sie nie zmieniaja; zmienne Forge platforma ustawia przy
kazdym deployu (`FORGE_VAR_*`).

| Aplikacja | Do Martel? | Uwagi |
|---|---|---|
| app-burnup | **tak, pierwsza** | listing w Marketplace pod Martel |
| app-release-checks | tak | wewnetrzne narzedzie CI, prywatna |
| app-test-trends | tak | wewnetrzne narzedzie CI, prywatna |
| app-work-attributes | tak | prywatna, PROD na hobly; po burnupie sprawdzic, ze instalacje przetrwaly transfer |
| app-sprint-summary | **nie - do przestrzeni vendora hobly** | przejmuje listing Connect hobly (`pl.hobly.at.onepager`); Marketplace listuje tylko z przestrzeni vendora, ktory ma listing. Transfer robi Admin obu przestrzeni (CCD-Org i hobly) |

Po przeniesieniu sprint-summary dopisz id przestrzeni vendora hobly do `forge.developer_spaces` w `config.yaml`.
Po kazdym transferze: nowe konto CI dostaje w aplikacji role **Deployer** (lub Admin) - takze w sprint-summary w przestrzeni hobly.
Po wszystkich transferach przestrzen CCD-Org jest pusta (mozna ja zostawic do testow).

## Faza 2 - przelaczenie CI (po jednej zmiennej)

1. [ ] `FORGE_EMAIL` / `FORGE_API_TOKEN` -> nowe konto; workflow `credentials` (forge-sites, forge-spaces), deploy TEST kazdej aplikacji, `forge logs`
2. [ ] `JIRA_USER` / `JIRA_API_TOKEN` -> nowe konto; workflow `credentials` (jira), jira-sync i przejscia przy nastepnym PR
3. [ ] `QMETRY_API_KEY` -> klucz nowego konta; workflow `credentials` (qmetry), nastepny nightly wysyla cykl
4. [ ] Lokalne zmienne uzytkownika -> nowe konto
5. Problem -> przywroc stare wartosci (micpic ma jeszcze wszystkie dostepy)

## Faza 3 - wylaczenie micpic

Dopiero po pelnym cyklu wydania (TEST -> UAT -> PROD) na nowym koncie:

- [ ] usun micpic z przestrzeni i rol aplikacji, zdejmij admina stron, gdzie juz niepotrzebny
- [ ] uniewaznij stare tokeny API i klucz QMetry
- [ ] przypomnienie o dacie wygasniecia nowego tokenu (wygasly token zatrzymuje wszystkie deploye)

## Decyzje (2027-01-02)

1. Jedno konto Martel dla calego CI (Forge, jira-sync, QMetry)
2. release-checks, test-trends i work-attributes przechodza do Martel
3. sprint-summary przechodzi do przestrzeni vendora hobly
4. jira-sync i QMetry tez schodza z micpic
