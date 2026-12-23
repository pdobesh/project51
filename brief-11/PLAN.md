# Plán: Brief 11 — Agent telemetry lakehouse

Stav: **schváleno vlastníkem 2026-12-23, implementace čeká na jeho pokyn.** Nic z toho ještě není
postavené. Zadání je beze změny v [BRIEF.md](BRIEF.md). Názvy souborů, rolí a tabulek jsou přesně
podle zadání. Cesty v tomto plánu jsou relativní ke složce `brief-11/` sdíleného repozitáře
`project51` (rozhodnutí R1); výjimkou jsou workflow, které GitHub čte jen z kořene.

Plán je česky, protože ho schvaluješ ty. Soubory repozitáře budou anglicky jako v celé sérii.

---

## 1. Co jsem ověřil (2026-12-23)

| Zjištění | Důsledek |
|---|---|
| `CLAUDE.md`, `data-interfaces-v1.md` a `reference-data-stack.md` nejsou nikde pod `C:\pokusy`. Zadání říká přečíst je před psaním kódu a že seznam polí je „fixed in `data-interfaces-v1.md`“. | **Blokuje kontrakty (krok 2) a probe (krok 0).** Viz R2. |
| `project51` je git repozitář (větev `main`, zatím bez commitu a bez remote) sdílený pěti sessions. Zadání mluví o „this repository“, `.github/workflows/`, prostředí `data` a OIDC rolích vázaných na jeden repozitář. | Rozhodnuto, viz R1. |
| Brief 10 (`project50`) nemá žádný výsledek živé evaluace: `evals/results/` neexistuje na žádné větvi, scoreboard v README říká „No live evaluation of the current configuration yet“. Formát ale je pevný: `evals/result.schema.json`, `schema_version` 1. | Kolektor evaluací jde napsat hned, ale **akceptační bod „mart reprodukuje scoreboard Briefu 10“ nejde splnit, dokud v Briefu 10 neproběhne živý běh.** Viz R3. |
| Drilly: `project43/results/` má 12 commitnutých výsledků (formát `schema: 1`, časy alertů, `within_max`) a 1 necommitnutý; `project44/results/` má 7 (jiný tvar: `rpo_seconds`, `rto_seconds`, `verdict`). | Dva parsery v jednom kolektoru. Čte se jen to, co je v připnutém commitu. Složky `results/evidence/` se nečtou. |
| Nahrávky agenta: `recordings/v1/<datum>/<case>/<mode>/runN/stepN.json` (odpověď Converse s `usage`, `latencyMs`, `toolUse`) a `results/gateway/agent-*.json` v projektech 46 až 50; kanárky v `project49/results/canary/`. | Zdroj pro Session B (`fct_agent_runs`, `fct_tool_calls`). Text promptů a odpovědí se do core tabulek nebere, jen počty, názvy nástrojů a hashe. |
| AWS (čtecí profil `claude-ro`): OIDC provider `token.actions.githubusercontent.com` existuje; Athena má jen workgroup `primary`, engine version 3 je dostupná; žádná Glue databáze; žádná role `rl-data-*`; sdílený state bucket `tfstate-<účet>-eu-north-1` existuje. | Bootstrap čte provider přes data source, jak chce zadání. Nic z Briefu 11 v účtu zatím není. |
| PyPI: `dbt-core` 1.12.8, `dbt-duckdb` 1.12.0, `dbt-athena` nejvýš **1.11.3** (verze 1.12 neexistuje), `duckdb` 2.0.1. | Viz R4. |
| Znovupoužitelné z dřívějších briefů: `tools/oidc_env.sh` a `tools/apply.py` (Brief 5b, 7, 8), golden testy politik `bootstrap/tests/roles.tftest.hcl` + `tools/check_golden.py` (Brief 6), subagent `public-repo-security`. Brief 5b zjistil, že `sub` má tvar s číselnými ID (`repo:<owner>@<id>/<repo>@<id>:…`). | Přenesu a upravím, nevymýšlím znovu. Přesný `sub` se přečte z prvního tokenu. |
| Lokálně: Python 3.12.10, Terraform 1.17.0, WSL Ubuntu 24.04. | dbt, kolektory a nástroje poběží ve WSL (LF konce řádků). |

---

## 2. Rozhodnutí, která potřebuji od tebe

**R1. Kde je repozitář — rozhodnuto 2026-12-23:** jeden sdílený repozitář `project51` pro Briefy 11
až 15 (vlastník: „repo je pro tento project vytvoreno - project51 a bude sdileno pro vsech techto 5
briefu“). Pro tento plán z toho plyne:

- Strom Briefu 11 leží pod `brief-11/`: `brief-11/contracts/`, `brief-11/collectors/`,
  `brief-11/fixtures/raw/`, `brief-11/dbt/`, `brief-11/bootstrap/`, `brief-11/infra/11-lake/`,
  `brief-11/tools/`, `brief-11/docs/`, `brief-11/results/lake/`. Další briefy na ně odkazují touto
  cestou. dbt projekt je jeden, v `brief-11/dbt/`.
- Commituji jen cesty pod `brief-11/`, bez `git add -A`, bez přepínání větví.
- Společné soubory v kořeni měním až po tvém souhlasu. Budu potřebovat: čtyři workflow v
  `.github/workflows/` (`ci.yml`, `terraform.yml`, `dbt-pr.yml`, `dbt-deploy.yml`, s
  `working-directory: brief-11`), řádky do `.gitignore` (`build/`, `target/`, stav a plány
  Terraformu, `backend.hcl`), konfiguraci gitleaks a subagenta `public-repo-security`. Návrh každé
  změny ti ukážu předem.
- `ci.yml` je povinný check celého repozitáře, takže jeho job musí běžet vždy (bez filtru na cesty);
  ostatní briefy do něj mohou přidat své joby.
- OIDC `sub` je stejný pro všechny workflow repozitáře. Role Briefu 11 proto v trust policy vážu
  navíc na konkrétní soubor workflow (`job_workflow_ref` na `main`, `workflow` u pull requestu), jak
  to dělal Brief 5b, aby je nemohlo převzít workflow jiného briefu.
- Klíče stavu: `project51/brief-11/bootstrap/…` a `project51/brief-11/11-lake/…`. Tag `Repo = project51`.

Požadavek ze session Briefu 12 (zatím jen návrh, rozhodne se v `data-interfaces-v1.md`): sloupce
`batch_id` a `content_sha256` ve `stg_events` a makro `stg_events()`. `batch_id` v návrhu obálky už
je; `content_sha256` přidám, pokud to schválíš.

**R2. Tři chybějící dokumenty.** Buď mi je pošli (pokud existují), nebo je ve fázi A0 navrhnu já:
`data-interfaces-v1.md` (obálka a pole čtyř typů událostí, návrh v oddílu 4), `reference-data-stack.md`
(ověřené verze, limity a seznam probe volání) a `CLAUDE.md` (pravidla série: kdo smí co v AWS, co se
nikdy necommituje, bezpečnostní brána). Kód kontraktů začnu psát až po tvém schválení
`data-interfaces-v1.md`. Tyto dokumenty jsou společné pro všech pět briefů (chybí i sessions Briefů 12
a 14) a patří do kořene repozitáře, takže je tam uložím až s tvým souhlasem; návrhy připravím v
`brief-11/docs/drafts/`.

**R3. Evaluační data, dokud Brief 10 nemá živý běh.** Doporučuji: kolektor napsat proti
`result.schema.json` a v Session A ho živit malým výsledkovým souborem ve stejném formátu, označeným
`synthetic = true`. Jakmile Brief 10 commitne skutečný výsledek, připneš commit a porovnání se
scoreboardem se doplní. Do té doby bude v README u toho bodu napsáno „nesplněno, čeká na Brief 10“.
Alternativa: navíc načíst starší výsledky Briefu 5 a 6 (`results/agent/v1/2026-12-15.json`, 15 případů
krát 3 pokusy) jako druhý, skutečný zdroj; je to další parser pro formát, který už se nepoužívá.

**R4. Verze dbt.** Připnu `dbt-core` 1.12.x, `dbt-athena` 1.11.3 a `dbt-duckdb` 1.12.0 s hashi. První
věc ve fázi A4 je ověřit, že oba adaptéry pod jedním jádrem projdou `dbt parse` a `dbt debug`. Když
resolver nebo běh odmítne, spadnu na 1.11.x u všech tří a zapíšu odchylku do ADR.

**R5. Kdo udělá první živé kroky v Session A.** Workflow jsou až krok 9 (Session B). Navrhuji:
`infra/11-lake/` poprvé aplikuješ ty přes `tools/apply.py` (jako bootstrap), `load_raw.py` a první
`dbt build --target athena` spustíš ty svým admin profilem. V Session B převezme vše pipeline a
`terraform plan` z ní musí ukázat nula změn.

---

## 3. Cílový obrázek

```
Zdrojové repozitáře (připnuté commity)        Tento repozitář                         AWS eu-north-1
project43, project44 (drilly)  ─┐
project50 (evaluace)           ─┼─ collectors/*.py ─► build/raw/source=…/dt=…/batch=…/events.ndjson
project46–50 (nahrávky agenta) ─┘        │                     │
                                         │ fixtures/raw/       │ tools/load_raw.py (nikdy nepřepíše klíč)
                                         ▼                     ▼
                            dbt --target duckdb         s3://raw/incoming/  ← rl_raw.events (partition projection)
                            (ci.yml, bez AWS)                  │
                                                               ▼  dbt --target athena (workgroup rl-data-etl)
                                              rl_stg.stg_events (Iceberg, merge na event_id)
                                                               ▼
                                              rl_core: fct_*, dim_*     →    rl_mart: mart_gate_summary, mart_drill_slo
GitHub Actions: ci.yml (bez AWS, povinný check) · terraform.yml · dbt-pr.yml (rl_pr_<n>) · dbt-deploy.yml
Role /rl/data/: rl-data-ci-plan · rl-data-ci-apply · rl-data-ci-pr · rl-data-ci-dbt (vše přes OIDC)
```

---

## 4. Návrh obálky a typů událostí (podklad pro `data-interfaces-v1.md`)

Tohle je **návrh**, ne fakt ze zadání. Platí až po schválení (R2).

Obálka `envelope-v1`: `event_id`, `event_type`, `schema_version`, `source`, `occurred_at` (UTC),
`source_repo`, `source_commit`, `source_path`, `batch_id`, `synthetic`, `payload` (objekt podle typu).

- `event_id` = SHA-256 z `event_type` + `source_repo` + přirozeného klíče záznamu (například jméno
  běhu drillu, nebo `config_hash` + úloha + konfigurace + pokus). Commit v něm není, takže stejný
  záznam má stejné ID i po posunu připnutého commitu.
- Žádný čas sběru. `batch_id` je odvozené ze zdroje a commitu. Díky tomu dá druhý běh kolektoru
  bajtově stejný soubor (klíče JSON seřazené, LF, pevné pořadí řádků).
- `dt` v cestě je den z `occurred_at`.

| Typ události | Zdroj (`source=`) | Jedna událost je | Session |
|---|---|---|---|
| `drill_run` | `drills_b03`, `drills_b04` | jeden běh drillu | A |
| `eval_result` | `evals_b10` | jeden pokus: úloha × konfigurace × trial | A |
| `agent_run` | `agent_b05` … `agent_b10` | jeden běh agenta nad případem | B |
| `tool_call` | tytéž | jedno volání nástroje v běhu | B |

Otevřené body, které dořeší `data-interfaces-v1.md`: co přesně je „suite“ v `mart_gate_summary`
(navrhuji soubor výsledků Briefu 10, tedy `label` + `config_hash`, hlášený po `split`), a která
sekunda je „detection“ a „recovery“ u Briefu 4 (navrhuji `rto_seconds` jako recovery, detection
prázdné u `restore-db`).

---

## 5. Session A: walking skeleton (asi 5 hodin)

Pořadí je zvolené tak, aby fáze A2 až A5 šly udělat bez AWS a bez tvých kroků.

| Fáze | Co vznikne | Hotovo, když | Kdo |
|---|---|---|---|
| **A0** Základ | Tři dokumenty podle R2, návrh změn společných souborů v kořeni (`.gitignore`, gitleaks, subagent `public-repo-security`; `.gitattributes` s LF už v kořeni je), `requirements-*.txt` s hashi. `tools/probe_data.py`: čtecí volání a malé testy vytvoř-a-smaž (Glue databáze, Athena dotaz, Iceberg tabulka), výstup `docs/evidence/probe-<datum>.json` bez ID účtu. | Dokumenty jsi schválil. Probe proběhl bez chyby; při chybě Glue, Atheny nebo Icebergu se zastavím a nahlásím přesný text chyby. | já píšu, **ty spouštíš probe** |
| **A1** Bootstrap | `bootstrap/`: klíč stavu `project51/…` ve sdíleném bucketu, čtyři role pod `/rl/data/`. Každá trust policy: `StringEquals` na `aud` a na jeden přesný `sub` (role pro plan má dvě statementy: pull request a `main`). OIDC provider přes data source. Politiky jako šablony `*.json.tftpl`, golden soubory pro účet `111122223333`, `terraform test` s mock providerem, `tools/check_golden.py` (Access Analyzer + simulace povoleno/zakázáno). | `terraform test` zelený, golden soubory sedí, `plan` čtecím profilem ukáže jen 4 role a jejich politiky. | já píšu a plánuji, **ty aplikuješ** `tools/apply.py bootstrap` |
| **A2** Kontrakty | `contracts/envelope-v1.schema.json`, `drill_run-v1.schema.json`, `eval_result-v1.schema.json`, `contracts/CHANGELOG.md`. | Test: platná událost projde, událost s chybějícím nebo navíc polem neprojde. | já |
| **A3** Kolektory | `collectors/drills.py`, `collectors/evals.py`, `collectors/sources.yaml` (repozitář, commit, cesty, parser). Čtou soubory přes `git` z připnutého commitu, nikdy AWS. Výstup `build/raw/source=…/dt=…/batch=…/events.ndjson`. Malý výřez do `fixtures/raw/`. | Dva běhy po sobě dají shodné SHA-256 všech souborů. Všechny události projdou schématy. Stejný záznam ve dvou commitech má stejné `event_id`. | já; **ty připneš commity** v `sources.yaml` |
| **A4** dbt | `dbt/` s targety `duckdb` a `athena`. `stg_events` (incremental `merge`, `unique_key = event_id`, Iceberg na Atheně, partition po dni `occurred_at`), `stg_drill_runs`, `stg_eval_results`, core `fct_drill_runs`, `fct_eval_results`, `dim_task`, `dim_config`, marty `mart_gate_summary` a `mart_drill_slo`. Makra `dbt/macros/xdb/` pro JSON, datumovou aritmetiku, celočíselné dělení a čtení batch z cesty. dbt unit testy na martech (většina pokusů, všechny pokusy, dělení nulou u ceny). | `dbt build --target duckdb` zelený nad `fixtures/raw/`. Druhý běh nepřidá do `stg_events` žádný řádek. Test hlídá, že mimo `macros/xdb/` není SQL specifické pro engine. | já |
| **A5** Offline CI | `.github/workflows/ci.yml` bez AWS a bez secrets: testy kolektorů, validace fixtures proti schématům, `dbt build --target duckdb`, unit testy, parse každého zkompilovaného modelu v dialektu Athena přes `sqlglot`, `terraform fmt`, `validate`, `test`, golden testy, sken na ID účtu a klíče. Akce připnuté SHA commitu. | Zelený běh. Záměrně rozbitá fixture událost ho shodí (ukážu oba běhy). | já; **ty nastavíš** `ci` jako povinný check |
| **A6** Terraform `infra/11-lake/` | Buckety `raw` (verze, EventBridge notifikace), `lake`, `athena-results` (lifecycle 7 dní); SSE-S3, blok veřejného přístupu, jen TLS. Glue databáze `rl_raw`, `rl_stg`, `rl_core`, `rl_mart`, `rl_ops`. Externí tabulka `rl_raw.events` nad `incoming/` s partition projection na `source` (enum) a `dt` (date). Workgroupy `rl-data-etl` (limit 1 GB na dotaz) a `rl-data-ci` (100 MB), vynucená konfigurace, engine version 3 výslovně. Žádné Iceberg tabulky. | `fmt`, `validate`, `test` s mock providerem, `plan` čtecím profilem; shrnutí, co plán vytvoří, a odhad měsíční ceny. | já píšu a plánuji, **ty aplikuješ** (R5) |
| **A7** První živý build | `tools/load_raw.py`: nahraje `build/raw/` pod `incoming/` podmíněným zápisem (`If-None-Match: *`), existující klíč nikdy nepřepíše. `dbt build --target athena`. Výsledek jednoho dotazu na mart do `results/lake/` (bez ID účtu). | Mart na Atheně má stejné počty jako na DuckDB. Druhé nahrání a druhý build nepřidají řádky. | **ty spouštíš**, já čtu a ověřuji čtecím profilem |

Jak dostanu SQL pro Athenu bez AWS (krok 5): makra `xdb` se řídí proměnnou `xdb_engine` (výchozí
`target.type`). CI zkompiluje projekt na DuckDB s `xdb_engine: athena` do zvláštní složky a `sqlglot`
ty soubory přečte jako Athena. Dokazuje to jen syntaxi, ne chování; to dokáže až build na Atheně a
parity test.

Bod k ověření v probe: jestli Athena přečte vnořený objekt `payload` jako sloupec typu `string`
(JSON SerDe). Když ne, bude `rl_raw.events` mít jediný textový sloupec s celým řádkem a obálku
rozebere až `stg_events` přes makra `xdb`.

---

## 6. Session B: další fakta a nasazovací pipeline (asi 5 hodin)

| Fáze | Co vznikne | Hotovo, když |
|---|---|---|
| **B8** Fakta o agentovi | `collectors/agent_runs.py`, `collectors/tool_calls.py`, kontrakty `agent_run-v1`, `tool_call-v1`, core `fct_agent_runs`, `fct_tool_calls`. Sloupce podle OpenTelemetry GenAI, kde název existuje (`gen_ai_operation_name`, `gen_ai_request_model`, `gen_ai_usage_input_tokens`, …), plus `semconv_version`. Přesnou verzi konvencí a seznam názvů ověřím proti aktuální specifikaci před psaním. | Core tabulky nemají žádný sloupec s textem promptu nebo odpovědi (test). README říká, že konvence mají status „Development“. |
| **B9** Workflow | `terraform.yml` (plan na PR rolí `rl-data-ci-plan`, komentář s maskovaným plánem; apply z `main` po schválení v prostředí `data` rolí `rl-data-ci-apply`, z uloženého plánu). `dbt-pr.yml` (slim build změněných modelů a potomků do `rl_pr_<číslo>` rolí `rl-data-ci-pr`; komentář: dotazy, naskenované bajty, cena v USD; job po zavření PR smaže databázi a prefix `pr/`). `dbt-deploy.yml` (build z `main` po schválení, rolí `rl-data-ci-dbt`; nahraje manifest pro další slim build a zapíše release záznam do `rl_ops`). `tools/oidc_env.sh`, `tools/mask.py`. | PR se změnou jednoho modelu postaví jen ten model a potomky; databáze po zavření PR neexistuje. První plán z pipeline nad ručně aplikovaným stackem ukáže nula změn. |
| **B10** Parita | `tools/parity.py`: nahraje commitnuté fixtures do dočasné databáze na Atheně, postaví oba targety, stáhne řádky každé core a mart tabulky, převede je na kanonický text (pevný formát čísel a časů), seřadí a spočítá SHA-256. Poběží jako job v `dbt-pr.yml`. | Tabulka v README: stejné počty a stejné hashe pro každou core a mart tabulku. |
| **B11** Syntetický objem | `tools/make_volume.py`: generátor se seedem, skutečné běhy jako šablony, nejméně 1 000 000 událostí `tool_call`, všechny `synthetic = true` a ve vlastním `source`. Commituje se seed a kontrolní součet výstupu. Měření: naskenované bajty a doba buildu martů při 1× a 100× objemu. | Dotaz bez filtru na partition je zrušen limitem workgroupy; ID zrušeného dotazu je uložené v `results/lake/`. Marty drží skutečné a syntetické řádky odděleně (test). |
| **B12** Údržba tabulek | Jeden state machine (Step Functions), který týdně pustí `OPTIMIZE` a `VACUUM` na core tabulky; plán (EventBridge Scheduler) je výchozí vypnutý, zapíná se proměnnou na jednu session. | Jedno ruční spuštění proběhne; plán je po session zase vypnutý. |
| **B13** Dokumenty | `docs/adr/0001-table-format-and-engine.md`, `docs/what-changes-at-100x.md`. | Každé tvrzení má zdroj: měření z B11 nebo odkaz na dokumentaci. |
| **B14** README | Výsledky napřed: oba marty jako tabulky s počty, tabulka parity, cena posledního buildu, co je syntetické, co pokryté není. Postup úklidu: `DROP TABLE`, pak `terraform destroy`. | `terraform destroy` po kroku `DROP TABLE` nenechá nic (ověřím čtecím profilem). |

Poznámka k B11: milion řádků v Parquetu může mít pod 100 MB, a pak by limit nezabral. Velikost sady
proto nastavím podle změřené velikosti tabulky, na kterou test míří, ne podle počtu řádků.

SHOULD a OPTIONAL dělám až po B14 a jen po dohodě, v tomto pořadí: dbt model contracts → dbt docs
jako artefakt a `docs/lineage.md` → další zdroje (rozhodnutí politik, schválení, běhy GitHub Actions,
denní cena jedním voláním Cost Explorer) → CloudTrail. OPTIONAL (S3 Tables, Glue PySpark, export
spanů) jen pokud zbyde čas.

---

## 7. Tvoje kroky (jen ty, já je nedělám)

1. Říct, kdy začít (plán je schválený), a dodat nebo nechat navrhnout dokumenty z R2.
2. Na GitHubu u repozitáře `project51`: remote, ruleset na `main` a prostředí `data` (ty jako povinný
   reviewer, jediná větev `main`). Odsouhlasit změny společných souborů v kořeni.
3. Spustit `tools/probe_data.py`.
4. `tools/apply.py bootstrap`; v Session A také `infra/11-lake`, `load_raw.py` a první `dbt build`.
5. Připnout commity v `collectors/sources.yaml`.
6. Schválit první Terraform apply a první dbt deployment z pipeline (Session B).
7. V Briefu 10 udělat živý běh a commitnout výsledky, aby šel splnit bod se scoreboardem.

Já pracuji čtecím profilem `claude-ro`: `plan -lock=false`, čtení Glue, Atheny a S3 pro ověření.

---

## 8. Akceptační body → kde se splní

| Bod ze zadání | Fáze | Důkaz |
|---|---|---|
| CI zelené bez AWS; spadne na rozbité fixture | A5 | odkazy na dva běhy |
| Kolektory dvakrát → stejné soubory; stejná data dvakrát → žádné nové řádky ve `stg_events` | A3, A4, A7 | test + počty před a po |
| Parita: stejné počty a hashe | B10 | tabulka v README |
| `mart_gate_summary` = scoreboard Briefu 10 | po kroku 7 z oddílu 7 | **čeká na Brief 10** |
| PR postaví jen změněný model a potomky v `rl_pr_<n>`, okomentuje bajty, databáze zmizí | B9 | odkaz na PR |
| Dotaz bez filtru na 100× objemu zrušen limitem | B11 | uložené ID dotazu |
| `terraform destroy` nenechá nic | B14 | výpis po úklidu |

---

## 9. Cena a rizika

Odhad: pod 1 USD měsíčně. S3 jsou jednotky až stovky MB, Glue katalog je v tomto rozsahu zdarma,
Athena účtuje podle naskenovaných dat s minimem 10 MB na dotaz (jeden build jsou desítky až stovky
dotazů, tedy zlomky centu), zrušený dotaz se účtuje taky. Přesnou cenu Atheny pro `eu-north-1` přečtu
z Price List API a zapíšu s datem.

| Riziko | Co s ním |
|---|---|
| Účet (Free plan, SCP) nepovolí Glue, Athenu nebo Iceberg | Probe je první krok; při chybě stop a přesná chyba. |
| `dbt-athena` 1.11 pod `dbt-core` 1.12 | R4: ověření hned v A4, záložní verze. |
| DuckDB se chová jinak než Athena | Rozdíly jen v `macros/xdb/`, unit testy na DuckDB, parita na Atheně. |
| Workflow z pull requestu může měnit kód, který běží s rolí `rl-data-ci-pr` | Hranicí je politika role: jen `rl_pr_*`, prefix `pr/`, workgroup se 100 MB limitem. Golden test a simulace to hlídají. |
| ID účtu v plánu nebo v chybě Atheny | `tools/mask.py` před každým komentářem a logem, sken v `ci.yml`. |
| Pět sessions v jednom checkoutu si přepíše práci nebo commitne cizí soubory | Stageuji jen cesty pod `brief-11/`; společné soubory v kořeni jen po tvém souhlasu; žádné přepínání větví. |
| Session A se nevejde do 5 hodin | A0 až A5 jdou bez AWS; A6 a A7 se dají oddělit do krátké navazující session. |

Otázky z „Understanding check“ nechávám tobě; po dokončení je můžeme projít nad hotovým kódem.
