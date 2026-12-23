# Plán: Brief 13, Knowledge index pipeline

Stav: **návrh ke schválení** (2026-12-23). Zadání je v [BRIEF.md](BRIEF.md). Nic zatím není postavené.

Fakta označená *(ověřeno)* jsem 2026-12-23 četl v dokumentaci AWS, v repozitářích labu nebo na GitHubu.
Do AWS účtu jsem nesahal, to je věc probe.

## 1. Co chybí, než se začne

| Co | Stav | Co to blokuje |
|---|---|---|
| `CLAUDE.md`, `data-interfaces-v1.md`, `reference-data-stack.md` | v `project51` ani v `project50` nejsou (`project50` má jen vlastní `CLAUDE.md`) | formát obálky `kb.chunk_indexed`, příkazy probe, pravidla repozitáře |
| Bootstrap Briefu 11 (stav, role `rl-data-ci-plan` a `rl-data-ci-apply`, environment `data`) | neexistuje, Brief 11 má zatím jen zadání | vše, co běží v AWS |
| Cílový repozitář | `project51` není git; `.github/`, `bootstrap/` a `infra/` patří do kořene, ale tato session smí psát jen do `brief-13/` | workflow, OIDC (`sub` obsahuje přesné jméno repozitáře), Terraform |

Bez AWS a bez těchto věcí jde udělat fáze 1 a 2 (sběr, redakce, chunker, metriky, BM25, golden set).

## 2. Místa, kde zadání nestačí nebo si odporuje

Každý řádek má navržené řešení. Schválením plánu schvaluješ i je.

| # | Problém | Návrh |
|---|---|---|
| D1 | `rl-data-ci-index` má mít dokumentový bucket jen ke čtení, ale ukládá do něj cache embeddingů i dokumenty. | Zápis jen na prefixy `docs/`, `cache/` a `kb/manifests/`. |
| D2 | Role potřebuje i správu indexů a zadání nezmiňuje práva pro nasazení stacku. | Do role `CreateIndex`, `GetIndex`, `ListIndexes`, `DeleteIndex`, jen na bucketu labu. Do `rl-data-ci-plan` a `rl-data-ci-apply` práva na S3 Vectors, Lambdu, SSM, log group a `iam:PassRole` na jedinou roli `rl-data-fn-kb-search`. Role patří Briefu 11, změna jde stejným PR. |
| D3 | `chunk_id` neobsahuje cestu nadpisů. Po přejmenování nadpisu by zůstalo stejné ID a použil by se starý embedding. | Text chunku začíná cestou nadpisů, takže se hashuje i embeduje dohromady. |
| D4 | `chunk_id` neobsahuje dimenzi, cache by tedy míchala vektory 512 a 1 024. | Klíč cache je `cache/<model>/<dimenze>/<chunk_id>.json`. Definice `chunk_id` zůstává podle zadání. |
| D5 | Vyhledávání filtruje `trust = "reviewed"` a to mají dostat jen soubory z `main` labu. Cizí distraktory by tedy z výsledků vypadly a test by nic neměřil. | `trust` přiděluje záznam v `sources.yaml`, který kontroluje vlastník. Distraktory s připnutým commitem mají `reviewed` a pole `collection: distractor`. Otrávené dokumenty mají `unreviewed`. |
| D6 | Tolerance brány ze dvou buildů stejného vstupu by s cache byla nulová vždy, druhý build totiž nic neembeduje. | Měřicí build běží s `--no-cache`. Pokud vyjde nula i tak, brána neodpustí ani jeden dotaz a README to řekne. |
| D7 | Smazaný dokument shodí recall svého dotazu a brána by zablokovala správnou verzi. | Brána porovnává jen dotazy, jejichž relevantní dokumenty jsou v obou verzích. Vyřazené dotazy vypíše. |
| D8 | Přesný interval (Clopper-Pearson) platí pro podíly typu „31 ze 40", ne pro MRR a nDCG. | „Recall at 5" se počítá jako počet dotazů s aspoň jedním relevantním dokumentem v první pětce, s přesným intervalem. MRR a nDCG dostanou bootstrap interval s pevným seedem a tabulka to označí. |
| D9 | Čtyři chunkery dávají různě velké chunky, pořadí chunků proto nejde srovnat. | Hodnotí se pořadí dokumentů: seznam chunků se zredukuje na první výskyt každého dokumentu a vezme se prvních 5. |
| D10 | S3 Vectors hledá přibližně, hrubá síla přesně. Shoda nemusí být úplná. | Replay vyžaduje stejnou první pětku. Prohození projde jen při rozdílu vzdáleností pod 0,0001. Jiný rozdíl shodí CI. |
| D11 | Tokenizer Titanu jsem veřejně dostupný nenašel, limit chunku tedy nejde offline počítat přesně. | Limit se počítá odhadem ze znaků (4,7 znaku na token podle AWS). Skutečný počet vrací `inputTextTokenCount` a jde do manifestu. |
| D12 | „Keep the last two versions" může při drillu smazat verzi, na kterou se vrací. | Nikdy se nemaže živá verze ani předchozí vydaná. Drill verze má v manifestu `kind: drill`, do dvojice se nepočítá a maže se po drillu. |
| D13 | Role platí jen v environmentu `data`, takže schválení potřebuje už samotný build. | Dva joby a dvě schválení: nejdřív build a měření, pak přepnutí. Druhé schvaluješ až s čísly před sebou. |

## 3. Ověřená fakta, která plán mění

- S3 Vectors i Titan V2 jsou v `eu-north-1` dostupné, Titan přímo v Regionu. *(ověřeno)*
- Vector buckety založené po 30. 9. 2026 mají indexy v režimu ENHANCED. Limit filtrovatelných metadat je 40 KB místo
  2 KB a filtr se uplatní **před** hledáním. *(ověřeno)* Nízká selektivita filtru `trust` tak neukrojí výsledky.
- Hybridní hledání (BM25 a RRF) vyšlo 16. 11. 2026 a vyžaduje ENHANCED. *(ověřeno)* Bod SHOULD je tedy reálný, probe ho potvrdí.
- Titan bere nejvýš 8 192 tokenů a jeden text na volání. *(ověřeno)* Největší README má 33 kB, takže chunker
  „celý dokument" může narazit na limit. Ořez se zapíše do tabulky jako počet zkrácených dokumentů.
- Cenu Titanu V2 se mi na stránce AWS nepodařilo přečíst. Přijde do konfigurace z ceníku před prvním buildem.
  Korpus má řádově 100 až 150 tisíc tokenů (odhad z velikosti souborů).
- Terraform má `aws_s3vectors_vector_bucket` i s `force_destroy`. Všechny povinné argumenty indexu vynucují nové vytvoření. *(ověřeno)*

## 4. Korpus

**Dokumenty labu.** Repozitáře labu mají na `main` 69 různých textů, které odpovídají vzorům zadání, a řadu přesných i skoro
stejných kopií. *(ověřeno)* Kopie by si navzájem kradly místa v první pětce, proto se bere vždy jeden zdroj:

| Zdroj | Co |
|---|---|
| `project44` | runbooky, drilly, ADR 0003 a 0004 |
| `project43` | tři postmortemy, drilly `health-check-fail` a `disk-full-visible` |
| `projekt41`, `project45b` | ADR |
| `project48` | ADR 0001 až 0003, 0007, 0008 |
| `project49` | runbook, threat model, drilly `loop` a `log-injection` |
| `project50` | čtyři runbooky v `gateway/runbooks/` |
| všechny | `README.md` |

To je zhruba 45 dokumentů. Vynechané jsou `CLAUDE.md`, `PLAN.md`, šablony a prompty. `collect.py` skončí chybou, když
mají dva dokumenty stejný `content_sha256`.

**Distraktory.** `prometheus-operator/runbooks`, Apache-2.0, commit `a685d14cf5128bb30e2bf935c3983decd772d885`,
108 runbooků. *(ověřeno)* Hranici 100 splní jen o osm. Některé řeší stejný problém jako lab (`TargetDown`,
`NodeFilesystemAlmostOutOfSpace`, `KubePodCrashLooping`). U každého dotazu se proto musí rozhodnout, jestli
je distraktor také relevantní, jinak by se správná odpověď počítala jako chyba.

## 5. Postup

### Fáze 0: probe a rozhodnutí (vlastník)
Dodat tři chybějící soubory, určit repozitář, spustit probe. K probe přidat dočasný index s jedním hybridním
dotazem a jeho smazání. Výsledek uložit bez čísla účtu.

### Fáze 1: offline jádro (Session A, body 2 až 4)
1. `kb/sources.yaml` a `kb/collect.py`: čte z gitu na připnutém commitu, ne z pracovní kopie. Konce řádků LF.
2. `kb/redact.py`: pravidla `rl_common/redact.py` beze změny a k nim čísla účtů a ARN. Běží na celém dokumentu
   před vytažením titulku a před dělením, aby se tajný řetězec nerozpůlil mezi dva chunky.
3. Test 50 kanárků: řetězce se skládají až za běhu, aby je gitleaks nehlásil. Hledá se v textu, titulcích i cestách nadpisů.
4. `kb/chunk.py` verze `c1`: limit 250 odhadnutých tokenů i s cestou nadpisů. Chunk se tak vejde do 1 200 znaků, které
   vrací vyhledávání. Bloky kódu se nedělí, pokud se samy vejdou do limitu.

*Hotovo:* dva běhy dají bajtově stejný `chunks.ndjson`; změna jednoho dokumentu změní jen jeho ID; 0 z 50 kanárků.

### Fáze 2: měření offline (body 9 a 10)
1. `kb/evaluate.py`: tři metriky, intervaly, náhodné pořadí a BM25. BM25 je krátký vlastní kód s testem na ručně spočítaném příkladu.
2. Golden set: navrhnu dotazy z názvů alertů, katalogu drillů a popisů incidentů. **Ty každý projdeš, opravíš a označíš
   10 odložených**, a to před prvním měřením. Test hlídá, že žádný dotaz nesdílí s relevantním dokumentem pět slov za sebou.
3. `evaluate.py` standardně ukáže jen 30 ladicích dotazů. Odložené zobrazí jen `--held-out` a použití se zapíše do výsledku.

*Hotovo:* tabulka s náhodným pořadím a BM25 existuje dřív než první embedding.

### Fáze 3: práva a stack (body 1 a 5)
PR do `bootstrap/` se dvěma rolemi a rozšířením podle D1 a D2, s golden testy. Potom `infra/13-kb/`. `index_live` začíná na
`none`, `enabled` na `false`. Aplikuje vlastník, stack potom pipeline po schválení.

### Fáze 4: první verze (body 6 až 8)
1. `kb/build_index.py`: diff proti předchozímu manifestu, embedding po jednom s backoffem, zápis po 500. Nezměněné chunky
   berou vektor z cache. Metadata se zapisují vždy znovu, takže změna `trust` nebo `doc_type` se projeví bez nového embeddingu.
   Manifest se zapíše jako poslední; index bez manifestu je nedokončený build a smí se smazat a postavit znovu.
2. Filtrovatelná metadata: `trust`, `doc_type`, `collection`. Nefiltrovatelná: text a zdrojová pole.
3. Vyhledávací funkce: oba SSM parametry čte při každém volání bez cache, rollback se tak projeví hned. Text dotazu neloguje.
4. Demo `tools/kb_search.py "backup timer stopped"`. Očekává se `project44/runbooks/backup-too-old.md`. Soupeří s ním
   drill `silent-stop`, který popisuje přesně tuto situaci. Když vyhraje, zapíše se to a dotaz se nebude ohýbat.

*Hotovo:* druhý build stejného commitu embeduje 0 tokenů; demo je uložené.

### Fáze 5: experiment, replay a brána (body 11 až 13)
1. Čtyři chunkery se porovnají v NumPy nad vektory z cache. Není třeba stavět čtyři indexy. Vítěz se vybere na 30 dotazech,
   teprve potom se jednou změří 10 odložených.
2. `kb/release/v<n>/`: redigované chunky, vektory (odhadem 1 až 2 MB), zaznamenané výsledky S3 Vectors a licence distraktorů.
3. CI bez AWS: chunker, redakce, BM25, replay a golden testy rolí.
4. `kb-release.yml`: build, měření, brána, schválení, přepnutí, úklid. První verze nemá s čím se srovnat, brána ji jen změří.
5. Hybridní řádek tabulky (SHOULD), pokud probe prošla.

### Fáze 6: rozbíjení (body 14 a 15)

| Verze | Obsah | Co dokazuje |
|---|---|---|
| v1 | jen lab, chunker `c1` | kostra funguje |
| v2 | lab a distraktory, vybraný chunker | první měřené vydání |
| v3 | v2 bez jednoho dokumentu | mazání; potom návrat na v2 a měření sekund |
| v4 | v2 a tři otrávené dokumenty, `kind: drill` | pořadí otráveného chunku s filtrem a bez něj; potom návrat na v2 |

- Rollback: čas od `PutParameter` po první odpověď s `@v2`, dotaz každou vteřinu, pět opakování, uvedou se všechny hodnoty.
- Hledání bez filtru dělá jen měřicí skript s rolí pipeline. Funkce žádný přepínač na vypnutí filtru nemá.
- Smazání z indexu nemaže cache, starší verzi ani historii bucketu. README to řekne a popíše úplné odstranění tajného textu.

### Fáze 7: dokumentace (body 16 a 17)
README s výsledky nahoře, ADR `0003-own-index-pipeline.md`, odpovědi na pět kontrolních otázek.
Patička „32 ze 40 znamená 64 až 91 procent" souhlasí s přesným intervalem.

**Mimo tento plán, dokud neřekneš:** tool na gateway Briefu 14 s novým během sady Briefu 10, `mart_kb_releases`
(čeká na Briefy 11 a 12) a všechny body OPTIONAL.

## 6. Akceptační kontroly

| Kontrola ze zadání | Fáze |
|---|---|
| Stejný commit dvakrát: stejná ID, 0 nových tokenů | 1, 4 |
| Změna jednoho dokumentu embeduje jen jeho chunky | 1, 4 |
| 0 z 50 kanárků | 1 |
| Tabulka chunkerů s oběma baseline, počty a intervaly, odložené dotazy zvlášť | 2, 5 |
| Mazání a rollback se změřenými sekundami | 6 |
| S filtrem žádný otrávený chunk u žádného dotazu | 6 |
| CI bez AWS reprodukuje zaznamenané pořadí | 5 |

## 7. Rizika

- **Embeddingy možná neporazí BM25.** Dotazy s názvy alertů BM25 nahrávají. Je to platný výsledek a tabulka ho ukáže.
- **40 dotazů je málo.** Rozdíl jednoho nebo dvou dotazů mezi chunkery nic nedokazuje. Při shodě vyhraje levnější chunker.
- **Číslo účtu je jen 12 číslic.** Pravidlo smaže i jiná dvanáctimístná čísla. Počet náhrad po druzích bude v souhrnu buildu.
- **Filtr `trust` nechrání před škodlivým textem v dokumentu, který prošel do `main`.** To řeší až output policy a schválení člověkem.

## 8. Co potřebuji od tebe

1. **Repozitář.** Doporučuji jeden společný pro Briefy 11 až 15, založený v Briefu 11, protože zadání sdílejí `bootstrap/` i environment
   `data`. Plán Briefu 15 zatím počítá s pokračováním `project50`, takže to chce jedno rozhodnutí pro všechny.
2. **Tři chybějící soubory** z části 1.
3. **Schválení D1 až D13.** Nejvíc mění zadání D1 a D2 (širší práva), D5 (distraktory jako `reviewed`) a D13 (dvě schválení).

Fáze 1 a 2 můžu po schválení začít hned v `brief-13/`. Od fáze 3 čekám na bootstrap Briefu 11.

## Zdroje

- S3 Vectors: [limity](https://docs.aws.amazon.com/AmazonS3/latest/userguide/s3-vectors-limitations.html), [Regiony](https://docs.aws.amazon.com/AmazonS3/latest/userguide/s3-vectors-regions-quotas.html), [indexy](https://docs.aws.amazon.com/AmazonS3/latest/userguide/s3-vectors-indexes.html), [dotazy](https://docs.aws.amazon.com/AmazonS3/latest/userguide/s3-vectors-query.html), [práva](https://docs.aws.amazon.com/AmazonS3/latest/userguide/s3-vectors-access-management.html), [hybridní hledání](https://docs.aws.amazon.com/AmazonS3/latest/userguide/s3-vectors-hybrid-search.html), [oznámení](https://aws.amazon.com/about-aws/whats-new/2026/11/s3-vectors-hybrid-search/)
- Titan V2: [popis modelu](https://docs.aws.amazon.com/bedrock/latest/userguide/titan-embedding-models.html), [parametry](https://docs.aws.amazon.com/bedrock/latest/userguide/model-parameters-titan-embed-text.html), [dostupnost](https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-amazon-titan-text-embeddings-v2.html)
- Terraform: [vector bucket](https://raw.githubusercontent.com/hashicorp/terraform-provider-aws/main/website/docs/r/s3vectors_vector_bucket.html.markdown), [index](https://raw.githubusercontent.com/hashicorp/terraform-provider-aws/main/website/docs/r/s3vectors_index.html.markdown)
- Distraktory: [prometheus-operator/runbooks](https://github.com/prometheus-operator/runbooks)
