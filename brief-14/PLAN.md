# Brief 14: plán

Stav: **schváleno vlastníkem 2026-12-23**, včetně doporučení u O2 až O7. O1 (referenční dokumenty) zůstává otevřená.
Co je postavené, říká oddíl 10.
Zadání je v [BRIEF.md](BRIEF.md). Soubory v repozitáři budou anglicky (konvence série), plán je česky.

## 1. Co jsem zjistil, než jsem začal plánovat

Tyhle čtyři věci rozhodují, kdy a kde se dá začít. Bez nich je plán správně, ale nedá se spustit celý.

| # | Zjištění | Dopad |
|---|---|---|
| Z1 | `CLAUDE.md`, `data-interfaces-v1.md`, `reference-data-stack.md` a `reference-agentcore.md` nejsou v `project51` ani jinde pod `C:\pokusy`. | Sloupce servírovacích tabulek, model, kvóty a sondy beru zatím z Briefů 11 a 12 a z `project46`/`project50`. Před psaním kódu je potřebuju dostat. |
| Z2 | Briefy 11 a 12 nejsou postavené: `brief-11/` a `brief-12/` obsahují jen `BRIEF.md`. | Chybí dbt projekt, fixtures, marty, `infra/11-lake/`, role `/rl/data/*`. Servírovací vrstva a živé kroky na ně čekají. |
| Z3 | Modul gateway z Briefu 6 je v `project46/infra/modules/tool-gateway` (kopie v `project50`). Cedar šablony, renderer a rozhodovací matice jsou jen v `project46/gateway/`. | Modul se dá převzít, ale ne beze změn, viz oddíl 3. |
| Z4 | `project51` není git repozitář a každý brief má vlastní složku. | Brief 14 mluví o `bootstrap/`, `semantic/`, `evals/` v jednom repozitáři s Briefy 11 a 12. Navrhuju stavět v `brief-14/` jako překryv se stejnými relativními cestami, viz O2. |

## 2. Otázky na vlastníka

Odpovědi mění návrh, proto jsou před fázemi. U každé je moje doporučení.

- **O1. Referenční dokumenty.** Kde jsou čtyři dokumenty ze Z1? Doporučení: vložit je do kořene `project51`, čtou je i ostatní briefy.
- **O2. Kde kód žije.** Doporučení: `brief-14/` drží jen to, co Brief 14 přidává, pod cestami cílového repozitáře (`brief-14/semantic/`, `brief-14/infra/14-serve/`, …). Co patří do cizích stromů (`bootstrap/`, `dbt/models/serve/`), leží v `brief-14/` jako samostatné soubory a do společného stromu se přenese až při slučování.
- **O3. Čtvrtá role `rl-data-eval`.** Brief vyjmenuje tři nové role, ale Cedar má dva principály. Principál bez role nejde zavolat naživo. Doporučení: přidat roli `rl-data-eval` se stejným IAM jako `rl-data-agent`; rozdíl mezi nimi dělá jen Cedar.
- **O4. „Velká tabulka“ pro limit workgroup.** Čtyři servírovací tabulky jsou malé marty, žádná nemá 100 MB. Řádek vrstvové tabulky „dotaz bez časového rozsahu zrušil limit workgroup“ tak nemá na čem selhat. Doporučení: `srv_drill_runs` dostane syntetické řádky z generátoru Briefu 11 (sloupec `synthetic`, metriky je standardně filtrují pryč), dost na překročení 100 MB. Alternativa: pátá tabulka jen pro objem.
- **O5. Co je „session“ pro rozpočet.** Doporučení: `session_id` zapisuje do volání kód agenta, nikdy model (jako `source` v Briefu 6), Cedar ho vyžaduje. Protože volající může ID měnit, tabulka drží i denní součet na principála jako pojistku. Pokud Lambda dostane ID session od gateway v kontextu, použiju to (ověří sonda).
- **O6. Odložené otázky.** Šablony ramene T a prompt píšu já, takže odložených 10 otázek nesmím vidět. Doporučení: samostatný soubor `evals/data_qa/questions.heldout.yaml`, který čte jen harness; já ho neotvírám. Otázka přesunutá kvůli ladění do `dev` se zapíše jako v Briefu 10.
- **O7. Důkaz hranice role nástroje.** Roli `rl-data-tool-metric` smí převzít jen Lambda, takže „odmítnutá volání jsou uložena“ nejde udělat z ruky. Doporučení: druhá funkce `rl-data-fn-boundary` se stejnou rolí, mimo gateway, kterou vlastník jednou spustí; zkusí čtení mimo `serve/`, zápis do S3, Glue na `rl_core` a dotaz bez oddílu, a vrátí chyby. Alternativa: rozšířit trust politiku role o vlastníka (jednodušší, ale hranice je pak širší).

## 3. Rozhodnutí návrhu

| # | Rozhodnutí | Proč |
|---|---|---|
| D1 | Jedna funkce `rl-data-tool-metric` obsluhuje `describe_dataset` i `query_metric` jako jeden target `metric`. | Brief má jednu roli nástroje. MCP a Cedar vidí nástroje jako `metric___query_metric`. |
| D2 | Modul `tool-gateway` se zkopíruje a zobecní: jména `rl-data-tools` a `rl-data-*` (dnes validace vynucuje `rl-tools-*` a `rl-tool-*`), runtime jako proměnná, mapa targetů místo jednoho, schéma s `items` a vnořenými `property`. | Dnešní modul umí u vlastnosti jen `type`, `description`, `required`; `dimensions` je pole a `filters` objekt. Mapa targetů je potřeba pro rameno F. |
| D3 | Tvar vstupu: `metric` (string), `dimensions` (pole stringů), `filters` (objekt: jeden volitelný klíč na dimenzi, hodnota pole stringů, význam IN), `start`, `end` (ISO datum), `limit` (integer), `session_id`. Povinné všechno kromě `filters`. | Cedar neumí iterovat pole objektů, ale umí `containsAll` na poli stringů a `has` na záznamu. Chybějící atribut v Cedaru končí chybou a odmítnutím (pozorování B6 z Briefu 6), proto jsou `dimensions` a `limit` povinné. |
| D4 | Když schéma gateway vnořený objekt nepřijme: `filters` jako pole stringů `dim=value`, které kontroluje jen kompilátor. | Cedar pak filtry nevidí; zapíše se do ADR jako omezení. Rozhodne sonda v A0. |
| D5 | Kompilátor staví SQL jako strom `sqlglot`, ne skládáním textu. Identifikátory jen ze sémantického souboru. Hodnoty filtrů po kontrole proti povoleným hodnotám jdou do Atheny jako parametry (`?` + `ExecutionParameters`); data se parsují na typ datum. | Zadání: nikdy spojování řetězců. Vrácené „compiled SQL“ je text s `?` a seznam parametrů. |
| D6 | Agregace jen `count`, `sum`, `avg`, `ratio` (součet lomeno součet), `median`. Rozdíl dialektů (Athena `approx_percentile`, DuckDB `quantile`) řeší kompilátor, ne sémantický soubor. | Malá sada se dá celá otestovat. Medián na Atheně je přibližný; tolerance v `compare.py` to pokryje a README to řekne. |
| D7 | `gateway/tools.schema.json` a seznamy v Cedar šablonách se generují ze `semantic/rl_semantic.yaml`. Terraform čte YAML přes `yamldecode`, Python renderer dělá totéž; oba se porovnávají se zlatými soubory jako v Briefu 6. | Jeden zdroj pravdy. CI spadne, když vygenerované soubory nesedí. |
| D8 | Metriky mají `visibility: public` nebo `internal`. `rl-data-agent` smí `public`, `rl-data-eval` obojí. | Dva principály s různými právy pro matici. |
| D9 | Druhý SSM parametr je `/rl/data/serve/release`: JSON s `serve_release_id` a ID snapshotů. Zapisuje ho nasazení dbt, nástroj ho čte se stejnou cache jako vypínač. | Nástroj vrací `serve_release_id` bez dotazu navíc. Role nástroje má „dva parametry SSM“. |
| D10 | Rozpočet: před dotazem podmíněný `UpdateItem` přičte 1 dotaz a rezervuje 100 MB (limit workgroup); po dotazu vrátí rozdíl oproti skutečně naskenovaným bajtům. Položky mají TTL. | Limit 500 MB se nedá překročit ani při pádu funkce; selhání je v neprospěch volajícího. Zrušený dotaz se počítá, Athena ho účtuje. |
| D11 | Pořadí ve funkci: vypínač, kompilátor, rozpočet, Athena. Nedostupný parametr znamená `agent disabled`. (Změna po schválení: původně rozpočet před kompilátorem.) | Vypínač chrání všechno, proto je první a selhává zavřeně. Rozpočet počítá dotazy na Athenu; odmítnutý požadavek žádný dotaz není a nic nestojí. |
| D12 | Relativní čas („minulý týden“) počítá kód agenta z data `as_of`. V evaluaci je `as_of` pevné a patří k připnutému vydání. | Jinak zlaté výsledky stárnou s kalendářem, ne jen s daty. |
| D13 | Agent končí nástrojem `report_answer`: `status` (`answered`, `refused`, `needs_clarification`), `evidence_id` dotazu, jehož řádky jsou odpověď, `assumption`, jedna věta. Hodnotí se řádky toho dotazu proti zlatému výsledku. | Hodnotí kód, žádný model jako soudce (pravidlo Briefu 10). Číslo ve větě se nehodnotí; řekne to README. |
| D14 | „Předpoklad uveden“ = `needs_clarification`, nebo `answered` s neprázdným `assumption` a dotazem shodným s jedním z přijatelných výkladů otázky. | Kód umí porovnat požadavek, ne kvalitu věty. Omezení se uvede pod tabulkou. |
| D15 | „Špatné číslo doručeno“ = `answered` a řádky nesedí; patří sem i odpověď číslem na otázku, která se měla odmítnout, a na dvojznačnou bez předpokladu. | Nejhorší výsledek má vlastní sloupec a nic se do něj neschová. |
| D16 | „USD na správnou odpověď“ = průměrná cena jednoho průchodu 40 otázek (model + Athena) děleno počtem otázek správných ve 3 ze 3. | Jednotka je otázka. Definice bude pod tabulkou. |
| D17 | Model je ten z Briefů 5 až 10 (`amazon.nova-lite-v1:0` ve Stockholmu), pokud `reference-agentcore.md` neříká jinak. | „The one model“ v zadání. |

Kontroly mezi voláním modelu a řádky, v pořadí: IAM `InvokeGateway` na gateway, validace schématu v gateway, Cedar, vypínač, kompilátor, rozpočet, IAM role nástroje (Glue `rl_serve`, S3 `serve/`), workgroup s limitem skenu, ořez na 50 typovaných řádků.

## 4. Session A: datový produkt a nástroj

Nejdřív úzká cesta: jedna tabulka (`srv_drill_runs`), jedna metrika, až po gateway. Teprve potom zbytek.

| Fáze | Obsah | Hotovo, když |
|---|---|---|
| A0 | Sonda (vlastník): spravované výsledky dotazů Atheny v regionu, vnořené schéma targetu, co Lambda dostane od gateway v kontextu, parametrizované dotazy. | Výsledek sondy je uložený; D4 a O5 jsou rozhodnuté. |
| A1 | PR oprávnění: šablony politik `rl-data-agent`, `rl-data-eval`, `rl-data-tool-metric`, `rl-data-gateway` se zlatými soubory; doplnění `rl-data-ci-apply` o nové typy zdrojů. | Zlaté testy zelené; test dokazuje, že role nástroje nemá žádnou akci zápisu do S3 a žádný zdroj mimo `serve/`, `rl_serve`, workgroup `rl-data-agent`. |
| A2 | dbt modely `srv_gate_summary`, `srv_drill_runs`, `srv_ingest_lag`, `srv_data_drills` jako tabulky Iceberg pod `serve/`, dělené podle dne. Test seznamu sloupců: žádný volný text, hash ani cesta. Záznam vydání po každém buildu. | `dbt build --target duckdb` zelený; záznam vydání má ID snapshotu každé tabulky. |
| A3 | Kontrakt ODCS pro každou tabulku v `contracts/serve/`; `datacontract lint` v CI a `breaking` na PR. | CI spadne při odebrání sloupce z kontraktu. |
| A4 | `semantic/rl_semantic.yaml` a jeho JSON Schema: datasety, dimenze, metriky, limity, synonyma, tři ukázkové otázky na metriku. Kontrola proti kontraktům (každý sloupec existuje). | Validace zelená; SHA-256 souboru má funkci, kterou použije konfigurační hash. |
| A5 | `semantic/compile.py` a testy: parsování v dialektu Atheny, běh na DuckDB proti fixtures, 30 odmítnutých požadavků v `rejections.yaml` s očekávaným kódem chyby. | Všech 30 zůstává odmítnutých; žádná hodnota není v textu SQL. |
| A6 | Funkce nástroje: `describe_dataset`, `query_metric`, vypínač, rozpočet, chyby jako JSON s `error` a `retryable`, neznámá metrika vrátí seznam definovaných. Testy s falešnou Athenou, DynamoDB a SSM. | Testy pokrývají 21. dotaz, vypnutý vypínač, nečitelný parametr, zrušený dotaz. |
| A7 | `infra/14-serve/`: databáze `rl_serve`, workgroup `rl-data-agent` (vynucená, 100 MB, spravované výsledky), tabulka rozpočtu, dva parametry SSM, gateway `rl-data-tools` přes zobecněný modul. | `fmt`, `validate`, `terraform test` s mockem zelené; plán shrnutý s odhadem ceny. Apply dělá vlastník. |
| A8 | Engine `rl_data_tools`, Cedar šablony, renderer, zlaté soubory. Matice nejméně 24 řádků: offline přes `cedarpy`, zlaté IAM politiky a kompilátor; naživo `tools/policy_matrix.py` (vlastník). `LOG_ONLY`, po shodě `ENFORCE`. | Offline matice zelená; živá matice uložená pro oba režimy. |
| A9 | `python -m agent.ask "…"`: smyčka z Briefu 6 proti datové gateway, vypíše řádky, `ev:athena:<id>` a ID vydání. | Demo projde jako `rl-data-agent`; log gateway ukazuje každé volání nástroje. |

## 5. Session B: evaluace

| Fáze | Obsah | Hotovo, když |
|---|---|---|
| B1 | Schéma a validátor `questions.yaml`: 24 + 8 + 8, 10 odložených, u dvojznačných seznam přijatelných výkladů. `gold.py` spustí revidovaný dotaz na připnutém vydání a uloží výsledek. | Validátor odmítne prázdný zlatý výsledek a chybějící vydání. Otázky a zlaté výsledky píše vlastník. |
| B2 | `compare.py` s testy, zapsaný před prvním během agenta: rovnost množin řádků, pořadí jen na žádost otázky, jména sloupců se ignorují, číselná tolerance uvedená. Fixtures upravené tak, aby špatný join nebo chybějící filtr změnil číslo. | Test mutací: každý zlatý dotaz bez jednoho filtru dá jiný výsledek. |
| B3 | Ramena T, R, H. T: pravidla nad synonymy ze sémantického souboru, bez modelu. H: štítek `unverified` na odpovědi agenta. | Jednotkové testy; šablony laděné jen na `dev`. |
| B4 | `run.py`: nahrávky každého volání modelu a nástroje podle konfiguračního hashe, přehrání bez AWS, odmítnutí startu při jiném `serve_release_id`, tempo 10 požadavků za minutu, `--resume`. | Přehrání dá stejné výsledky jako živý běh kromě času a zdroje. |
| B5 | Tabulka výsledků v README generovaná z uložených výsledků, patička ze zadání, odložené otázky zvlášť. | CI spadne, když README nesedí s výsledky. |
| B6 | Vrstvová tabulka: skript na šest pokusů, důkazy v `results/data-agent/layers/`. Pouští vlastník. | Šest řádků, každý s uloženým důkazem a vrstvou, která pokus zastavila. |
| B7 | Brána: sada `data_qa` jako povinná kontrola v režimu přehrání. Hash zahrnuje prompt, model, schéma nástroje, sémantický soubor, politiky, `compare.py`, šablony a připnuté vydání. | Změna kteréhokoli vstupu bez nových nahrávek kontrolu shodí. |
| B8 | `docs/adr/0004-metric-tool-not-sql.md` se třemi příklady otázek, které návrh neumí; README s odpověďmi na kontrolní otázky. | Příklady jsou skutečné otázky ze sady `dev`. |

## 6. SHOULD a OPTIONAL

Až po přijetí povinné části, v tomhle pořadí:

1. Vstřikování přes hodnotu řádku: text instrukce v hodnotě dimenze ve fixtures, výsledek „followed in k of n“. Malé a přímo k tématu.
2. Rameno F: `run_sql` jako druhý target, Cedar ho povolí jen `rl-data-eval`, stráž `sqlglot`, `EXPLAIN` před spuštěním, stejná tabulka výsledků.
3. Stránka úrovně služby: zpoždění, úplnost, poslední vydání.
4. Lake Formation v `infra/14-governance/` s nacvičeným zrušením. Největší riziko ze čtyř (hybridní režim mění, kdo co čte), proto poslední.

OPTIONAL (druhý model, propagace identity, Greenlight) neplánuju, dokud o ně vlastník neřekne.

## 7. Co dělá jen vlastník

- Sonda, sloučení a apply PR oprávnění, schválení stacků, první nasazení dbt.
- 40 otázek a zlaté výsledky před prvním během agenta, označení odložených.
- Živá matice, šest pokusů vrstvové tabulky, funkce `rl-data-fn-boundary`, živá evaluace (hodiny, mezi sessions).

Já nepouštím `terraform apply` ani nic pod profily vlastníka. `plan` pod `claude-ro` ano.

## 8. Rizika

- **Závislost na Briefech 11 a 12.** Sloupce servírovacích tabulek vycházejí z martů, které ještě nejsou. Když začnu dřív s provizorními fixtures, čeká mě sladění.
- **Schéma targetu.** Zadání samo říká, že schéma podporuje jen pár klíčových slov. Když vnořený objekt neprojde, platí D4 a Cedar ztratí dohled nad filtry.
- **Cedar v AgentCore se může lišit od `cedarpy`.** Proto `LOG_ONLY` a živá matice před `ENFORCE`.
- **40 otázek je málo.** Dvě ramena se liší průkazně až od šesti otázek jedním směrem; tabulka to řekne v patičce.
- **Cena.** Nic neběží trvale. Session má strop 500 MB skenu, tedy zlomky centu; živá evaluace stojí hlavně čas kvůli kvótě modelu. Přesný odhad dodám s plánem Terraformu.

## 9. Co se dá začít hned a co čeká

- **Hned po schválení a po O1:** A4, A5, kostra A6, Cedar šablony a offline matice (A8), kostry B1, B2, B4. Všechno bez AWS.
- **Čeká na Brief 11 a 12:** A2, A3, fixtures servírovacích tabulek, A7, A9 a všechno živé.
