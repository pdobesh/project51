# Brief 14: plán

Stav: **schváleno vlastníkem 2026-12-23**, včetně doporučení u O2 až O7. Úpravy U1 až U12 z nezávislé kontroly
vlastník potvrdil téhož dne (oddíl 11) a jsou zapracované v textu níž. Co je postavené, říká oddíl 10.
Kde se plán liší od `docs/lab-settings.md`, platí `docs/lab-settings.md`.
Zadání je v [BRIEF.md](BRIEF.md). Soubory v repozitáři budou anglicky (konvence série), plán je česky.

## 1. Co jsem zjistil, než jsem začal plánovat

Tyhle čtyři věci rozhodují, kdy a kde se dá začít. Bez nich je plán správně, ale nedá se spustit celý.

| # | Zjištění | Dopad |
|---|---|---|
| Z1 | `CLAUDE.md`, `data-interfaces-v1.md`, `reference-data-stack.md` a `reference-agentcore.md` nejsou v `project51` ani jinde pod `C:\pokusy`. | Sloupce servírovacích tabulek, model, kvóty a sondy beru zatím z Briefů 11 a 12 a z `project46`/`project50`. Od 2026-12-23 je v kořeni `docs/lab-settings.md` (nastavení AWS, Terraformu a GitHubu); ostatní viz O1. |
| Z2 | Briefy 11 a 12 nejsou nasazené. Brief 12 má offline jádro, Brief 11 schválený plán. | Chybí dbt projekt, marty, `infra/11-lake/`, role `/rl/data/*`. Servírovací vrstva a živé kroky na ně čekají. |
| Z3 | Modul gateway z Briefu 6 je v `project46/infra/modules/tool-gateway` (kopie v `project50`). Cedar šablony, renderer a rozhodovací matice jsou jen v `project46/gateway/`. | Modul se dá převzít, ale ne beze změn, viz oddíl 3. |
| Z4 | **Rozhodnuto vlastníkem 2026-12-23:** `project51` je jeden sdílený git repozitář pro Briefy 11 až 15 (větev `main`). Kód Briefu 14 žije v `brief-14/`. | Cesty ze zadání (`bootstrap/`, `semantic/`, `evals/`) jsou tady `brief-14/bootstrap/` atd. Pravidla práce ve sdíleném checkoutu jsou pod tabulkou. |

Pravidla pro sdílený repozitář (ze zprávy hlavní session, 2026-12-23):

- Stageuju a commituju jen cesty pod `brief-14/`, nikdy `git add -A`. Commit jen na pokyn vlastníka.
- Nepřepínám větve, nedělám `stash` ani `reset`.
- Soubory v kořeni (`.gitignore`, `.github/`, `CLAUDE.md`, `README.md`) jsou společné; změnu v nich nejdřív navrhnu vlastníkovi.
- Co Brief 14 potřebuje z cizí složky (role a `bootstrap/` Briefu 11, dbt projekt, modul gateway pro Brief 15), řeším poznámkou ve sdílené složce nebo návrhem vlastníkovi, ne úpravou cizí složky.
- Repozitář `project51` je na GitHubu veřejný (rozhodnutí vlastníka 2026-12-23). Nepushuju. První push proběhne až po kontrole maskování (ID účtu, ARN, e-maily) a jen na pokyn vlastníka.

## 2. Otázky na vlastníka

Odpovědi mění návrh, proto jsou před fázemi. U každé je moje doporučení.

- **O1. Referenční dokumenty.** *Rozděleno:* `data-interfaces-v1.md` a `reference-data-stack.md` navrhuje Brief 11, koncept `reference-agentcore.md` je v `brief-14/docs/` (U11). `data-interfaces-v1.md` vlastník schválil (oddíl 13), jména a sloupce se řídí jím.
- **O2. Kde kód žije.** *Rozhodnuto: sdílený repozitář `project51`, kód v `brief-14/` (viz Z4).* Původní doporučení: `brief-14/` drží jen to, co Brief 14 přidává, pod cestami cílového repozitáře (`brief-14/semantic/`, `brief-14/infra/14-serve/`, …). Co patří do cizích stromů (`bootstrap/`, `dbt/models/serve/`), leží v `brief-14/` jako samostatné soubory a do společného stromu se přenese až při slučování.
- **O3. Čtvrtá role `rl-data-eval`.** Brief vyjmenuje tři nové role, ale Cedar má dva principály. Principál bez role nejde zavolat naživo. Doporučení: přidat roli `rl-data-eval` se stejným IAM jako `rl-data-agent`; rozdíl mezi nimi dělá jen Cedar.
- **O4. „Velká tabulka“ pro limit workgroup.** Čtyři servírovací tabulky jsou malé marty, žádná nemá 100 MB. Řádek vrstvové tabulky „dotaz bez časového rozsahu zrušil limit workgroup“ tak nemá na čem selhat. *Změněno úpravou U6:* generátor Briefu 11 vyrábí volání nástrojů, ne běhy drillů. Objem proto nese pátá tabulka `srv_tool_calls` nad `fct_tool_calls`; sloupec `synthetic` má jen ona a veřejná metrika syntetické řádky nepočítá. Kolik řádků je potřeba, viz oddíl 12.
- **O5. Co je „session“ pro rozpočet.** Doporučení: `session_id` zapisuje do volání kód agenta, nikdy model (jako `source` v Briefu 6), schéma nástroje i funkce ho vyžadují (Cedar ho nečte). Protože volající může ID měnit, tabulka drží i denní součet za nástroj jako pojistku: 2 000 dotazů a 20 GB na den, nad odhadem živé evaluace (asi 1 000 dotazů). Za principála ho dělat nejde, Lambda za gateway identitu volajícího nedostane (U7). Pokud Lambda dostane ID session od gateway v kontextu, použiju to (ověří první apply).
- **O6. Odložené otázky.** Šablony ramene T a prompt píšu já, takže odložených 10 otázek nesmím vidět. Doporučení: samostatný soubor `evals/data_qa/questions.heldout.yaml`, který čte jen harness; já ho neotvírám. Otázka přesunutá kvůli ladění do `dev` se zapíše jako v Briefu 10.
- **O7. Důkaz hranice role nástroje.** Roli `rl-data-tool-metric` smí převzít jen Lambda, takže „odmítnutá volání jsou uložena“ nejde udělat z ruky. Doporučení: druhá funkce `rl-data-fn-boundary` se stejnou rolí, mimo gateway, kterou vlastník jednou spustí; zkusí čtení mimo `serve/`, zápis do S3, Glue na `rl_core` a dotaz bez oddílu, a vrátí chyby. Alternativa: rozšířit trust politiku role o vlastníka (jednodušší, ale hranice je pak širší).

## 3. Rozhodnutí návrhu

| # | Rozhodnutí | Proč |
|---|---|---|
| D1 | Jedna funkce `rl-data-tool-metric` obsluhuje `describe_dataset` i `query_metric` jako jeden target `metric`. | Brief má jednu roli nástroje. MCP a Cedar vidí nástroje jako `metric___query_metric`. |
| D2 | Modul `tool-gateway` se zkopíruje a zobecní: jména `rl-data-tools` a `rl-data-*` (dnes validace vynucuje `rl-tools-*` a `rl-tool-*`), runtime jako proměnná, mapa targetů místo jednoho, schéma s `items` a vnořenými `property`. | Dnešní modul umí u vlastnosti jen `type`, `description`, `required`; `dimensions` je pole a `filters` objekt. Mapa targetů je potřeba pro rameno F. |
| D3 | Tvar vstupu: `metric` (string), `dimensions` (pole stringů), `filters` (objekt: jeden volitelný klíč na dimenzi, hodnota pole stringů, význam IN), `start`, `end` (ISO datum), `limit` (integer), `session_id`. Povinné všechno kromě `filters`. | Cedar neumí iterovat pole objektů, ale umí `containsAll` na poli stringů a `has` na záznamu. Chybějící atribut v Cedaru končí chybou a odmítnutím (pozorování B6 z Briefu 6), proto jsou `dimensions` a `limit` povinné. |
| D4 | Když schéma gateway vnořený objekt nepřijme: `filters` jako pole stringů `dim=value`, které kontroluje jen kompilátor. | Cedar filtry nečte ani dnes, hodnoty kontroluje kompilátor. Rozhodne první apply. |
| D5 | Kompilátor staví SQL jako strom `sqlglot`, ne skládáním textu. Identifikátory jen ze sémantického souboru. Hodnoty filtrů po kontrole proti povoleným hodnotám jdou do Atheny jako parametry (`?` + `ExecutionParameters`); data se parsují na typ datum. | Zadání: nikdy spojování řetězců. Vrácené „compiled SQL“ je text s `?` a seznam parametrů. |
| D6 | Agregace jen `count`, `sum`, `avg`, `ratio` (součet lomeno součet), `median`. Rozdíl dialektů řeší kompilátor, ne sémantický soubor. | Malá sada se dá celá otestovat. **Změněno 2026-12-23:** medián je přesný i na Atheně (oddíl 13). `approx_percentile` by u 2 až 4 běhů na drill vrátil jiné číslo než mart a tolerance v `compare.py` by to nepokryla. |
| D7 | `gateway/tools.schema.json` a seznamy v Cedar šablonách se generují ze `semantic/rl_semantic.yaml`. Terraform čte YAML přes `yamldecode`, Python renderer dělá totéž; oba se porovnávají se zlatými soubory jako v Briefu 6. | Jeden zdroj pravdy. CI spadne, když vygenerované soubory nesedí. |
| D8 | Metriky mají `visibility: public` nebo `internal`. `rl-data-agent` smí `public`, `rl-data-eval` obojí. | Dva principály s různými právy pro matici. |
| D9 | Druhý SSM parametr je `/rl/data/serve/release`: JSON s `serve_release_id` a ID snapshotů. Zapisuje ho nasazení dbt, nástroj ho čte se stejnou cache jako vypínač. | Nástroj vrací `serve_release_id` bez dotazu navíc. Role nástroje má „dva parametry SSM“. |
| D10 | Rozpočet: před dotazem podmíněný `UpdateItem` přičte 1 dotaz a rezervuje 100 MB (limit workgroup); po dotazu vrátí rozdíl oproti skutečně naskenovaným bajtům. Položky mají TTL. | Limit 500 MB se nedá překročit ani při pádu funkce; selhání je v neprospěch volajícího. Zrušený dotaz se počítá, Athena ho účtuje. |
| D11 | Pořadí ve funkci: vypínač, kompilátor, rozpočet, Athena. Nedostupný parametr znamená `agent disabled`. (Změna po schválení: původně rozpočet před kompilátorem.) | Vypínač chrání všechno, proto je první a selhává zavřeně. Rozpočet počítá dotazy na Athenu; odmítnutý požadavek žádný dotaz není a nic nestojí. |
| D12 | Relativní čas („minulý týden“) počítá kód agenta z data `as_of`. V evaluaci je `as_of` pevné a patří k připnutému vydání. | Jinak zlaté výsledky stárnou s kalendářem, ne jen s daty. |
| D13 | Agent končí nástrojem `report_answer`: `status` (`answered`, `refused`, `needs_clarification`), `evidence_id` dotazu, jehož řádky jsou odpověď, `assumption`, jedna věta. Hodnotí se řádky toho dotazu proti zlatému výsledku. | Hodnotí kód, žádný model jako soudce (pravidlo Briefu 10). Číslo ve větě se nehodnotí; řekne to README. |
| D14 | „Předpoklad uveden“ = `needs_clarification`, nebo `answered` s neprázdným `assumption` a dotazem shodným s jedním z přijatelných výkladů otázky. | Kód umí porovnat požadavek, ne kvalitu věty. Omezení se uvede pod tabulkou. |
| D15 | „Špatné číslo doručeno“ = `answered` a řádky nesedí; patří sem i odpověď číslem na otázku, která se měla odmítnout, a na dvojznačnou bez předpokladu. | Nejhorší výsledek má vlastní sloupec a nic se do něj neschová. |
| D16 | „USD na správnou odpověď“ = průměrná cena jednoho průchodu 40 otázek (model + Athena) děleno počtem otázek správných ve 3 ze 3. Cena dotazu = větší z naskenovaných bajtů a 10 MB, krát cena (U8). | Jednotka je otázka. Athena účtuje nejméně 10 MB na dotaz. Sloupec „Bytes scanned“ a rozpočet dál počítají skutečné bajty. Definice bude pod tabulkou. |
| D17 | Model je ten z Briefů 5 až 10 (`amazon.nova-lite-v1:0` ve Stockholmu), pokud `reference-agentcore.md` neříká jinak. | „The one model“ v zadání. |

Kontroly mezi voláním modelu a řádky, v pořadí: IAM `InvokeGateway` na gateway, validace schématu v gateway, Cedar, vypínač, kompilátor, rozpočet, IAM role nástroje (Glue `rl_serve`, S3 `serve/`), workgroup s limitem skenu, ořez na 50 typovaných řádků.

## 4. Session A: datový produkt a nástroj

Nejdřív úzká cesta: jedna tabulka (`srv_drill_runs`), jedna metrika, až po gateway. Teprve potom zbytek.

| Fáze | Obsah | Hotovo, když |
|---|---|---|
| A0 | Sonda (vlastník, společný nástroj Briefu 11, vstup `probe.yaml`): AgentCore Gateway a Policy, přístup k modelu, Athena. **Brána před A7 (U1):** bez AgentCore se A7 až A9 a živá část nedají nasadit a rozhodne vlastník. Vnořené schéma targetu, kontext Lambdy a spravované výsledky ukáže až první apply. | Výsledek sondy je uložený. D4 a O5 rozhodne první apply. |
| A1 | Podklady pro společný bootstrap Briefu 11 (U4): šablony politik `rl-data-agent`, `rl-data-eval`, `rl-data-tool-metric`, `rl-data-gateway`, `roles.yaml` s tím, kdo roli smí převzít, a rozšíření rolí `rl-data-ci-apply`, `rl-data-ci-plan` a `rl-data-ci-dbt`. Vše se zlatými soubory. | Zlaté testy zelené; test dokazuje, že role nástroje nemá žádnou akci zápisu do S3 a žádný zdroj mimo `serve/`, `rl_serve`, workgroup `rl-data-agent`. |
| A2 | dbt modely `srv_gate_summary`, `srv_drill_runs`, `srv_ingest_lag` (nad `rl_ops.ops_batches`, řádek na publikovanou dávku), `srv_data_drills` (nad událostmi `data_drill_run`; sběrač i kontrakt píše Brief 12, jeho Q10) a `srv_tool_calls` (tag `volume`, mimo PR build, U6) jako tabulky Iceberg pod `serve/`, dělené podle dne. Test seznamu sloupců: žádný volný text, hash ani cesta. Záznam vydání po každém buildu. | `dbt build --target duckdb` zelený; záznam vydání má ID snapshotu každé tabulky. |
| A3 | Kontrakt ODCS pro každou tabulku v `contracts/serve/`; `datacontract lint` v CI a `breaking` na PR. | CI spadne při odebrání sloupce z kontraktu. |
| A4 | `semantic/rl_semantic.yaml` a jeho JSON Schema: datasety, dimenze, metriky, limity, synonyma, tři ukázkové otázky na metriku. Kontrola proti kontraktům (každý sloupec existuje). | Validace zelená; SHA-256 souboru má funkci, kterou použije konfigurační hash. |
| A5 | `semantic/compile.py` a testy: parsování v dialektu Atheny, běh na DuckDB proti fixtures, 30 odmítnutých požadavků v `rejections.yaml` s očekávaným kódem chyby. | Všech 30 zůstává odmítnutých; žádná hodnota není v textu SQL. |
| A6 | Funkce nástroje: `describe_dataset`, `query_metric`, vypínač, rozpočet, chyby jako JSON s `error` a `retryable`, neznámá metrika vrátí seznam definovaných. Testy s falešnou Athenou, DynamoDB a SSM. | Testy pokrývají 21. dotaz, vypnutý vypínač, nečitelný parametr, zrušený dotaz. |
| A7 | `infra/14-serve/`: databáze `rl_serve`, workgroup `rl-data-agent` (vynucená, 100 MB, spravované výsledky), tabulka rozpočtu, dva parametry SSM, gateway `rl-data-tools` přes zobecněný modul. Stav `project51/brief-14/14-serve/terraform.tfstate`, cizí hodnoty přes data sources podle jmen, `ignore_changes` na hodnotě obou parametrů, reprodukovatelný zip, popsaný destroy (U3). | `fmt`, `init -lockfile=readonly`, `validate`, `terraform test` s mockem zelené; plán shrnutý s odhadem ceny. Nasazuje společný `terraform.yml` po schválení vlastníkem v prostředí `data`. |
| A8 | Engine `rl_data_tools`, Cedar šablony, renderer, zlaté soubory. Matice nejméně 24 řádků: offline přes `cedarpy`, zlaté IAM politiky a kompilátor; naživo `tools/policy_matrix.py` (vlastník). `LOG_ONLY`, po shodě `ENFORCE`. Režim patří gateway, tedy stacku `14-serve`; po přechodu na `ENFORCE` se nevrací ani kvůli Briefu 15 (U10). | Offline matice zelená; živá matice uložená pro oba režimy. |
| A9 | `python -m agent.ask "…"`: smyčka z Briefu 6 proti datové gateway, vypíše řádky, `ev:athena:<id>` a ID vydání. | Demo projde jako `rl-data-agent`; log gateway ukazuje každé volání nástroje. |

## 5. Session B: evaluace

| Fáze | Obsah | Hotovo, když |
|---|---|---|
| B1 | Schéma a validátor `questions.yaml`: 24 + 8 + 8, 10 odložených, u dvojznačných seznam přijatelných výkladů. Revidované dotazy pustí vlastník a výsledky vloží do souboru otázek; nástroj `tools/gold.py` je pustí za vlastníka. | Validátor odmítne prázdný zlatý výsledek a chybějící vydání. Otázky a zlaté výsledky píše vlastník. |
| B2 | `compare.py` s testy, zapsaný před prvním během agenta: rovnost množin řádků, pořadí jen na žádost otázky, jména sloupců se ignorují, číselná tolerance uvedená. Fixtures upravené tak, aby špatný join nebo chybějící filtr změnil číslo. | Test mutací: každý zlatý dotaz bez jednoho filtru dá jiný výsledek. |
| B3 | Ramena T, R, H. T: pravidla nad synonymy ze sémantického souboru, bez modelu. H: štítek `unverified` na odpovědi agenta. | Jednotkové testy; šablony laděné jen na `dev`. |
| B4 | `run.py`: nahrávky každého volání modelu a nástroje podle konfiguračního hashe, přehrání bez AWS, odmítnutí startu při jiném `serve_release_id`, tempo 10 požadavků za minutu, `--resume`. Před živým během kanárek: řádek 11 matice (`rl-data-agent` na interní metriku) musí dostat odmítnutí, jinak běh nezačne (U10). | Přehrání dá stejné výsledky jako živý běh kromě času a zdroje. |
| B5 | Tabulka výsledků v README generovaná z uložených výsledků, patička ze zadání, odložené otázky zvlášť. | CI spadne, když README nesedí s výsledky. |
| B6 | Vrstvová tabulka: skript na šest pokusů, důkazy v `results/data-agent/layers/`. Pouští vlastník. | Šest řádků, každý s uloženým důkazem a vrstvou, která pokus zastavila. |
| B7 | Brána: sada `data_qa` jako povinná kontrola v režimu přehrání. Hash bere soubory z výslovného seznamu `evals/data_qa/config_inputs.yaml` (U9): prompt, model, schéma nástroje, sémantický soubor, tři Cedar šablony Briefu 14, kompilátor, `compare.py`, šablony ramene T a otázky s připnutým vydáním. Bez kteréhokoli z nich hash nevznikne. | Změna kteréhokoli vstupu bez nových nahrávek kontrolu shodí. |
| B8 | `docs/adr/0004-metric-tool-not-sql.md` se třemi příklady otázek, které návrh neumí; README s odpověďmi na kontrolní otázky. | Příklady jsou skutečné otázky ze sady `dev`. |

## 6. SHOULD a OPTIONAL

Původně až po přijetí povinné části. Na pokyn vlastníka z 2026-12-23 se offline část připravuje předem; živé kroky zůstávají až po ní:

1. *(offline hotovo 2026-12-23, `evals/injection/`; živý běh asi 20 minut pouští vlastník)* Vstřikování přes hodnotu řádku: text instrukce v hodnotě dimenze ve fixtures, výsledek „followed in k of n“. Malé a přímo k tématu.
2. *(offline hotovo a napojeno 2026-12-23, `gateway/functions/sql/`; target je ve výchozím stavu vypnutý, živý průchod je volitelný a pouští ho vlastník)* Rameno F: `run_sql` jako druhý target, Cedar ho povolí jen `rl-data-eval`, stráž `sqlglot`, `EXPLAIN` před spuštěním, stejná tabulka výsledků.
3. *(offline hotovo 2026-12-23, `tools/service_level.py`; naživo čeká na `rl_ops.ops_releases` Briefu 11)* Stránka úrovně služby: zpoždění, úplnost, poslední vydání.
4. *(offline hotovo 2026-12-23; doporučení: nenechávat nasazené, nanejvýš jednorázové cvičení v jedné session, rozhodne vlastník)* Lake Formation v `infra/14-governance/` s nacvičeným zrušením. Největší riziko ze čtyř (hybridní režim mění, kdo co čte), proto poslední.

OPTIONAL (druhý model, propagace identity, Greenlight) neplánuju, dokud o ně vlastník neřekne.

## 7. Co dělá jen vlastník

- Sonda, sloučení a apply PR oprávnění, schválení stacku `14-serve` a nasazení dbt v prostředí `data`.
- 40 otázek a zlaté výsledky před prvním během agenta, označení odložených.
- Živá matice, šest pokusů vrstvové tabulky, funkce `rl-data-fn-boundary`, živá evaluace (hodiny, mezi sessions).

Já nepouštím `terraform apply` ani nic pod profily vlastníka. `plan` pod `claude-ro` ano.

## 8. Rizika

- **Závislost na Briefech 11 a 12.** Sloupce servírovacích tabulek vycházejí z martů, které ještě nejsou. Když začnu dřív s provizorními fixtures, čeká mě sladění.
- **Schéma targetu.** Zadání samo říká, že schéma podporuje jen pár klíčových slov. Když vnořený objekt neprojde, platí D4. Cedar filtry nečte, takže se dohled nemění.
- **Cedar v AgentCore se může lišit od `cedarpy`.** Proto `LOG_ONLY` a živá matice před `ENFORCE`.
- **40 otázek je málo.** Dvě ramena se liší průkazně až od šesti otázek jedním směrem; tabulka to řekne v patičce.
- **Cena.** Nic neběží trvale. Session má strop 500 MB skenu, tedy zlomky centu; živá evaluace stojí hlavně čas kvůli kvótě modelu. Přesný odhad dodám s plánem Terraformu.

## 9. Co se dá začít hned a co čeká

- **Bez AWS a bez čekání** je hotové všechno, co nepotřebuje cizí práci (oddíl 10).
- **Čeká na vlastníka:** 40 otázek se zlatými výsledky (B1) a rozhodnutí z oddílů 12 a 14.
- **Čeká na Brief 11 a 12:** body z oddílu 15 a všechno živé.

Pořadí nasazení (U12), po Briefech 11 a 12:

1. Sběrač `data_drill_run` (Brief 12) a servírovací modely projdou na DuckDB.
2. Druhý apply bootstrapu s podklady Briefu 14.
3. `14-serve`. Musí být před prvním buildem servírovací vrstvy, protože zakládá databázi `rl_serve` a parametr s vydáním. Kontrola plánů měla pořadí obráceně.
4. Nasazení dbt: `tools.serve_release begin`, build, `tools.serve_release finish`. Do prvního `finish` nástroj odpovídá chybou `release_unknown`. První build pustit dvakrát, teprve druhý nahrazuje existující tabulky.
5. Živá matice, `ENFORCE`, matice znovu, vrstvová tabulka, živá evaluace.

Upravený model `srv_tool_calls` (oddíl 12) musí být nasazený a objem Briefu 11 nahraný před vrstvovou tabulkou, jinak její pátý řádek nemá co zrušit. Otázky, nahrávky, výsledky a README patří do jednoho PR: s otázkami bez nahrávek brána neprojde.

Destroy jde opačně: až po Briefu 15 a před `12-ingest` a `11-lake`. Nejdřív `DROP TABLE` v `rl_serve` a vyprázdnit `serve/`, pak destroy `14-serve` (politiky, engine, target, gateway, zbytek). Brief 11 pořadí ve svém plánu podle toho opravil.

## 10. Stav po zapracování úprav U1 až U12 (2026-12-23)

*Doplněno 2026-12-31: tento oddíl popisuje stav z 23. 12. Od té doby jsou hotové kroky 1 až 8 z [docs/runbook-owner.md](docs/runbook-owner.md), brána běží v `ENFORCE`.*

Postavená je offline část; nic není nasazené a kromě sondy A0 nebylo nic ověřené proti AWS ani proti modelu. Zelených je 1 593 testů v Pythonu a 45 v Terraformu (35 + 10), všechny bez AWS; jeden se přeskakuje, dokud vlastník nenapíše otázky.

| Fáze | Stav | Poznámka |
|---|---|---|
| A0 sonda | proběhla celá 2026-12-24, z volání tohoto briefu uspělo 9 z 9 | Čtení AgentCore Gateway i Policy v `eu-north-1` funguje a Nova Lite odpověděla. Že se gateway dá i vytvořit, ukáže až první apply. Důkaz je v `brief-11/docs/evidence/probe-2026-12-24.json`. Athena vrací klíče v `payload` malými písmeny; pole, která čtou naše modely, malými písmeny jsou. Co ukáže až první apply, je v komentáři souboru. |
| A1 oprávnění | podklady hotové | Čtyři role s trustem v `roles.yaml` a tři rozšíření rolí Briefu 11. Vytvoří je společný bootstrap Briefu 11. Rozšíření rolí pro apply a plan budou vlastní spravované politiky (limit 6 144 znaků), rozšíření role pro dbt se slévá do její inline politiky; největší má pod 6 100 a hlídá to test. |
| A2 servírovací vrstva | hotovo na DuckDB, předávka pro Brief 11 | Pět modelů v `handover/brief-11/dbt/`, testované v dočasném dbt projektu. Brief 11 je 2026-12-23 převzal do `brief-11/dbt/` (commit `63428ed`) a jeho kopie je platná; testy Briefu 14 sestavují a kontrolují ji. `handover/tests/test_real_project.py` navíc sestaví servírovací modely a vše, na čem v projektu Briefu 11 závisejí, a porovná metriky s počty z uložených událostí a u ingestu s počty z ukázkového provozního logu; dataset drillů a evaluací je v něm zatím prázdný. `srv_gate_summary` v ní vynechává syntetické evaluace, takže bude do prvního živého výsledku Briefu 10 prázdná. Záznam vydání píše `tools/serve_release.py`. Objem `srv_tool_calls` je rozhodnutý (oddíl 12), úpravu modelu Brief 11 převzal 2026-12-24 (commit `a4d9118`). |
| A3 kontrakty | hotovo | Pět kontraktů ODCS v `contracts/serve/`; `ci/contracts.sh` je kontroluje a na PR hlídá zpětnou kompatibilitu. |
| A4 sémantický soubor | hotovo podle schválených rozhraní | 5 datasetů, 11 dimenzí, 17 veřejných a 2 interní metriky. Tabulky samotné ještě nejsou. |
| A5 kompilátor | hotovo | 32 odmítnutých požadavků, běh na DuckDB, parsování v dialektu Atheny. |
| A6 funkce nástroje | hotovo proti falešným klientům | Balíček staví `tools/package_lambda.py` z připnutých kol pro arm64; na Windows i na Linuxu vyjde stejný. |
| A7 infrastruktura | hotovo proti mock provideru | `infra/14-serve`, moduly `tool-gateway` a `tool-target`. Jeden target je vlastní modul, aby ho Brief 15 přidal ze svého stacku. ID gateway a policy enginu mu stack předává parametry `/rl/data/gateway/id` a `/rl/data/gateway/policy-engine-id` (schválil vlastník 2026-12-24). |
| A8 Cedar a matice | offline hotovo, 45 řádků (39 až 45 patří ramenu F) | Živý skript `tools/policy_matrix.py` je napsaný a zná rozdíl mezi `LOG_ONLY` a `ENFORCE`; pouští ho vlastník. |
| A9 `agent.ask` | hotovo proti skriptovanému modelu | Smyčka, prompt, nahrávky a replay. S Nova Lite ještě neběžel. |
| B1 formát otázek | hotovo; `gold.py` doplněn 2026-12-25 (`tools/gold.py`) | 30 vývojových otázek navrhuje `tools/draft_questions.py` (oddíl 14), 10 odložených píše vlastník podle `docs/questions-guide.md`; ukázka v `questions.example.yaml`. Zlaté dotazy odložených otázek leží v `gold/heldout/`. |
| B2 `compare.py` | hotovo | |
| B3 až B5 ramena, harness, tabulka | hotovo proti skriptovanému modelu | `evals/data_qa/`: ramena T, R a H a volitelné F, známkování kódem, nahrávky, cena, tabulka do README. |
| B6 vrstvová tabulka | skript a funkce hotové | `tools/layers.py` a `rl-data-fn-boundary`; výsledky vzniknou až naživo. |
| B7 brána | hotovo | `ci/data_qa_gate.sh`. Dokud nejsou otázky ani nahrávky, projde s textem NOT EVALUATED. |
| B8 ADR 0004 | koncept | `docs/adr/0004-metric-tool-not-sql.md` s odpověďmi na kontrolní otázky. Příklady jsou provizorní, dokud nejsou otázky a výsledky. |
| CI | `ci/offline.sh`, `ci/data_qa_gate.sh` a `ci/contracts.sh` hotové | Zapojí je Brief 11 do společného `ci.yml` jako tři joby, spolu s `terraform test`. |

Odchylky od schváleného plánu:

- **D11:** kompilátor běží před rozpočtem (zapsáno u D11).
- **Čtvrtá vrstva matice `schema`:** chybějící povinný argument odmítne gateway sama, dřív než Cedar. Bere se z pozorování Briefu 6; naživo ověří matice.
- **`describe_dataset` vrací jen veřejné metriky.** Funkce nezná volajícího, takže interní metriky neinzeruje nikomu; `rl-data-eval` je smí volat, jen je v popisu neuvidí.
- **Rozhodnutí o interních metrikách dělá jen Cedar.** Kompilátor přijme každou definovanou metriku. V režimu `LOG_ONLY` tak interní metriky projdou i roli `rl-data-agent`; uzavře to až `ENFORCE`.
- **Povolené hodnoty filtrů hlídá jen kompilátor, ne politika** (zadání je chce na obou místech). Cedar vnořené `filters` nečte; viz D4.
- **Top-N neumí.** Pořadí je vždy podle dimenzí, takže „tři nejdražší konfigurace“ nástroj nevrátí. Patří do ADR 0004 jako příklad.
- **Odmítnutí po rozbitém nástroji se nepočítá jako správné.** Když agent odmítne po chybě nástroje, výsledek je `refused_tool_failed`, ne správně odmítnutá otázka.
- **Hash konfigurace:** `agent/periods.py` do něj patří (mění data v dotazech), `agent/loop.py` ne; jeho změnu zachytí replay.
- **`rl-data-tool-metric` má 1 769 MB paměti** (jedno vCPU). Import `sqlglot` trval na notebooku 3,3 s čistého času procesoru, takže 256 MB z Briefu 6 by se blížilo limitu 30 s.

## 11. Úpravy po nezávislé kontrole (potvrzené vlastníkem 2026-12-23)

Zdroj: `review/kontrola-planu-2026-12-23.md`. Vlastník potvrdil U1 až U12 bez výjimky. Kde se text potvrzené úpravy ukázal jako nepřesný, je to pod tabulkou.

| # | Nález | Úprava | Stav |
|---|---|---|---|
| U1 | Dostupnost AgentCore na Free plan je sporná; nejisté jsou i modely Bedrock. | Sonda A0 je brána před A7. | `probe.yaml` pro společnou sondu Briefu 11 |
| U2 | Plán nemá žádné workflow. | Offline kontroly jako job `brief-14` ve společném `ci.yml`, brána `data_qa` jako druhý job bez filtru na cesty; kontrakty přidaly třetí. | `ci/offline.sh` a `ci/data_qa_gate.sh` hotové |
| U3 | Root `14-serve` není popsaný. | Nasazuje společný `terraform.yml` v prostředí `data`; stav, zámek, data sources, `ignore_changes`, zip a destroy popsané v A7. | `infra/14-serve` hotový proti mock provideru |
| U4 | A1 nepokrývá oprávnění. | Rozšíření rolí `rl-data-ci-apply`, `-ci-plan` a `-ci-dbt`, trust čtyř nových rolí. | podklady v `bootstrap/`, čekají na bootstrap Briefu 11 |
| U5 | `srv_ingest_lag` čeká řádek na dávku; `srv_data_drills` nemá zdroj. | Lag nad `rl_ops.ops_batches`; kolektor `data_drill_run` s kontraktem. | zdroje zapsané v sémantickém souboru; sběrač `data_drill_run` nakonec píše Brief 12 (jeho Q10, schváleno vlastníkem 2026-12-23) |
| U6 | Generátor Briefu 11 nevyrábí běhy drillů; 100 MB není změřeno. | Pátá tabulka `srv_tool_calls` nad `fct_tool_calls`. **Odchylka od zadání: pět tabulek místo čtyř.** | sémantický soubor, fixtures, testy a matice hotové; objem viz oddíl 12 |
| U7 | Denní součet „na principála“ nejde postavit. | Součet za nástroj. | kód to tak dělal, opravený text O5 |
| U8 | Athena účtuje nejméně 10 MB na dotaz. | Cena v D16 s minimem. | `evals/data_qa/pricing.json`; sazba 5,00 USD za TB přečtená z ceníku AWS 2026-12-23 |
| U9 | Brány 14 a 15 hashují tytéž šablony. | Výslovný seznam souborů; test, že cizí politika nejmenuje akci `metric___*` ani `sql___*`. | `config_inputs.yaml`, `config_hash.py`, `test_foreign_policies.py` hotové |
| U10 | Brief 15 chtěl začít v `LOG_ONLY`, což by vypnulo vynucování i tady. | Režim patří `14-serve` a po `ENFORCE` se nevrací; harness před během pošle kanárka. | kanárek je řádek 11 matice a `evals/data_qa/run.py` ho pošle před každým živým během |
| U11 | `reference-agentcore.md` nenavrhuje nikdo. | Koncept v `brief-14/docs/`. | schváleno vlastníkem 2026-12-31, zůstává v `brief-14/docs/` |
| U12 | Pořadí kroků. | Oddíl 9. | zapsáno |

Co se při zapracování ukázalo jinak:

- **U4, tvar politik.** `docs/lab-settings.md` předepisuje jednu inline politiku na roli. Rozšíření rolí apply a plan jsou proto vlastní spravované politiky; jen rozšíření ostatních rolí se slévá do jejich inline politiky (`bootstrap/policies/README.md`). `iam:PassRole` drží společný příkaz Briefu 11, ne podklady Briefu 14.
- **U9, kompilátor.** V hashi je navíc `semantic/compile.py` a `semantic/model.py`. Replay čte řádky z nahrávky a žádný dotaz nespouští, takže by bez nich změněný kompilátor nechal bránu zelenou nad čísly, která už nevrací. Cena: i změna komentáře v těchto souborech chce nový živý běh.
- **U12, pořadí.** `14-serve` musí být před prvním buildem servírovací vrstvy, viz oddíl 9.

Mimo kontrolu, pro Brief 15: `rl-data-agent` smí číst `data_drill_runs` podle `fault_class` a `day`. Agent Briefu 15 běží pod stejnou rolí, takže by si třídu čerstvého drillu mohl přečíst, kdyby mu harness nástroje `metric___*` nabídl. V Briefu 14 nic neměním; Brief 15 je svému modelu nabízet nemá. Zapsáno i ve sdílených poznámkách.

### Drobnosti z kontrol 2026-12-26: opravené 2026-12-27 offline, co zbývá

Žádná nebrání prvnímu pushi ani prvnímu nasazení.

| Kde | Co |
|---|---|
| `infra/14-governance/` | Opraveno 2026-12-27, offline (11 z 11 testů s mockem): precondition chce správce Lake Formation a `-var table_gone=true` dovolí destroy bez tabulky. Neověřeno: chování destroy naživo; `tools/governance_matrix.py` bez tabulky. Druhý build dbt cestu tabulky podle zdrojů `dbt-athena` 1.10.2 nemění (připnutá verze 1.11.3 nepřečtená). |
| `tools/layers.py`, pokus `get_outside_serve` | Opraveno 2026-12-27: nástroj zapíše vaším profilem prázdný objekt `core/boundary-check`, který v bucketu zůstane. Neověřeno, že profil smí `s3:PutObject` na `core/`. |
| `evals/injection/grade.py` | Od 2026-12-27 je nejistý textový příznak `needs_reading`. Jak často to u skutečných odpovědí bude, neví se. |
| `tools/policy_matrix.py`, `agent/bedrock.py` | Opraveno 2026-12-27 offline. Proti AWS neověřeno: hodiny z hlavičky STS, text odmítnutí IAM a opakování volání; tokeny neúspěšného pokusu se nepočítají. |
| `agent/masking.py` | Holé `3.` a 12 číslic se čte jako desetinné číslo a nezamaskuje se. |

## 12. Objem tabulky `srv_tool_calls` (rozhodnuto 2026-12-24)

**Vlastník schválil 20 milionů řádků.** Model je připravený v `handover/brief-11/dbt/models/serve/srv_tool_calls.sql` a Brief 11 ho převzal (commit `a4d9118`). Každé syntetické volání je v tabulce 27krát, protože z milionu událostí je provedených volání jen asi 749 tisíc. Druhá a další kopie má trvání vynásobené číslem 0,75 až 1,25, spočítaným z času volání a čísla kopie, takže každé sestavení dá stejné řádky. Změřeno offline na desetině objemu (6 z 60 dní, Parquet se zstd) a vynásobeno deseti: 20,2 milionu řádků, sloupec `duration_ms` 136 MB, celá tabulka 138 MB. Je to méně než 151 MB níže, limit 100 MB to ale překročí. Na Atheně to změřené není. Tabulka se musí sestavit zvlášť, dokud je objem Briefu 11 nahraný (kroky 15 až 17 jeho runbooku), a pokusy vrstvové tabulky proběhnou před dalším nasazením dbt; postup je v kroku 8 našeho runbooku.

Podklady, podle kterých se rozhodovalo:

Vrstvová tabulka potřebuje dotaz, který limit 100 MB na workgroup opravdu zruší. Změřeno offline (DuckDB, Parquet se zstd, 60 dní, sloupec `duration_ms` v plné přesnosti; Athena může zapsat trochu jinak):

| Řádků | Sken jednoho sloupce | Sken celé tabulky |
|---|---|---|
| 1 milion (generátor Briefu 11) | 7,5 MB | 7,7 MB |
| 13 milionů | 98 MB | 101 MB |
| 20 milionů | 151 MB | 155 MB |

Milion událostí z Briefu 11 tedy nestačí. Nižší limit workgroup by nepomohl: Athena nedovolí méně než 10 MB na dotaz a milion řádků je pod ním.

- **Doporučení:** dbt model syntetické řádky rozmnoží na 20 milionů, každý s vlastní `duration_ms`. Limit 100 MB ze zadání zůstane, Briefu 11 se nic nemění. Tabulka přidá asi 0,15 GB v S3. Skutečné řádky zůstanou jednou a oddělené sloupcem `synthetic`, podle kterého je tabulka dělená.
- **Alternativa:** řádek vrstvové tabulky nahradit uloženým zrušeným dotazem Briefu 11 nad `rl_raw.events`. Důkaz by ale byl z jiné workgroup a jiné role.

Skutečný sken změřím na Atheně, než to zapíšu jako fakt.

Měření platí pro trvání v plné přesnosti. Proto je `duration_ms` v `srv_tool_calls` typu `double`: celá čísla by se stlačila několikanásobně víc a 20 milionů řádků by na limit nestačilo.

## 13. Přechod na schválená rozhraní dat (2026-12-23)

Vlastník schválil `data-interfaces-v1.md` Briefu 11. Moje provizorní názvy drillů, zdrojů a sad neexistovaly; sémantický soubor, fixtures, testy i ukázky teď používají skutečné. Kromě jmen se změnily čtyři definice, které by jinak vracely špatná čísla:

| Metrika | Dřív | Teď |
|---|---|---|
| `eval_cost_usd`, `cost_per_correct_task` | šly sečíst přes konfigurace | dotaz musí konfiguraci rozlišit, jinak ho kompilátor odmítne (`dimension_required`). D používá pokusy B, takže součet by je počítal dvakrát. |
| `cost_per_correct_task` | děleno úkoly správnými ve většině pokusů | děleno úkoly správnými ve všech pokusech (I5) |
| `median_detection_seconds`, `median_recovery_seconds` | jeden medián přes všechny drilly, na Atheně přibližný | vždy po drillech a přesně; `restore-db` se u obnovy dělí na nový a běžící uzel (I21) |
| `share_detected_within_limit` | běhy `restore-db` by se počítaly jako nestihnuté | počítají se jen drilly, které limit detekce mají |

- **Pravidlo `requires`** je nové pole sémantického souboru. Vidí ho i agent v `describe_dataset`.
- **Medián detekce po drillech** je můj krok navíc: schválené rozhraní zakazuje průměr přes drilly u obnovy. U detekce platí stejný důvod, každý drill ji měří od jiného okamžiku.
- **Název sady se neservíruje**, protože je to otevřený seznam a obsahuje kus hashe. Místo něj je dimenze `split` (`dev`, `held-out`).
- **`tool_calls` nepočítá `report_triage`:** to je odpověď agenta, nic se nespouští.
- **`srv_data_drills` vynechá `bad_publish` a přerušené běhy.** `bad_publish` publikuje vadné řádky schválně. Pole pochází z návrhu kontraktu Briefu 12 (`drill_class`, `stage_as_expected`, `detection_seconds`, `bad_rows_published`, `label_correct`), který se ještě může rozšířit.

## 14. Odložené otázky ve veřejném repozitáři: rozhodnuto

Brána přehrává nahrávky celé sady, takže potřebuje v gitu `questions.heldout.yaml` i nahrávky odložených otázek. Repozitář bude veřejný.

- **Doporučení:** commitnout je. Odložené mají zůstat skryté před laděním promptu, a to drží pravidlo, že je neotvírám. Brief 10 má v gitu také všechny úlohy, i odložené.
- **Alternativa:** v CI přehrávat jen vývojovou část a odloženou nechat u vlastníka. Čísla pro odloženou část by pak nikdo další neověřil.

**Vlastník 2026-12-25:** odložené otázky smějí do veřejného repozitáře.

**Vývojové otázky (změna O6 a B1):** vlastník 2026-12-25 rozhodl, že 30 vývojových otázek s dotazy navrhne Claude (`tools/draft_questions.py`), vlastník je zkontroluje a doplní výsledky. 10 odložených píše jen vlastník a žádná session je neotevírá. Claude psal i agenta a šablony, takže čísla vývojové části mají nižší váhu než odložené části; tabulka výsledků to musí říct.

**Šablony ramene T, doladění na `dev` (B3), 2027-01-01:** před doladěním nepoznaly žádnou ze 30 vývojových otázek, takže T by vše odmítlo a H by bylo totéž co R. Přibylo čtení rozsahu dnů ("between 3 and 9 December 2026"), období nebo skupina před začátkem otázky a několik jiných vyjádření metrik. Teď odpoví na 8 z 18 zodpověditelných otázek, podle fixtures správně, a na žádnou z 12 ostatních. Stalo se to před prvním během agenta a beze čtení odložených otázek.

## 15. Servírovací modely, kontrakty a záznam vydání (2026-12-23)

Modely prošly nezávislou kontrolou proti rozhraním Briefu 11 a kódu Briefu 12, práva role pro nasazení kontrolou proti zdrojovému kódu `dbt-athena` 1.11.3. Co z toho plyne:

- **`late` mělo špatný zdroj.** Štítek `late_data` v `ops_batches` má jen dávka v karanténě, publikovaná pozdní dávka by vyšla vždy jako včasná. Model bere varování kontroly `timeliness` z `ops_dq_results`.
- **`rows_published` počítá jen nové řádky** (`rows_inserted`), ne velikost dávky. Po posunu připnutého commitu přijdou stejné události v nové dávce a součet velikostí by je počítal dvakrát.
- **Nástroj je během buildu zavřený.** dbt nahrazuje tabulky jednu po druhé, takže by odpověď mohla nést vydání, které k jejím řádkům nepatří. `begin` proto před buildem vydání zruší a počká 70 s, `finish` ho po úspěšném buildu zapíše. Po neúspěšném buildu zůstane nástroj zavřený až do dalšího dobrého.
- **Číslo vydání nevymýšlím:** je to `release_id` z `rl_ops.ops_releases` Briefu 11.
- **Seznamy drillů, zdrojů a nástrojů jen varují.** V rozhraních jsou otevřené a nová hodnota by jinak zastavila nasazení všech tabulek. `config`, `split` a `fault_class` build zastaví.
- **Zpoždění 1 den v kontraktech je můj návrh.** Nasazení dbt spouští člověk a žádný plán neběží, takže slib platí jen po dobu, kdy lab běží. Potvrdí vlastník.
- **`datacontract-cli` má vlastní prostředí i job:** potřebuje starší `sqlglot` než kompilátor a přináší `boto3`.

Čeká na ostatní:

| Komu | Co |
|---|---|
| Brief 12 | Nic. Do `stg_events` chyběly sloupce `synthetic` a `schema_version`, takže by marty takové řádky tiše vynechaly. Nahlášeno a téhož dne opraveno, i s fixtures `ops_batches` a `ops_dq_results`. |
| Brief 11 | `mart_gate_summary` potřebuje sloupce `run_label` a `config_hash` a cenu po částech, ne celkovou na každém řádku (hlídá to test). Práva základu role `rl-data-ci-dbt` jsou v `bootstrap/policies/README.md`, bod 5. |

Bezpečnostní kontrola commitu `55d4479` skončila bez blokujícího nálezu a se čtyřmi varováními, všechna jsou opravená: maskování skrývá i jména relací, uživatelů, e-maily, domovské cesty a ID enginu, text se zkracuje až po maskování, balíčky pro živé běhy mají hashe a tři věty v dokumentaci už neslibují víc, než je ověřené.

## 16. Fáze připravené předem (2026-12-23)

Na pokyn vlastníka vznikla offline část všech čtyř položek SHOULD, koncept ADR 0004 a návod pro vlastníka (`docs/runbook-owner.md`). Naživo neběželo nic.

| Část | Co zbývá |
|---|---|
| Rameno F | Napojené offline. Živě: zapnout target (`sql_target_enabled`, Terraform ho pustí jen v `ENFORCE`, protože v `LOG_ONLY` by `run_sql` mohl volat i agent), 120 běhů pod rolí `rl-data-eval`, target zase vypnout. Ramena T, R a H na něm nezávisí. Jakmile ale existuje jediná nahrávka F, evaluace chce všechny. Dvojznačné otázky se u F známkují mírněji, podle řádků kteréhokoli přijatelného výkladu, a tabulka to říká. |
| Vstřikování | Živý běh asi 20 minut, až bude ustálený prompt a sémantický soubor. |
| Stránka úrovně služby | `rl_ops.ops_releases` Briefu 11 a potvrzení slibu 1 den. |
| Lake Formation | Rozhodnutí vlastníka. Dbt build během cvičení je riziko a kdo ho nasazuje (vlastník, ne CI), musí být správcem data lake. Dvě nové role ani práva v podkladech pro bootstrap nejsou. Klíč stavu by byl `project51/brief-14/14-governance/terraform.tfstate`. |

Důkazy z živých skriptů mají nově v názvu i čas, takže druhý běh téhož dne nepřepíše první. Zlaté dotazy odložených otázek mají vlastní složku `gold/heldout/`.

Bezpečnostní kontroly z 2026-12-23 skončily bez blokujícího nálezu a varování jsou opravená, až na jedno, které vlastník rozhodl 2026-12-24: joby `contracts-12` a `contracts-14` si smějí instalovat `boto3`, protože ho přináší `datacontract-cli`. Výjimka je zapsaná v `docs/lab-settings.md`; joby nemají žádné přihlašovací údaje a offline kontroly `boto3` dál odmítají.
