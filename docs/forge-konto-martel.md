# Forge: przejscie z konta micpic na Martel Cloud Creations (FRG-63)

Cel: CI nie wdraza juz z osobistego konta micpic, tylko z dedykowanego konta Martel Cloud Creations, a aplikacje Forge
sa w przestrzeni deweloperskiej Martel (vendor 778150578, przestrzen *Martel Cloud Crations*
57d846f1-b4e4-4c29-aa8d-15bf7fcfa580).

## Co dzis dziala na koncie micpic

| Gdzie | Co | Uzywa |
|---|---|---|
| Org var `FORGE_EMAIL` + secret `FORGE_API_TOKEN` | deploy Forge wszystkich aplikacji (`scripts/cicd/forge.py`) | wszystkie repo aplikacji Forge |
| Admin stron | `forge install` / upgrade wymaga admina strony | POC, hobly.atlassian.net (work-attributes i sprint-summary PROD), hobly-uat.atlassian.net (sprint-summary UAT) |
| Org var `JIRA_USER` + secret `JIRA_API_TOKEN` | jira-sync, przejscia w Jira z CI (do potwierdzenia, czy to to samo konto) | wszystkie repo |
| Secret `QMETRY_API_KEY` | wyniki testow do QMetry (klucz zwykle przypisany do osoby) | nightly-tests |
| Zmienne srodowiskowe uzytkownika `FORGE_EMAIL` / `FORGE_API_TOKEN` | lokalne `forge logs`, `forge developer-spaces list` | lokalnie |

Nadpisania w repo (zostaja bez zmian): app-work-attributes `prod` FORGE_SITE=hobly.atlassian.net; app-sprint-summary
`prod` FORGE_SITE=hobly.atlassian.net, `uat` FORGE_SITE=hobly-uat.atlassian.net.

## Faza 0 - nowe konto CI

1. [ ] Dedykowane konto Atlassian w domenie Martel (nie osobiste)
2. [ ] Rola **Developer** w przestrzeni Martel (Admin tylko jesli CI ma przenosic aplikacje)
3. [ ] **Admin strony** na POC oraz na hobly i hobly-uat (dla aplikacji, ktore tam sie instaluja)
4. [ ] Jesli przejmuje jira-sync: dostep do projektow CCD, CCD2, RM, FRG, MDP z uprawnieniami jak micpic
5. [ ] Token API (i ewentualnie klucz QMetry) - zapisuje wlasciciel, nigdy przez czat

## Faza 1 - przeniesienie aplikacji

*Transfer app* w konsoli deweloperskiej (aplikacja -> Settings -> Transfer app). Trzeba byc **Adminem w obu**
przestrzeniach; nie 1-2 dnia miesiaca. App id i `manifest.yml` sie nie zmieniaja; zmienne Forge platforma ustawia przy
kazdym deployu (`FORGE_VAR_*`).

| Aplikacja | Do Martel? | Uwagi |
|---|---|---|
| app-burnup | **tak, pierwsza** | listing w Marketplace pod Martel |
| app-release-checks | do decyzji | wewnetrzne narzedzie CI, prywatna |
| app-test-trends | do decyzji | wewnetrzne narzedzie CI, prywatna |
| app-work-attributes | do decyzji | prywatna, PROD na hobly; sprawdzic po burnupie, ze instalacje przetrwaly transfer |
| app-sprint-summary | **raczej nie** | przejmuje listing Connect hobly (`pl.hobly.at.onepager`) - musi zostac w przestrzeni vendora hobly |

Po kazdym transferze: nowe konto CI dostaje w aplikacji role **Deployer** (lub Admin).

## Faza 2 - przelaczenie CI (po jednej zmiennej)

1. [ ] `FORGE_EMAIL` / `FORGE_API_TOKEN` -> nowe konto; deploy TEST kazdej aplikacji, `forge install list`, `forge logs`
2. [ ] `JIRA_USER` / `JIRA_API_TOKEN` -> nowe konto; jira-sync i przejscia przy nastepnym PR
3. [ ] `QMETRY_API_KEY` -> klucz nowego konta; nastepny nightly wysyla cykl
4. [ ] Lokalne zmienne uzytkownika -> nowe konto
5. Problem -> przywroc stare wartosci (micpic ma jeszcze wszystkie dostepy)

## Faza 3 - wylaczenie micpic

Dopiero po pelnym cyklu wydania (TEST -> UAT -> PROD) na nowym koncie:

- [ ] usun micpic z przestrzeni i rol aplikacji, zdejmij admina stron, gdzie juz niepotrzebny
- [ ] uniewaznij stare tokeny API i klucz QMetry
- [ ] przypomnienie o dacie wygasniecia nowego tokenu (wygasly token zatrzymuje wszystkie deploye)

## Decyzje do podjecia

1. Dedykowane konto Martel (zalecane) czy wlasne konto Martel?
2. Czy release-checks, test-trends i work-attributes tez przechodza do Martel?
3. sprint-summary zostaje w przestrzeni vendora hobly (zalecane)?
4. Czy jira-sync i QMetry tez schodza z micpic, czy tylko deploy Forge?
