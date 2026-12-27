# Plán: Brief 11 — Agent telemetry lakehouse

Stav: **schváleno vlastníkem 2026-12-23, probe 2026-12-24 prošel celý; offline části A1 až A6 a B8 až B13 se připravují souběžně (pokyn 2026-12-23), živé kroky čekají na vlastníka.** Oddíl 10 obsahuje
změny navržené po nezávislé kontrole plánů: 10.3 vlastník schválil (Brief 11 vlastní společné
věci), 10.2 a 10.4 jsou můj návrh. Body N1 až N8 a oddíl 12.2 vlastník schválil 2026-12-23. Oddíl 11 srovnává plán s `docs/lab-settings.md` (nastavení
Briefu 10 pro všech pět briefů); kde se liší, platí ten soubor. Nic z toho ještě není postavené. Zadání je beze změny v [BRIEF.md](BRIEF.md). Názvy souborů, rolí a tabulek jsou přesně
podle zadání. Cesty v tomto plánu jsou relativní ke složce `brief-11/` sdíleného repozitáře
`project51` (rozhodnutí R1); výjimkou jsou workflow, které GitHub čte jen z kořene.

Plán je česky, protože ho schvaluješ ty. Soubory repozitáře budou anglicky jako v celé sérii.

---

## 1. Co jsem ověřil (2026-12-23)

| Zjištění | Důsledek |
|---|---|
| `CLAUDE.md`, `data-interfaces-v1.md` a `reference-data-stack.md` nejsou nikde pod `C:\pokusy`. Zadání říká přečíst je před psaním kódu a že seznam polí je „fixed in `data-interfaces-v1.md`“. | **Blokuje kontrakty (krok 2) a probe (krok 0).** Viz R2. |
| `project51` je git repozitář sdílený pěti sessions, na GitHubu `pdobesh/project51`, **veřejný**; remote `origin` je nastavený a nikdo zatím nepushoval. Zadání mluví o „this repository“, `.github/workflows/`, prostředí `data` a OIDC rolích vázaných na jeden repozitář. | Rozhodnuto, viz R1. Ruleset a prostředí se schvalováním jdou nastavit. První push až na tvůj pokyn po kontrole maskování. |
| Brief 10 (`project50`) nemá žádný výsledek živé evaluace: `evals/results/` neexistuje na žádné větvi, scoreboard v README říká „No live evaluation of the current configuration yet“. Formát ale je pevný: `evals/result.schema.json`, `schema_version` 1. | Kolektor evaluací jde napsat hned, ale **akceptační bod „mart reprodukuje scoreboard Briefu 10“ nejde splnit, dokud v Briefu 10 neproběhne živý běh.** Viz R3. |
| Drilly: `project43/results/` má 12 commitnutých výsledků (formát `schema: 1`, časy alertů, `within_max`) a 1 necommitnutý; `project44/results/` má 7 (jiný tvar: `rpo_seconds`, `rto_seconds`, `verdict`). | Dva parsery v jednom kolektoru. Čte se jen to, co je v připnutém commitu. Složky `results/evidence/` se nečtou. |
| Nahrávky agenta: `recordings/v1/<datum>/<case>/<mode>/runN/stepN.json` (odpověď Converse s `usage`, `latencyMs`, `toolUse`) a `results/gateway/agent-*.json` v projektech 46 až 50; kanárky v `project49/results/canary/`. | Zdroj pro Session B (`fct_agent_runs`, `fct_tool_calls`). Text promptů a odpovědí se do core tabulek nebere, jen počty, názvy nástrojů a hashe. |
| AWS (čtecí profil `claude-ro`): OIDC provider `token.actions.githubusercontent.com` existuje; Athena má jen workgroup `primary`, engine version 3 je dostupná; žádná Glue databáze; žádná role `rl-data-*`; sdílený state bucket `tfstate-<účet>-eu-north-1` existuje. | Bootstrap čte provider přes data source, jak chce zadání. Nic z Briefu 11 v účtu zatím není. |
| PyPI: `dbt-core` 1.12.8, `dbt-duckdb` 1.12.0, `dbt-athena` nejvýš **1.11.3** (verze 1.12 neexistuje), `duckdb` 2.0.1. `dbt-athena` 1.11.3 deklaruje `dbt-core<2.0,>=1.8.0rc1`, `dbt-duckdb` 1.12.0 `dbt-core>=1.8.0` a `duckdb>=1.1.0`. | Viz R4; kombinace je podle metadat přípustná. |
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

Požadavek session Briefu 12 (2026-12-23; v `brief-12/PLAN.md` jsou to rozhodnutí D3 a D4 a plán je
tam označený jako schválený vlastníkem). Zařazuji ho do návrhu; závazný bude až s tvým schválením
`data-interfaces-v1.md`:

- `stg_events` má na obou targetech sloupce `batch_id` (z cesty objektu, část `batch=<id>`) a
  `content_sha256` (SHA-256 kanonického JSON události). Hash spočítá kolektor do obálky, protože
  kanonický JSON nejde spolehlivě složit stejně v DuckDB i v Atheně. Přesnou definici (která pole
  se do hashe nepočítají) je potřeba sjednotit: zpráva Briefu 12 říká „celý řádek“, jeho plán
  „bez transportních polí obálky“. Sjednoceno se session Briefu 12 (2026-12-23): do hashe se
  nepočítají `content_sha256`, `batch_id`, `source_commit` a `source_path`, aby stejný záznam v nové
  dávce nebo po posunu commitu měl stejný hash. Výpočet: `json.dumps(…, sort_keys=True,
  separators=(",", ":"), ensure_ascii=True)`, UTF-8, SHA-256, malá hexa. Brief 12 to tak už počítá
  v `brief-12/ops/events.py`; změnu sady polí mu musím ohlásit.
- Makro `dbt/macros/stg_events.sql`: modely pod `stg_events` ho volají místo `ref('stg_events')`.
  V Briefu 11 vrací `ref` na obou targetech (zadání chce, aby `stg_events` na Atheně stavělo dbt
  přes `merge`); přepnutí na `source('rl_stg', 'stg_events')` pro Athenu udělá Brief 12 jednou
  proměnnou, až bude jediným zapisovatelem jeho pipeline.

**R2. Tři chybějící dokumenty.** Buď mi je pošli (pokud existují), nebo je ve fázi A0 navrhnu já:
`data-interfaces-v1.md` (obálka a pole čtyř typů událostí, návrh v oddílu 4), `reference-data-stack.md`
(ověřené verze, limity a seznam probe volání) a `CLAUDE.md` (pravidla série: kdo smí co v AWS, co se
nikdy necommituje, bezpečnostní brána). Kód kontraktů začnu psát až po tvém schválení
`data-interfaces-v1.md`. Tyto dokumenty jsou společné pro všech pět briefů (chybí i sessions Briefů 12
a 14) a patří do kořene repozitáře, takže je tam uložím až s tvým souhlasem; návrhy připravím v
`brief-11/docs/drafts/` (přesunuto do kořene 2026-12-23).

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

Schváleno 2026-12-23. Závazný je `data-interfaces-v1.md` v kořeni se všemi poli a rozhodnutími I1 až
I21; tento oddíl je jen přehled.

Obálka `envelope-v1`: `event_id`, `event_type`, `schema_version`, `source`, `occurred_at` (UTC),
`source_repo`, `source_commit`, `source_path`, `batch_id`, `content_sha256`, `synthetic`, `payload`
(objekt podle typu).

- `event_id` = SHA-256 z `event_type` + `source_repo` + přirozeného klíče záznamu (například jméno
  běhu drillu, nebo `config_hash` + `run_label` + `aa_rerun` + konfigurace + úloha + pokus). Commit v něm není, takže stejný
  záznam má stejné ID i po posunu připnutého commitu.
- Žádný čas sběru. `batch_id` je 16 malých hexa znaků: prvních 16 znaků SHA-256 ze `source`, `dt`,
  `source_commit` a čísla `revision` zdroje ze `sources.yaml` (od 1; zvýší se při opravě kolektoru). Jedna dávka je jeden objekt. Díky tomu dá druhý běh kolektoru
  bajtově stejný soubor (klíče JSON seřazené, LF, pevné pořadí řádků).
- `dt` v cestě je den z `occurred_at`.

| Typ události | Zdroj (`source=`) | Jedna událost je | Session |
|---|---|---|---|
| `drill_run` | `drills_b03`, `drills_b04` | jeden běh drillu | A |
| `eval_result` | `evals_b10` | jeden pokus: úloha × konfigurace × trial | A |
| `agent_run` | `agent_b05`, `agent_b06`, později `agent_b10` | jeden běh agenta nad případem | B |
| `tool_call` | tytéž | jedno volání nástroje v běhu | B |

Pro fázi A4 zbývá navrhnout: jak se při přestavbě tabulky vynechají dávky nahrazené opravou. Starý
objekt zůstává pod `incoming/`, takže samotné číslo revize to neřeší (`data-interfaces-v1.md`, 3.2).
Návrh (čeká na vlastníka): seznam `replaced_batches` v `dbt/dbt_project.yml` a přestavba `stg_events`. Po přepnutí na
pipeline Briefu 12 se stará dávka musí nejdřív odebrat přes `rl-data-unpublish`, a to jde jen u dávek, které publikovala
ta pipeline. Opravy dávek nahraných přes dbt je proto potřeba dokončit před přepnutím (`dbt/README.md`).

---

## 5. Session A: walking skeleton (asi 5 hodin)

Pořadí je zvolené tak, aby fáze A2 až A5 šly udělat bez AWS a bez tvých kroků.

| Fáze | Co vznikne | Hotovo, když | Kdo |
|---|---|---|---|
| **A0** Základ | Tři dokumenty podle R2, návrh změn společných souborů v kořeni (`.gitignore`, gitleaks, subagent `public-repo-security`; `.gitattributes` s LF už v kořeni je), `requirements-*.txt` s hashi. `tools/probe_data.py`: čtecí volání a malé testy vytvoř-a-smaž (Glue databáze, Athena dotaz, Iceberg tabulka), výstup `docs/evidence/probe-<datum>.json` bez ID účtu. | Dokumenty jsi schválil. Probe proběhl bez chyby; při chybě Glue, Atheny nebo Icebergu se zastavím a nahlásím přesný text chyby. | já píšu, **ty spouštíš probe** |
| **A1** Bootstrap | `bootstrap/`: klíč stavu `project51/…` ve sdíleném bucketu, čtyři role pod `/rl/data/`. Každá trust policy: `StringEquals` na `aud` a na jeden přesný `sub` (role pro plan má dvě statementy: pull request a `main`); další podmínky podle oddílu 10.2, bod 3. OIDC provider přes data source. Politiky jako šablony `*.json.tftpl`, golden soubory pro účet `111122223333`, `terraform test` s mock providerem (běží i v `ci.yml`). `tools/check_golden.py` (Access Analyzer + simulace povoleno/zakázáno) volá AWS, proto ho pouštím jen lokálně čtecím profilem, ne v `ci.yml`. | `terraform test` zelený, golden soubory sedí, `plan` čtecím profilem ukáže jen 4 role a jejich politiky. | já píšu a plánuji, **ty aplikuješ** `tools/apply.py bootstrap` |
| **A2** Kontrakty | `contracts/envelope-v1.schema.json`, `drill_run-v1.schema.json`, `eval_result-v1.schema.json`, `contracts/CHANGELOG.md`. | Test: platná událost projde, událost s chybějícím nebo navíc polem neprojde. | já |
| **A3** Kolektory | `collectors/drills.py`, `collectors/evals.py`, `collectors/sources.yaml` (repozitář, commit, cesty, parser). Čtou soubory přes `git` z připnutého commitu, nikdy AWS. Výstup `build/raw/source=…/dt=…/batch=…/events.ndjson`. Malý výřez do `fixtures/raw/`. | Dva běhy po sobě dají shodné SHA-256 všech souborů. Všechny události projdou schématy. Stejný záznam ve dvou commitech má stejné `event_id`. | já; **ty připneš commity** v `sources.yaml` |
| **A4** dbt | `dbt/` s targety `duckdb` a `athena`. `stg_events` (incremental `merge`, `unique_key = event_id`, Iceberg na Atheně, partition po dni `occurred_at`), `stg_drill_runs`, `stg_eval_results`, core `fct_drill_runs`, `fct_eval_results`, `dim_task`, `dim_config`, marty `mart_gate_summary` a `mart_drill_slo`. Makra `dbt/macros/xdb/` pro JSON, datumovou aritmetiku, celočíselné dělení a čtení batch z cesty. Makro `stg_events()` (požadavek Briefu 12, viz R1), přes které jdou všechny modely pod `stg_events`. dbt unit testy na martech (většina pokusů, všechny pokusy, dělení nulou u ceny). | `dbt build --target duckdb` zelený nad `fixtures/raw/`. Druhý běh nepřidá do `stg_events` žádný řádek. Test hlídá, že mimo `macros/xdb/` není SQL specifické pro engine. | já |
| **A5** Offline CI | `.github/workflows/ci.yml` bez AWS a bez secrets: testy kolektorů, validace fixtures proti schématům, `dbt build --target duckdb`, unit testy, parse každého zkompilovaného modelu v dialektu Athena přes `sqlglot`, `terraform fmt`, `validate`, `test`, golden testy, sken na ID účtu a klíče. Akce připnuté SHA commitu. | Zelený běh. Záměrně rozbitá fixture událost ho shodí (ukážu oba běhy). | já; **ty nastavíš** `ci` jako povinný check |
| **A6** Terraform `infra/11-lake/` | Buckety `raw` (verze, EventBridge notifikace), `lake`, `athena-results` (lifecycle 7 dní); SSE-S3, blok veřejného přístupu, jen TLS. Glue databáze `rl_raw`, `rl_stg`, `rl_core`, `rl_mart`, `rl_ops`. Externí tabulka `rl_raw.events` nad `incoming/` s partition projection na `source` (enum) a `dt` (date). Workgroupy `rl-data-etl` (limit 1 GB na dotaz) a `rl-data-ci` (100 MB), vynucená konfigurace, engine version 3 výslovně. Žádné Iceberg tabulky. | `fmt`, `validate`, `test` s mock providerem, `plan` čtecím profilem; shrnutí, co plán vytvoří, a odhad měsíční ceny. | já píšu a plánuji, **ty aplikuješ** (R5) |
| **A7** První živý build | `tools/load_raw.py`: nahraje `build/raw/` pod `incoming/` podmíněným zápisem (`If-None-Match: *`), existující klíč nikdy nepřepíše. `dbt build --target athena`. Výsledek jednoho dotazu na mart do `results/lake/` (bez ID účtu). | Mart na Atheně má stejné počty jako na DuckDB. Druhé nahrání a druhý build nepřidají řádky. | **ty spouštíš**, já čtu a ověřuji čtecím profilem |

Jak dostanu SQL pro Athenu bez AWS (krok 5): makra `xdb` se řídí proměnnou `xdb_engine` (výchozí
`target.type`). CI zkompiluje projekt na DuckDB s `xdb_engine: athena` do zvláštní složky a `sqlglot`
ty soubory přečte jako Athena. Dokazuje to jen syntaxi, ne chování; to dokáže až build na Atheně a
parity test.

Bod k ověření v probe: jestli Athena přečte vnořený objekt `payload` jako sloupec typu `string`
(JSON SerDe). Když ne, bude `rl_raw.events` mít jediný textový sloupec s celým řádkem a obálku
rozebere až `stg_events` přes makra `xdb`. Výsledek ohlásím session Briefu 12: její checky čtou
`json_extract(payload, '$.field')` z `rl_raw.events` a počítají se sloupci `event_id`, `event_type`,
`occurred_at` (text ISO 8601), `payload` (text JSON), `content_sha256` a partitions `source`, `dt`.

---

## 6. Session B: další fakta a nasazovací pipeline (asi 5 hodin)

| Fáze | Co vznikne | Hotovo, když |
|---|---|---|
| **B8** Fakta o agentovi | `collectors/agent_runs.py`, `collectors/tool_calls.py`, kontrakty `agent_run-v1`, `tool_call-v1`, core `fct_agent_runs`, `fct_tool_calls`. Sloupce podle OpenTelemetry GenAI, kde název existuje (`gen_ai_operation_name`, `gen_ai_request_model`, `gen_ai_usage_input_tokens`, …), plus `semconv_version`. Přesnou verzi konvencí a seznam názvů ověřím proti aktuální specifikaci před psaním. | Core tabulky nemají žádný sloupec s textem promptu nebo odpovědi (test). README říká, že konvence mají status „Development“. |
| **B9** Workflow | `terraform.yml` (plan na PR rolí `rl-data-ci-plan`, komentář s maskovaným plánem; apply z `main` po schválení v prostředí `data` rolí `rl-data-ci-apply`, z uloženého plánu). `dbt-pr.yml` (slim build změněných modelů a potomků do `rl_pr_<číslo>` rolí `rl-data-ci-pr`; komentář: dotazy, naskenované bajty, cena v USD; job po zavření PR smaže databázi a prefix `pr/`). `dbt-deploy.yml` (build z `main` po schválení, rolí `rl-data-ci-dbt`; nahraje manifest pro další slim build a samostatným krokem po úspěšném buildu zapíše release záznam do `rl_ops`, tvar v oddílu 10.5). `tools/oidc_env.sh`, `tools/mask.py`. | PR se změnou jednoho modelu postaví jen ten model a potomky; databáze po zavření PR neexistuje. První plán z pipeline nad ručně aplikovaným stackem ukáže nula změn. |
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
2. Na GitHubu u repozitáře `pdobesh/project51` (veřejný, remote je nastavený): říct, kdy smí proběhnout
   první push (až po kontrole maskování: ID účtu, ARN, e-maily), pak ruleset na `main` s povinným
   checkem `ci` a prostředí `data` (ty jako povinný reviewer, jediná větev `main`). Odsouhlasit změny
   společných souborů v kořeni a body S1 až S5 z oddílu 10.3.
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
| `terraform destroy` nenechá nic | B14 | výpis po úklidu podle pořadí z oddílu 10.2, bod 2 |

---

## 9. Cena a rizika

Odhad: pod 1 USD měsíčně. S3 jsou jednotky až stovky MB, Glue katalog je v tomto rozsahu zdarma,
Athena účtuje podle naskenovaných dat s minimem 10 MB na dotaz (jeden build jsou desítky až stovky
dotazů, tedy zlomky centu), zrušený dotaz se účtuje taky. Přesnou cenu Atheny pro `eu-north-1` přečtu
z Price List API a zapíšu s datem.

| Riziko | Co s ním |
|---|---|
| Účet (Free plan, SCP) nepovolí Glue, Athenu nebo Iceberg | Probe je první krok; při chybě stop a přesná chyba. |
| `dbt-athena` 1.11 pod `dbt-core` 1.12 | Podle metadat balíčků přípustné; běžné ověření v A4, záložní verze 1.11.x. |
| DuckDB se chová jinak než Athena | Rozdíly jen v `macros/xdb/`, unit testy na DuckDB, parita na Atheně. |
| Workflow z pull requestu může měnit kód, který běží s rolí `rl-data-ci-pr` | Hranicí je politika role: jen `rl_pr_*`, prefix `pr/`, workgroup se 100 MB limitem. Golden test a simulace to hlídají. |
| ID účtu v plánu nebo v chybě Atheny | `tools/mask.py` před každým komentářem a logem, sken v `ci.yml`. |
| Pět sessions v jednom checkoutu si přepíše práci nebo commitne cizí soubory | Stageuji jen cesty pod `brief-11/`; společné soubory v kořeni jen po tvém souhlasu; žádné přepínání větví. |
| Session A se nevejde do 5 hodin | A0 až A5 jdou bez AWS; A6 a A7 se dají oddělit do krátké navazující session. |

Otázky z „Understanding check“ nechávám tobě; po dokončení je můžeme projít nad hotovým kódem.

---

## 10. Změny navržené po kontrole plánů (2026-12-23)

Podklad: `review/kontrola-planu-2026-12-23.md` (šest subagentů hlavní session). Nálezy jsou podněty,
ne tvoje rozhodnutí. Co jsem si ověřil sám, je v 10.1. Body v 10.2 se týkají jen Briefu 11 a
navrhuji je přijmout. Body v 10.3 dělají z Briefu 11 vlastníka společných věcí; ty jsi schválil
2026-12-23. Oddíl 10.4 popisuje, jak mi ostatní briefy dodávají podklady.

### 10.1 Ověřeno 2026-12-23

| Zjištění | Zdroj |
|---|---|
| Repozitář `pdobesh/project51` je veřejný. `sub` má neměnný tvar s číselnými ID (`repo:<owner>@<id>/project51@<id>:…`), stejně jako v Briefu 5b. | GitHub API, čtení |
| Účet je na Free plan, stav ACTIVE, **plán končí 2027-05-09**. Zůstatek kreditů do veřejného repozitáře nepíšu. | `freetier get-account-plan-state` čtecím profilem |
| EventBridge Scheduler a Step Functions na čtecí volání odpovídají. Jestli jde na Free plan vytvořit plán (schedule), ověřené není. | čtecí volání |
| `dbt-athena` 1.11.3 připouští `dbt-core` 1.12 (viz oddíl 1). Nález kontroly, že R4 je méně rizikové, platí. | metadata PyPI |
| Tokeny běžných workflow nesou `job_workflow_ref`; u pull requestu má tvar `…/<soubor>.yml@refs/pull/<n>/merge`. | `project45b`, první běh plánu |

### 10.2 Změny jen v Briefu 11 (navrhuji přijmout)

| # | Nález | Navržená změna | Fáze |
|---|---|---|---|
| 1 | X3: `batch_id` nemá pevný tvar; Brief 12 čeká hexa. | 16 malých hexa znaků, jeden objekt = jedna dávka (už opraveno v oddílu 4). Zapíše se do `data-interfaces-v1.md`. | A2, A3 |
| 2 | Destroy „nenechá nic“ neprojde: verzované buckety, workgroupy s historií, databáze `rl_pr_<n>`, tabulky `rl_ops`, stacky Briefů 12 až 15 nad `11-lake`. | Popsané pořadí úklidu: zavřít pull requesty (smaže `rl_pr_*`) → stack 15 → `DROP TABLE` tabulek v `rl_serve` a vyprázdnění prefixu `serve/` (databázi zakládá `14-serve`, upozornil Brief 14) → stacky 14, 13, 12 → `DROP TABLE` všech tabulek dbt (příkazy v `docs/runbook-owner.md`) → vyprázdnění bucketů včetně verzí nástrojem `tools/empty_buckets.py`, který spouštíš jen ty (buckety mají podle nastavení labu vždy `force_destroy = false`) → `destroy` `11-lake` → bootstrap. Workgroupy mají `force_destroy = true`, jinak je s historií dotazů smazat nejde. `tools/teardown.py --check` čtecím profilem vypíše, co zbylo. | B14 |
| 3 | Vazba role pro pull request na claim `workflow` je slabá (stejný název může mít jiný soubor). | Statementy pro `main` a prostředí `data`: přesný `sub` + `job_workflow_ref` + `ref`. Statementy pro pull request: přesný `sub` + `workflow` se jménem s prefixem (`brief-11-dbt-pr`, `brief-11-terraform`) a test `tools/check_workflows.py` v `ci.yml`, že každé `name:` patří právě jednomu souboru. `job_workflow_ref` u pull requestu nepoužiji: má v sobě číslo PR, takže by potřeboval `StringLike`, a soubor workflow tam stejně ovládá autor PR. Skutečnou hranicí role pro PR zůstává její politika. Claimy přečtu z prvního tokenu. | A1, B9 |
| 4 | B11 proti limitům: načtení syntetické sady do `stg_events` může ve workgroup `rl-data-etl` (1 GB na dotaz) spadnout; zápis má limit 100 partition. | Syntetická sada rozdělená do dávek po dnech, nejvýš 60 dní. `stg_events` se pro ni staví po oknech `dt` (proměnná dbt), aby každý dotaz zůstal pod 1 GB a pod 100 partition. Test zrušení dotazu míří na `rl_raw.events` bez filtru ve workgroup `rl-data-ci` (100 MB): nekomprimovaný NDJSON milionu událostí je spolehlivě větší. Vše změřím, než to zapíšu jako fakt. | B11 |
| 5 | `tools/check_golden.py` potřebuje AWS, ale byl mezi offline testy. | Opraveno v A1: jen lokálně čtecím profilem. V `ci.yml` běží jen `terraform test`. | A1, A5 |
| 6 | Parita a slim build nemají popsané předpoklady. | (a) Zdroj raw přepínatelný proměnnými dbt, takže build pro PR čte externí tabulku nad `pr/<n>/raw/` v databázi `rl_pr_<n>`. (b) Manifest z `dbt-deploy.yml` v `s3://<lake>/ops/manifests/main/manifest.json`. (c) Role pro PR má čtení Glue pro `rl_raw`, `rl_stg`, `rl_core`, `rl_mart` a čtení S3 pro `incoming/`, `tables/` a manifest, kvůli `--defer`. (d) První PR bez manifestu: plný build fixtures do `rl_pr_<n>` bez `--defer`. | B9, B10 |
| 7 | Enum `source` v partition projection: nový zdroj Athena neuvidí, dokud neproběhne apply. | Terraform čte seznam zdrojů z `collectors/sources.yaml` (jediný seznam). Nový zdroj = pull request + apply před prvním nahráním. Zdroje dávek Briefu 12 se zaregistrují stejně. | A6 |
| 8 | X10: chybí `concurrency` u zapisujících workflow. | Skupiny `tf-<stack>`, `dbt-athena`, `dbt-pr-<číslo>`; běžící nasazení se neruší. | B9 |
| 9 | X6: po zapnutí pravidla EventBridge Briefu 12 pipeline zpracuje vše pod `incoming/`. | Session B Briefu 11 (B9 až B11) doběhne dřív, než Brief 12 pravidlo zapne. Fixtures pro paritu jdou pod `pr/` v bucketu `lake`, nikdy pod `incoming/`. | pořadí |
| 10 | X15: údržba tabulek potřebuje exekuční roli a práva `states` a `scheduler`. | Do bootstrapu Briefu 11 přidám roli `rl-data-table-care` (Step Functions), roli `rl-data-events-care` pro plánovač a roli `rl-data-ci-apply` práva jen na vlastní state machine a plány podle přesných jmen (oddíl 10.6). Když Free plan nepovolí Scheduler, použiji plánované pravidlo EventBridge. | A1, B12 |
| 11 | X14: tabulky v `rl_ops` nemají vlastníka. | Release záznam bude model dbt `rl_ops.ops_releases` (append), který staví `dbt-deploy.yml`; odpovídá to pravidlu zadání, že Iceberg tabulky zakládá dbt. Všechny ostatní tabulky v `rl_ops` zakládají migrace Briefu 12. Dohodnu se session Briefu 12. | B9 |
| 12 | R-D: žádný plán neuvádí konec Free plan. | Datum konce (2027-05-09) zapíšu do `reference-data-stack.md`; probe ho při každém běhu přečte znovu. | A0 |

Návrh jmen pro X7 a X9 (dnes je briefy 12 a 14 hádají). Platit bude, až ho schválíš v
`reference-data-stack.md`:

| Co | Návrh |
|---|---|
| Buckety | `rl-data-raw-<účet>-eu-north-1`, `rl-data-lake-<účet>-eu-north-1`, `rl-data-athena-results-<účet>-eu-north-1` (ID účtu jen z proměnné, nikdy v gitu) |
| Bucket `raw` | `incoming/source=…/dt=…/batch=…/events.ndjson` (Brief 11, 12); `quarantine/` (Brief 12) |
| Bucket `lake` | `tables/<databáze>/<tabulka>/` (dbt, produkce); `pr/<číslo>/` (role pro PR); `ops/manifests/` (manifesty dbt); `ops/proposals/brief-15/` (návrhy k akci Briefu 15); `serve/` vyhrazeno Briefu 14 |
| Bucket výsledků | `etl/`, `ci/` podle workgroup |
| Klíče stavu | `project51/brief-NN/<stack>/terraform.tfstate`, `use_lockfile = true` |
| Čtení cizího stacku | data sources podle jmen, žádný `terraform_remote_state` |
| Piny | jedna verze Terraformu (`.terraform-version`) a jedna verze AWS provideru pro všechny stacky |
| Tagy | `Project = aws-reliability-lab`, `Repo = project51`, `ManagedBy = <root modul>` |

### 10.3 Brief 11 jako vlastník společných věcí — schváleno 2026-12-23

Návrh křížové kontroly (R-C, X1, X8, X10). Na otázku „Má Brief 11 vlastnit společné workflow,
bootstrap, probe a tabulku jmen (body S1 až S5)?“ jsi odpověděl: „Ano, vlastní Brief 11“.
Vlastnictví znamená, že tyto soubory píšu jen já. Neznamená pokyn začít je stavět, ani souhlas
s prvním pushem. S5 ještě potřebuje souhlas session Briefu 12.

| # | Otázka | Co by to znamenalo |
|---|---|---|
| S1 | Má Brief 11 vlastnit kořenové `ci.yml`, `terraform.yml` a `dbt-deploy.yml`? | `ci.yml`: jeden job na brief, bez filtru na cesty. `terraform.yml`: matice stacků (`11-lake`, později `12-ingest`, `13-kb`, `14-serve`, `15-triage`). Ostatní sessions mi pošlou svůj job nebo řádek matice; do souborů píšu jen já. |
| S2 | Má být jediný bootstrap v `brief-11/bootstrap/` pro všechny role pod `/rl/data/`? | Ostatní briefy dodají šablonu politiky a golden soubor v jednom formátu do `brief-NN/bootstrap/`. Podle nastavení labu má každá role jednu šablonu, jeden golden soubor a výlučnou inline politiku: příspěvky ostatních briefů proto bootstrap složí do jedné inline politiky role (oddíl 11, bod 1). Zákazy (Deny guardrails) jen v základní části Briefu 11; příspěvky ostatních jsou jen Allow. `iam:PassRole` jen v základní části, pro přesné role podle služeb (oddíl 10.6). Bootstrap aplikuješ ty, po každém rozšíření znovu. |
| S3 | Má být `tools/probe_data.py` Briefu 11 společným probem služeb všech pěti briefů? | Ostatní sessions mi pošlou seznam čtecích volání (AgentCore, S3 Vectors, Bedrock, Scheduler…). Spouštíš ho jednou na začátku ty. |
| S4 | Má Brief 11 vlastnit tabulku jmen (buckety, prefixy, databáze, klíče stavu, tagy, piny) v `reference-data-stack.md`? | Ostatní briefy z ní čtou a změny navrhují mně. |
| S5 | X1: `unpublish` Briefu 12 potřebuje roli `rl-data-ci-dbt`, kterou smí převzít jen `dbt-deploy.yml`. Job v `dbt-deploy.yml`, nebo druhý soubor v trust policy? | Doporučuji job v `dbt-deploy.yml`: role zůstane vázaná na jeden soubor. Závisí na S1 a na souhlasu session Briefu 12. |

### 10.4 Jak ostatní briefy dodávají podklady (můj návrh jako vlastníka)

Cíl: jeden tvar místo čtyř (nález X8) a žádné kopírování souborů mezi složkami. Každý brief má
zdroj u sebe, společné soubory si ho načtou.

| Co | Kde to brief dodá | Co s tím udělám |
|---|---|---|
| Offline testy | `brief-NN/ci/offline.sh`, spustitelné z `brief-NN/` na `ubuntu-24.04` s Pythonem 3.12, bez AWS a bez secrets | `ci.yml` má pro každý brief job `brief-NN`, který skript zavolá, a souhrnný job `ci`, který je povinným checkem. Žádný filtr na cesty. |
| Nová role briefu | `brief-NN/bootstrap/policies/<role>.json.tftpl` a řádek v `brief-NN/bootstrap/roles.yaml` (jméno, popis, kdo ji smí převzít) | Bootstrap Briefu 11 ji najde, vytvoří pod `/rl/data/` a vyrobí golden soubor. |
| Rozšíření role Briefu 11 | `brief-NN/bootstrap/policies/<role>.brief-NN.json.tftpl`, jen statementy Allow, s přesnými jmény funkcí, state machines, pravidel a plánů briefu, nikdy `rl-data-*` (oddíl 10.6) | U `rl-data-ci-apply` a `rl-data-ci-plan` z něj bootstrap udělá vlastní spravovanou politiku (N1), u ostatních rolí statementy přidá do jejich inline politiky; golden soubor role ukáže výsledek celý. Zákazy zůstávají v základní části Briefu 11 a mají přednost. |
| Proměnné šablon | jen `partition`, `region`, `account_id`, `raw_bucket`, `lake_bucket`, `results_bucket`, `state_bucket` | Další proměnnou přidám na požádání do společného seznamu. |
| Terraform stack | `brief-NN/infra/<stack>/` s částečným backendem, commitnutým lock souborem a testy s mock providerem; volitelně přípravný skript (například zip Lambdy) | Řádek v matici `terraform.yml` (cesta, klíč stavu, pořadí vůči ostatním stackům, přípravný skript). Přípravný skript běží v jobu plan i apply, bez AWS přístupu a před převzetím role, a musí dát pokaždé stejné bajty, jinak apply z uloženého plánu selže. |
| Volání pro probe | `brief-NN/probe.yaml`: služba, operace, parametry, a příznak, když volání není čistě čtecí nebo něco stojí | `tools/probe_data.py` je spustí všechny a zapíše jeden soubor s výsledky. Volání, která nejsou čtecí, ti před spuštěním vypíše. |
| Krok v nasazení dbt | popis jobu (například `unpublish` Briefu 12) | Přidám ho jako job do `dbt-deploy.yml`, aby role `rl-data-ci-dbt` zůstala vázaná na jeden soubor. |
| Jméno bucketu, prefixu, databáze | návrh mně | Zapíšu do tabulky jmen v `reference-data-stack.md`. |

Briefy 12 a 14 už mají šablony politik v téměř stejném tvaru (`policies/<role>.json.tftpl`,
proměnné `partition`, `region`, `account_id`, `raw_bucket`); u Briefu 12 leží pod
`brief-12/handover/brief-11/bootstrap/` a stačí je přesunout.

### 10.5 Podklady přijaté od ostatních briefů

Záznam toho, co mi sessions poslaly. Jména jsou návrhy do tabulky jmen, dokud je neschválíš.
Briefy 12 a 14 už mají podklady ve svých složkách (necommitnuté), Briefy 13 a 15 zatím jen část.

| Brief | Co dodal (2026-12-23) | Co z toho plyne pro společné soubory |
|---|---|---|
| 12 | `unpublish` bude job v `dbt-deploy.yml` (S5 dohodnuto). Otevřené Q6 Briefu 12: spustí job state machine, která maže pod zámkem pipeline, nebo provede `DELETE` sám? | Rozhodnuto 2026-12-23 (N4): state machine `rl-data-unpublish` se zámkem dodá Brief 12, job, který ji spustí, píšu já ve fázi B9. Vstup `{batch_id, reason}`, čekání přes `DescribeExecution`, po `SUCCEEDED` přestavba martů, jinak konec bez přestavby. `batch_id` se ověří regulárním výrazem, `reason` jde přes `env`. Do logu jen `status`, `error` a zamaskované `cause`. |
| 12 | Kontrakty `data_drill_run` a `synthetic_note` v `brief-12/handover/brief-11/contracts/`. Sběrač `data_drill_run` píše Brief 12: vlastník to schválil v jeho session (Q10), ověřeno v jejím přepisu. Brief 12 si to u něj nechává ještě potvrdit a do odpovědi sběrač nepíše. | I18 opraveno. Oba kontrakty uložím v A2 jako verzi 1. D16 je podle Briefu 12 schválené (2026-12-23): přibyla povinná pole `marts_corrected_at` a `mart_correction_seconds`, mimo `late_data` vždy null. V souboru ověřeno. Test dbt: `synthetic_note` (jediný typ s volným textem) nečte žádný model pod `stg_events`. |
| 12 | Filtr EventBridge pustí jen vyjmenované zdroje (D25), zdroje Briefu 11 přidá až po naší Session B. `mart_ingest_lag` v handoveru se změnil. | Řeší bod 9 v oddílu 10.2. Soubory dbt převezmu v aktuální podobě. |
| 12 | `rl_ops.ops_releases` je model dbt Briefu 11, ostatní tabulky v `rl_ops` zakládají migrace Briefu 12 (krok před `dbt build` v `dbt-deploy.yml`). | Dohodnuto, bod 11 v oddílu 10.2 platí. Práva mazat dočasné tabulky dbt dostane `rl-data-ci-dbt` v mojí základní části a jen pro `ops_releases*`. Ověřeno ve zdrojovém kódu `dbt-athena` 1.11.3: každý běh po prvním zakládá a maže `ops_releases__dbt_tmp`. |
| 12 | Z `rl_ops.ops_releases` potřebuje `started_at` a `finished_at` v UTC, jeden řádek na běh `dbt-deploy.yml`. Podle nich měří opravu martů po `late_data`. | Sloupce budou `release_id`, `dbt_invocation_id`, `source_commit`, `started_at`, `finished_at` (začátek a konec `dbt build`, ne celého workflow). Model uvnitř buildu nemůže znát jeho konec, proto se `ops_releases` z `dbt build` vynechá a spustí se zvlášť až po něm. Řádek vznikne jen po úspěšném buildu, i po přestavbě za `unpublish`; neúspěšný běh řádek nemá. `release_id` obsahuje i číslo pokusu, takže opakovaný běh nezapíše stejné ID. Role `rl-data-operator` tabulku číst smí (ověřeno v její šabloně). B9. |
| 12 | `bootstrap/roles.yaml` (5 rolí) a šablony. `trust` smí být seznam (roli `rl-data-events-ingest` přebírá EventBridge i Scheduler). Nová identita `owner_operator` oddělená od `owner_read_only`, aby dávky nemohl posílat Claude. | Beru obojí: bootstrap bude mít dvě proměnné s identitami a z položky `trust` udělá jeden statement na záznam. `iam:PassRole` bude v základní části, ale ne na `role/rl/data/*`, jak Brief 12 žádá: přesné role podle služeb (oddíl 10.6). |
| 12 | Stack `brief-12/infra/12-ingest`, stav `project51/brief-12/12-ingest/terraform.tfstate`, závisí na `11-lake`; přípravný skript na dva zipy Lambd (ještě neexistuje). | Řádek matice za `11-lake`. Pořadí: `11-lake` → migrace v `dbt-deploy.yml` → zapnutí pravidla EventBridge. |
| 12 | Provider při plánu, který mění definici state machine, podle Briefu 12 volá `states:ValidateStateMachineDefinition`, a to jde povolit jen na `*`. | Týká se i mojí údržby tabulek (B12). Ověřeno ve zdrojovém kódu provideru 6.75.0; Brief 12 ji má ve svých souborech, dokud můj základ nevznikne (A1), pak mu dám vědět. Dám ji do základní části rolí pro plan a apply, aby ji každý brief nepřidával znovu. |
| 12 | `probe.yaml`: 8 čtecích volání, nic placeného. `ci/offline.sh` a závislosti s hashi, bez `boto3`; na Linuxu skript ještě neběžel. | Do společného probe a do `ci.yml`. |
| 13 | Stack `brief-13/infra/13-kb`, stav `project51/brief-13/13-kb/terraform.tfstate`; závisí jen na bootstrapu. AWS provider podle nastavení labu (`>= 6.75.0, < 7.0.0`). | Řádek matice bez závislosti na `11-lake`. |
| 13 | Workflow `kb-release.yml`, `name: brief-13-kb-release`, `workflow_dispatch`, větev `main`, prostředí `data`; role `rl-data-ci-index`. Role `rl-data-fn-kb-search` pro službu Lambda. | Trust `rl-data-ci-index`: `sub` s `environment:data`, `job_workflow_ref` na `kb-release.yml`, `ref` `refs/heads/main`. |
| 13 | Jména: vector bucket `rl-data-kb-<účet>-eu-north-1` (opraveno podle nastavení labu), dokumentový bucket `rl-data-kb-docs-<účet>-eu-north-1`, parametry `/rl/data/kb/index_live` a `/rl/data/kb/enabled`. | Do tabulky jmen. Nové proměnné šablon `kb_vector_bucket` a `kb_docs_bucket`. |
| 13 | `offline.sh` potřebuje síť (klonuje veřejné repozitáře z GitHubu), ne AWS ani secrets. | V pořádku; commity zdrojů mají být připnuté, aby byl job opakovatelný. |
| 13 | Probe: dvě čtecí volání a jedno `bedrock-runtime InvokeModel` na Titan V2 (nic nemění, stojí zlomek centu). | Probe ho označí jako placené a vypíše před spuštěním. |
| 13 | Zákazy v základní politice role apply musí pustit S3 Vectors, funkce `rl-data-fn-*`, parametry `/rl/data/kb/*` a log group funkce. | Zohledním při návrhu zákazů v A1 a ověřím simulací v `check_golden.py`. |
| 13 | Podklady fáze 3 (2026-12-23, necommitnuté; ADR 0003 podle Briefu 13 vlastník přijal týž den, `id-token: write` smí mít jen joby `index` a `switch` v `kb-release.yml`): `roles.yaml` se dvěma rolemi, dvě politiky, rozšíření `rl-data-ci-plan` (1 842 znaků) a `rl-data-ci-apply` (2 466), golden soubory, stack se zámkem 6.75.0. Přečetl jsem je: obě rozšíření mají jen Allow, obě se vejdou do spravované politiky. Práva nikdo nezkoušel proti účtu. | Převezmu v A1. Nový klíč `trust.github: {environment, workflow_file, ref}` přijímám do formátu podkladů: vznikne z něj jeden statement se `StringEquals` na `aud`, `sub`, `job_workflow_ref` a `ref`. |
| 13 | Role apply potřebuje `iam:PassRole` na `rl-data-fn-kb-search` pro `lambda.amazonaws.com`. Oba buckety ani parametry schválně neumí smazat. | `PassRole` s přesnou rolí a `iam:PassedToService` dám do základní části (A1). Úklid stacku 13 je tvůj krok, doplním do pořadí v B14. |
| 13 | Před plánem i před apply se ve složce `brief-13/` spouští `python tools/package_lambda.py` (jen Python 3.12, bez AWS). | Přípravný krok řádku matice v `terraform.yml` (B9). |
| 13 | `kb-release.yml` volá `bash ../tools/oidc_env.sh rl-data-ci-index`. Verze z Briefu 5b pouští jen role `rl-ci-*` pod `/rl/ci/`. | `tools/oidc_env.sh` a `tools/mask.py` v kořeni píšu v B9; seznam povolených rolí bude přesný výčet pod `/rl/data/`, včetně `rl-data-ci-index`. Bez toho první build Briefu 13 nejde spustit. |
| 13 | Nový typ události `kb_chunk_indexed`, zdroj `kb_index`, klíč `[index_version, chunk_id]`, `occurred_at` je čas připnutého commitu dokumentu, takže i roky zpět. | Připomínky ke schématu jsou zapracované (ověřeno v souboru 23. 12. 2026), převezmu ho v A2 z `brief-13/handover/brief-11/contracts/kb_chunk_indexed-v1.schema.json`. Manifest míchá dny i dávky, takže ho nahrávací nástroj musí rozdělit podle `dt` a `batch_id`. Pozor: dny mimo `projection.dt.range` Athena bez chyby vynechá, začátek rozsahu tedy musí pokrýt i nejstarší dokument. Zdroj přidám do `sources.yaml`, až se bude nahrávat. |
| 13 | `offline.sh` čte i `.github/workflows/kb-release.yml`. | Job `brief-13` v `ci.yml` dělá checkout celého repozitáře (A5). |
| 15 | CI: job `brief-15` přes `brief-15/ci/offline.sh`. Brána `evals-data.yml` je vlastní workflow Briefu 15, běží v replay bez AWS a bez secrets. | Žádná role ani trust pro bránu. |
| 15 | SHOULD: workflow `data-action.yml`, role `rl-data-ci-action` vázaná na ten soubor a prostředí `data-ops`; smí jen `states:StartExecution` na `rl-data-action`. Ohlásí před založením. | Další prostředí (`data-ops`), které bys musel na GitHubu vytvořit ty. Trust až po ohlášení. |
| 15 | Nová role `rl-data-tool-evidence` (exekuční role Lambd: Athena jen workgroup `rl-data-agent`, čtení Glue `rl_ops`, čtení vybraných prefixů S3, žádný zápis). | Založí ji společný bootstrap z `brief-15/bootstrap/`. |
| 15 | Stack `brief-15/infra/15-triage`, stav `project51/brief-15/15-triage/terraform.tfstate`. Závisí na gateway, workgroup `rl-data-agent`, tabulce rozpočtu a parametru Briefu 14, na tabulkách `rl_ops` Briefu 12 a na bucketech Briefu 11. | Řádek matice až za `14-serve`. |
| 15 | Probe: čtecí volání na AgentCore, Athenu, Glue, SSM, DynamoDB a Step Functions. AgentCore je pro Brief 15 kritický. | Do společného probe; AgentCore v prvním běhu. |
| 15 | Jména: prefix `proposals/brief-15/` v bucketu výsledků Atheny. Tabulku `rl_ops.ops_actions` založí migrace ze složky `brief-15/ops/migrations/`, kterou spouští nástroj Briefu 12 `tools/migrate.py`. | Bucket výsledků má podle zadání lifecycle 7 dní, návrhy by po týdnu zmizely. Dohodnuto se session Briefu 15: prefix `ops/proposals/brief-15/` v bucketu `lake`. Do tabulky jmen. |

### 10.6 Předávání rolí službám v `rl-data-ci-apply` (bezpečnostní nález WARN, 2026-12-23)

Stav: **návrh schválil vlastník 2026-12-23** („Schvaluji návrh“). Politiky vzniknou až ve fázi A1.

**Nález:** `iam:PassRole` na `role/rl/data/*` spolu s právem měnit kód na `function:rl-data-*` by roli
apply dovolily spustit vlastní kód pod kteroukoli rolí, která důvěřuje Lambdě, i pod rolí jiného briefu.
Ověřeno v souborech Briefu 12. Nic z toho ještě není nasazené.

**Samotné zúžení `iam:PassRole` nestačí.** Změna kódu existující funkce (`lambda:UpdateFunctionCode`)
`iam:PassRole` vůbec nepotřebuje, podle dokumentace AWS ho chtějí jen `CreateFunction` a
`UpdateFunctionConfiguration`. Přesné proto musí být obojí, role i funkce.

**Řešení pro A1:**

1. V základní části je jeden statement na službu, s vyjmenovanými rolemi a `StringEquals` na
   `iam:PassedToService`:

   | Služba | Role, které smí apply předat |
   |---|---|
   | `lambda.amazonaws.com` | `rl-data-fn-validate`, `rl-data-fn-diagnose` (12), `rl-data-fn-kb-search` (13), `rl-data-tool-metric` (14), `rl-data-tool-evidence` (15) |
   | `states.amazonaws.com` | `rl-data-sfn-ingest` (12), `rl-data-table-care` (11) |
   | `events.amazonaws.com` | `rl-data-events-ingest` (12) |
   | `scheduler.amazonaws.com` | `rl-data-events-ingest` (12), `rl-data-events-care` (11) |
   | `bedrock-agentcore.amazonaws.com` | `rl-data-gateway` (14) |

   Nikdy: role `rl-data-ci-*`, `rl-data-operator`, `rl-data-agent`, `rl-data-eval`.
2. Seznam se nepíše ručně. Bootstrap ho odvodí z `trust.service` v `roles.yaml` všech briefů a výsledek
   ukáže golden soubor, takže každá nová dvojice role a služby je vidět v kontrole změn.
3. U Lambdy navíc podmínka `iam:AssociatedResourceArn`: role jen k vlastní funkci (`rl-data-tool-metric`
   i k `rl-data-fn-boundary` a od 2026-12-24 k volitelné `rl-data-tool-sql`, obě mají stejnou roli). Podle dokumentace ji podporují služby, které podporují
   `iam:PassedToService`. Jestli ji Lambda opravdu posílá, ukáže až první apply; když ne, apply
   bezpečně selže na chybějícím právu a podmínku odeberu.
4. Rozšíření briefů vyjmenují vlastní funkce, state machines, pravidla a plány. Vzor `rl-data-*` bootstrap
   odmítne testem. `lambda:AddPermission` jen s doloženým důvodem: kdo ho má, může funkci zpřístupnit
   i cizímu účtu. Brief 12 rozšíření 2026-12-23 zúžil na přesná jména a `lambda:AddPermission` odebral (ověřeno v souborech). `trust.source_arn` smí být i seznam přesných ARN. Test pustí koncovku `:*` u log group a `"Resource": "*"` jen u akcí, které AWS na zdroj omezit neumí (`states:ValidateStateMachineDefinition`, `logs:DescribeLogGroups`).
5. `check_golden.py` simulací potvrdí povolené dvojice a odmítnutí: cizí role pro Lambdu, správná role
   pro jinou službu, role `rl-data-ci-*` a `rl-data-operator` pro cokoli, změna kódu nevyjmenované
   funkce. Kontrolu bodů 2 a 4 bez AWS pustí i `ci.yml`.

**Co zůstává:** role apply je jedna pro všech pět stacků, takže smí měnit kód všech vyjmenovaných funkcí
bez ohledu na to, který stack se zrovna nasazuje. Brání tomu jen vazba na `terraform.yml` a `main`, tvoje
schválení v prostředí `data` a kontrola hashe uloženého plánu. Úplné oddělení by znamenalo jednu roli apply na
stack, zadání ale počítá s jednou. Vlastník zbytek přijal spolu s návrhem; v A1 ho zapíšu do ADR.

---

## 11. Srovnání s nastavením labu (`docs/lab-settings.md`, 2026-12-23)

Tvoje rozhodnutí z hlavní session: „pouzij nastaveni pro aws github a terraform apod podle briefu 10
z repo 50 pro vse techto 5 briefu“. Hodnoty sepsala hlavní session do `docs/lab-settings.md`. Plán
jsem s ním porovnal; kde se lišil, upravil jsem plán.

### 11.1 Co jsem v plánu změnil

| # | Nastavení labu | Plán před tím | Teď |
|---|---|---|---|
| 1 | Jedna šablona politiky a jeden golden soubor na roli, výlučné inline politiky a připojení. | Příspěvek každého briefu jako samostatná spravovaná politika (návrh kontroly, X8). | Bootstrap složí základ Briefu 11 a příspěvky briefů do jedné inline politiky role. Test hlídá velikost: inline politiky role mají limit 10 240 znaků. Když se k němu role (nejspíš `rl-data-ci-apply`) přiblíží, zeptám se tě na odchylku ke spravovaným politikám. **To už nastalo, viz oddíl 11.4.** |
| 2 | Buckety vždy `force_destroy = false`. | Úklid přes dočasné `force_destroy = true`. | Buckety vyprázdní nástroj, který spouštíš ty; `force_destroy` zůstává `false`. |
| 3 | Povinný check nemá `boto3`, `id-token`, secrets ani proměnné `AWS_*`; job spadne, když je najde. | Jedna sada závislostí. | Dvě sady: `requirements-ci.txt` (dbt-core, dbt-duckdb, sqlglot, jsonschema, pytest; bez `dbt-athena` a `boto3`) a `requirements-athena.txt` pro joby s AWS a pro nástroje. Výjimka vlastníka z 2026-12-24: joby `contracts-12` a `contracts-14` smějí instalovat `boto3` z vlastních souborů požadavků. Nástroje importují `boto3` až při volání; jejich testy používají náhrady. Na začátku jobu kontrola, že prostředí opravdu žádný přístup k AWS nemá. |
| 4 | `id-token: write` jen na jobu, který ho potřebuje, a jen když ho jmenuje přijaté ADR. | Bez ADR. | `docs/adr/0002-aws-access-from-ci.md`: joby plan a apply v `terraform.yml`, build a úklid v `dbt-pr.yml`, `dbt-deploy.yml`, později `kb-release.yml` a `data-action.yml`. |
| 5 | Povolené jsou jen akce GitHubu a `hashicorp/setup-terraform`, připnuté SHA. | Neurčeno. | Komentář do pull requestu píše skript přes `gh api` s právem `pull-requests: write` jen na tom jobu. Uložený plán jde přes `tools/plan_store.py` jako v Briefu 7 a před apply se porovná SHA-256. Žádná akce třetí strany. |
| 6 | Terraform `~> 1.17`, AWS provider `>= 6.75.0, < 7.0.0`, zamčeno na 6.75.0. | „Jeden společný pin“ bez čísla. | Převzato. Brief 13 potřebuje nejméně 6.24.0, to sedí. |
| 7 | Session role nejvýš 3600 s; `runs-on: ubuntu-24.04`; `timeout-minutes` na každém jobu; `permissions: contents: read` nahoře; `persist-credentials: false`; `pip install --require-hashes --no-deps`. | Částečně. | Převzato pro všechny workflow a role. |
| 8 | Kontroly po každé změně Terraformu: `fmt -check -recursive`, `init -backend=false -lockfile=readonly`, `validate`, `test`. | `fmt`, `validate`, `test`. | Doplněn `init` s lock souborem jen pro čtení. |

Beze změny, protože plán už odpovídal: Region, tagy, tvar jmen bucketů, klíče stavu, backend,
trust se `StringEquals` a tabulka podmínek (pull request `workflow`; `main` a prostředí
`job_workflow_ref`, u prostředí i `ref`), jediný secret `ACCOUNT_ID`, `tools/oidc_env.sh`, kdo smí
co v AWS, souhrnný job `ci` jako povinný check bez filtru na cesty a bez matice.

### 11.2 Společné soubory v kořeni, které přebírám do správy

| Soubor | Stav | Co navrhuji |
|---|---|---|
| `.gitignore`, `.gitattributes`, `.terraform-version`, `.python-version` | Commitnuté v A0 (`73f3372`). | Do `.gitignore` přibyly řádky pro dbt (`target/`, `dbt_packages/`, `logs/`, `*.duckdb`, `.user.yml`): zkompilované SQL v `target/` může nést jména bucketů s ID účtu. |
| `.claude/settings.json` | Zavedeno 2026-12-23 s tvým souhlasem („Ano, zaveď je“), commitnuto v A0. | Návrh byl v oddílu 11.3. Dotaz před `gh pr merge` je doplněný a schválený. Platí pro všech pět sessions. |
| `.claude/agents/public-repo-security.md` | Commitnutý v A0, upravený podle schválených rozhodnutí. | Nevytvořil ho Brief 11. Před prvním pushem musí proběhnout. |
| `.gitleaks.toml`, `.pre-commit-config.yaml` | Commitnuté v A0, převzaté z `project50`. | Hook pre-commit se neinstaluje, dokud se commituje z Windows. |

### 11.3 Pravidla oprávnění pro Claude v `project51` — schváleno a zavedeno 2026-12-23

Vychází z `.claude/settings.json` Briefu 10. Zakazuje příkazy; nic nepovoluje navíc.

- **Zůstává beze změny:** `terraform apply`, `destroy`, `import`, `taint`, `refresh`, zásahy do stavu
  a `force-unlock`; profily `tf-admin`, `rl-apply`, `rl-operator`; `tools/apply.py`; převzetí role
  přes `sts`; čtení a zápis `~/.aws/credentials` a okolí; výpis proměnných prostředí a proměnné
  `AWS_ACCESS_KEY_ID` a podobné; `aws configure` a vytvoření přístupového klíče; na GitHubu zápisová
  volání `gh api`, secrets, proměnné, rulesety, prostředí, schválení nasazení, nastavení repozitáře,
  release, spuštění workflow a `gh auth token`.
- **Vypouštím (nástroje Briefu 10, které tu nejsou):** `tools/triage.py`, `tools/agent_switch.py`,
  `tools/drill.py`, `probe_ai`, přesun endpointu AgentCore Runtime, workflow `evals-live`, a
  dotazy „ask“ na živou evaluaci a `tools/label.py`.
- **Přidávám (kroky, které jsou v Briefu 11 jen tvoje):** `probe_data`, `load_raw.py`,
  `empty_buckets.py` a `dbt` s `--target athena`.
- **Doplněno 2026-12-23 (N5):** dotaz „ask“ před každým `git push`. Brief 10 ho neměl; tady je
  repozitář veřejný a sdílí ho pět sessions.

Ostatní sessions si svoje nástroje, které smíš spouštět jen ty, doplní návrhem mně.

### 11.4 Dříve otevřené body, rozhodnuté v oddílu 12

- **Sdílený checkout po zapnutí rulesetu.** Změny půjdou jen přes pull request, takže každý brief
  bude potřebovat vlastní větev a vlastní git worktree. Rozhodnuto (N6): založí se po prvním pushi
  a před rulesetem.
- **První push.** Dosavadních 6 commitů na `main` už má adresu noreply (ověřeno 2026-12-23,
  přepis jsi potvrdil v N7), zbývá bezpečnostní kontrola a tvůj pokyn. Historii nepřepisuji a nepushuji.
- **Politika role `rl-data-ci-apply` se nevejde do limitu.** Součet inline politik role smí mít
  10 240 znaků a zvýšit to nejde (dokumentace IAM, ověřeno 2026-12-23). Rozšíření jen od Briefů 12
  a 14 mají po dosazení proměnných 8 605 znaků (3 282 + 5 323) a chybí základ Briefu 11 i Briefy 13
  a 15. `rl-data-ci-plan` má z rozšíření zatím 4 976, `rl-data-ci-dbt` 1 889.
  *Rozhodnuto (N1):* odchylka od `docs/lab-settings.md` pro `rl-data-ci-apply` a `rl-data-ci-plan`:
  základ s Deny zůstane inline, rozšíření každého briefu bude vlastní spravovaná politika (limit
  6 144 znaků, výchozí kvóta 20 na roli) s golden souborem a výlučným připojením. Stejně to řešily
  Briefy 7 a 8 (`rl-agent-stack`). Pro ostatní briefy se nemění nic: dodávají tytéž soubory.

---

## 12. Rozhodnutí z 2026-12-23

**Vlastník schválil všechny body N1 až N8 i celý oddíl 12.2 podle doporučení („Schvaluji vše“).**
Podklad byly tři dokumenty: `CLAUDE.proposed.md` (dnes `CLAUDE.md`), `data-interfaces-v1.md` (body I1 až I21,
oddíl 10) a `reference-data-stack.md` (11 bodů, oddíl 7.2). Ve fázi A0 se přesunuly do kořene repozitáře.
Implementace tím nezačala, na tu čekám na zvláštní pokyn.

### 12.1 Body, které měnily dřívější rozhodnutí

| # | Otázka | Rozhodnuto |
|---|---|---|
| N1 | Práva role `rl-data-ci-apply` se nevejdou do limitu 10 240 znaků na roli (oddíl 11.4). Nastavení labu počítá s jednou inline politikou. | Povolit odchylku pro `rl-data-ci-apply` a `rl-data-ci-plan`: zákazy zůstanou inline, každý brief dostane vlastní spravovanou politiku. |
| N2 | `batch_id` se nezmění, když se opraví kolektor nad stejným commitem. Opravený soubor by se nikdy nenahrál (I10). | Přidat do výpočtu číslo revize zdroje, od 1. Mění už dohodnutý tvar, proto to dám vědět Briefu 12. |
| N3 | Zadání chce „většinu pokusů“ a „cenu na správný úkol“, ale Brief 10 ani jedno nedefinuje (I4, I5). | Většina: správných pokusů víc než polovina. Cena: všechny pokusy děleno úkoly správnými ve všech pokusech. README uvede, že definice jsou naše. |
| N4 | Q6 Briefu 12: maže `unpublish` přímo job, nebo state machine pod zámkem? | State machine se zámkem, aby do `stg_events` nikdo nezapisoval mimo zámek. |
| N5 | Pushi dnes brání jen text pravidel, ne nastavení. | Přidat dotaz „ask“ před každým `git push`. |
| N6 | Kdo smí commitovat a kde se bude pracovat, až ruleset zakáže přímý push do `main`. | Každá session commituje svoji složku bez ptaní, kromě politik a workflow. Po prvním pushi a před rulesetem dostane každý brief vlastní větev a worktree. |
| N7 | Všech 6 commitů na `main` už má adresu noreply, ale nastavení labu přepis pořád vede jako otevřený. | Potvrdit, že jsi historii přepsal ty. Pak nechám opravit `docs/lab-settings.md`. |
| N8 | Probe v účtu vytvoří a zase smaže bucket, dvě workgroups, databázi Glue, tabulky a skupinu plánů a dvakrát zavolá model. Spočítaná cena je pod 0,01 USD plus zlomek centu za model. | Povolit. Spouštíš ho ty, s pravidly úklidu z `reference-data-stack.md`, oddíl 5.5. |

### 12.2 Ostatní schválené body

| Oblast | Co platí |
|---|---|
| Data | Každý běh číst jen z repozitáře, kde vznikl (I1). Klíč evaluace rozšířit o `run_label` a `aa_rerun` (I2). Nahrané události se nemění (I3, I11). `restore-db` v martu rozdělit na běžící a nový uzel (I21). Ostatní body I6 až I20 podle doporučení v dokumentu. |
| Verze | dbt-core 1.12.8, dbt-athena 1.11.3, dbt-duckdb 1.12.0, duckdb 2.0.1. Metadata balíčků se snesou, společný běh ověří až fáze A4; záloha je dbt-core 1.11. Instalace dbt-core 1.12 stahuje jeden program z GitHubu, jeho hash je kontrolovaný. |
| dbt | `table_type: iceberg` pro celý projekt a pojmenování `schema_table_unique`, obojí hlídané testem. Bez toho by zapomenutý model skončil v bucketu výsledků, který po 7 dnech maže. |
| Jména | Celá tabulka jmen v `reference-data-stack.md`, oddíl 4. Rozšiřuje návrh z oddílu 10.2 a má před ním přednost. |
| Údržba tabulek | `VACUUM` jen nad `rl_core`: s výchozím nastavením maže snapshoty starší 5 dní, a ty potřebuje obnova v Briefu 12 a evaluace v Briefu 14. |
| Pravidla práce | Zbylé body z `CLAUDE.proposed.md`: správa kořenových souborů, úprava bezpečnostního agenta, úpravy zákazů, předávání modelů přes `brief-NN/handover/`, Lambda na Pythonu 3.12, žádný zůstatek kreditu v Gitu, README anglicky. |
| Termín | Free plan končí 2027-05-09. Živé běhy dokončit předtím a o placeném plánu rozhodnout do 2027-04-09. |

### 12.3 Co se ze schválených bodů udělalo a co zbývá

- Zákazy pro nástroje Briefů 12 a 13, které smíš spouštět jen ty. **Zavedeno 2026-12-23** s tvým
  souhlasem („Přidej zákazy“) v `.claude/settings.json`, commitnuté v A0. Každý vzor pro Bash i PowerShell:

  | Vzor | Co zastaví | Co dál projde |
  |---|---|---|
  | `*data_drill*--operator-profile*` | ostrý drill a jeho nápravu | sestavení dávky bez přepínače, testy |
  | `*send_batch*--operator-profile*` | odeslání dávky do bucketu | totéž |
  | `*migrate*--profile*` | založení tabulek `rl_ops` tvým profilem | `--dry-run`, testy |
  | `*kb_empty*--yes*` | úklid indexu Briefu 13 | výpis bez `--yes`, testy |
  | `*kb_rollback*--yes*` | přepsání živého ukazatele indexu | totéž |

  Existuje zatím jen `migrate.py`. Brief 12 navrhl `*migrate.py*--profile*`; bez přípony vzor chytí i
  spuštění jako modul. Zkrácené přepínače musí nástroje odmítat (`allow_abbrev=False`), jinak jde vzor
  omylem minout: `migrate.py` to už dělá, u ostatních je to v plánech Briefů 12 a 13.
- Kontrola bezpečnostním agentem `public-repo-security` (už existuje, oddíl 11.2) před commitem
  `.claude/` a `CLAUDE.md`, a přesun tří dokumentů do kořene: fáze A0.
- Přesné předávání rolí a test, který odmítne vzor `rl-data-*` (oddíl 10.6): fáze A1.

### 12.4 Stav příprav (2026-12-23)

Připraveno a otestováno offline: A1 až A6, nástroj pro A7, B8 až B10, generátor pro B11, B12, ADR 0001 a 0002 (přijaté 2026-12-24) a
nástroje úklidu pro B14. Na AWS ani na GitHubu nic z toho neběželo. Workflow jsou návrhy v `docs/drafts/root/`.

Odchylka od zadání: `rl-data-ci-plan` nemá právo na zámek stavu. S touto rolí běží kód z pull requestu, který by jinak mohl
zámek smazat nebo držet; plány proto běží s `-lock=false`.

Čeká na vlastníka: připnuté commity, schválení workflow, blokace veřejného přístupu k S3 na úrovni
účtu (dnes není nastavená) a první apply. Teprve potom jdou A7, živá parita, měření B11, README a `what-changes-at-100x.md`.

Probe 2026-12-23: 21 z 22 volání podle očekávání. Kontrola `ListEngineVersions` četla špatné pole odpovědi, takže celý běh
skončil před testy Icebergu; oprava je v `tools/probe_calls.py`.

Probe 2026-12-24: 22 z 22 volání a 16 z 16 testů podle očekávání, v účtu nic nezůstalo. Athena vrací vnořený `payload` jako text
JSON, ale bez mezer a s klíči malými písmeny. Rozbitý řádek bez `ignore.malformed.json = true` shodí celý dotaz (C15). Tabulka
v `glue.tf` proto zůstává, jak je. Živá část A0 je tím hotová.

Role `rl-data-action` a `rl-data-ci-action` Briefu 15 jsou uvolněné a stack `15-action` je poslední v pipeline. Workflow
`data-action.yml` čeká na prostředí `data-ops` a na rozhodnutí o přesunu do kořene; ADR 0005 Briefu 15 je přijaté (`dd3e66f`).

### 12.5 Co zůstává neověřené

- dbt-athena 1.11.3 spuštěná pod dbt-core 1.12.8 (fáze A4 a A7).
- Založení plánu ve Scheduleru na Free plan. Probe ověřil jen skupinu plánů (C14).
- Evaluace na skutečných datech: Brief 10 zatím nemá žádný živý výsledek.
- Ceny Titan, Nova Lite, DynamoDB, Lambda a AgentCore (potřebují je Briefy 13 a 14).

## 13. Otevřené po kontrolách (2026-12-26)

Nic z toho nebrání prvnímu pushi. Nálezy jsou z čtení kódu, nic nebylo vyzkoušeno na AWS ani na GitHubu.

- `teardown` neověřuje zbytky `14-governance` (Lake Formation), dvě resource policy z `bootstrap/deliveries.tf` ani log delivery
  gatewaye, a pořadí úklidu `14-governance` neuvádí.
- Mazání bucketů smaže i to, co do nich někdo zapíše po potvrzení. Před krokem 22 vypnout plán table care.
- Prázdné `--profile ""` u mazání bucketů a u nahrávání znamená výchozí profil (ten je jen pro čtení a nástroje ho odmítají).
- Odhady ceny nepočítají požadavky LIST na S3 u dotazů nad `rl_raw.events`: asi 0,013 USD na build dnes, asi 0,14 USD
  s `events_first_day = 2024-10-01`. Limit skenování je nezastaví.
- Lake bucket nemá pravidlo na nedokončené multipart uploady. Účet nemá budget alarm.
- Apply role možná při nasazení `14-serve` nebude mít `logs:DescribeResourcePolicies`, `xray:ListResourcePolicies`
  a `xray:GetTraceSegmentDestination`. Přidat jen to, co apply skutečně odmítne.
- `dbt-pr`: pull request zavřený s konfliktem nespustí `cleanup`; konflikt nejdřív vyřešit.
- `data-interfaces-v1.md` v seznamu typů nemá `kb_chunk_indexed` (soubor v kořeni, chce souhlas vlastníka).
- `collectors/evals.py` nekontroluje `schema_version` výsledků Briefu 10.
- Zastaralé věty v README, `dbt/README.md`, `what-changes-at-100x.md` a v tomto plánu (stav, contracts, dbt docs, marty).
- Přepnutí `stg_events_external` (krok 4 Briefu 12): `tests/test_dbt_project.py` nedovolí zapnuté
  pravidlo (`ingest_rule_enabled` v `brief-12`), dokud tabulku staví i dbt. Vypnuté pravidlo s dbt mimo (návrat) projde.
- Brief 14 nepřevzal `kb_search` od Briefu 13.
- Neověřeno: modely proti dbt-athena 1.11.3, bajtová shoda fixtures `drills_*` a `evals_b10` s piny po kontrole.
- Athena: dbt-athena 1.11.3 neumí boolean oddíl při dávkování nad 100 oddílů (`srv_tool_calls`, až data překročí asi 50 měsíců).
  Unit testy se na Atheně nespouštějí; `dbt build --target athena` vždy s `--exclude-resource-type unit_test`.
- Než `terraform.yml` začne nasazovat: balíčky `14-serve` se sestavují v jobu s `id-token: write`. Stavět je v jobu bez něj,
  nebo instalovat jen s `--only-binary=:all:`.
- `tools/readme_tables.py` staví DuckDB se `stg_events_external: false`, takže přepnutí jeho sestavení nemění.
