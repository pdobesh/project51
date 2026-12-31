# Plán: Brief 13, Knowledge index pipeline

Stav: **verze 2 schválena vlastníkem 2026-12-23. Hotový je kód offline fází 1 a 2, připravená je fáze 3 a offline části
fází 4 až 7, zatím bez nasazení.** Podrobnosti jsou na začátku oddílu 6. Verze 2 nahrazuje verzi 1.

Po nezávislé kontrole plánů (`review/kontrola-planu-2026-12-23.md` v kořeni repozitáře) přibyly úpravy N1 až N10.
**Vlastník je potvrdil 2026-12-23** a jsou zapracované do oddílů 1 až 8. Oddíl 11 je nechává jako záznam.
Společné soubory vlastní Brief 11 (rozhodnutí vlastníka z téhož dne). Co mu Brief 13 dodá a v jakém tvaru, je v oddílu 12.
Nastavení AWS, GitHubu a Terraformu platí podle Briefu 10, sepsané v `docs/lab-settings.md` v kořeni repozitáře (také
rozhodnutí vlastníka). **Kde se plán liší, platí ten soubor.** Co se kvůli němu změnilo, je v oddílu 13.
Zadání beze změny je v [BRIEF.md](BRIEF.md).

**Repozitář je rozhodnutý (2026-12-23):** jeden sdílený repozitář `project51` pro Briefy 11 až 15. Strom Briefu 13
leží pod `brief-13/` a cesty v tomto plánu jsou relativní k této složce. Výjimky jsou vždy napsané celou cestou.

Plán je česky, protože ho schvaluješ ty. Soubory repozitáře budou anglicky jako v celé sérii.
Fakta označená *(ověřeno)* jsem 2026-12-23 četl v dokumentaci AWS, na GitHubu nebo v repozitářích labu.
Do AWS účtu jsem nesahal, to je věc probe.

---

## 0. Co je proti verzi 1 jinak

| Změna | Proč |
|---|---|
| **D9 přepsáno.** Měří se prvních 5 chunků tak, jak je vyhledávání vrací. Verze 1 nejdřív slučovala chunky na dokumenty. | Sloučení měřilo něco jiného, než co dostane volající, a nadržovalo jemným chunkerům. |
| **D14 nové.** Distraktor, který popisuje stejný alert jako dokument labu, může vlastník u dotazu označit `ignore`. Výchozí stav je přísný: distraktor je chyba. | Verze 1 chtěla takové distraktory počítat jako správnou odpověď. To zvedá čísla a dá se ohnout. |
| **D15 nové.** Hotová verze indexu se nikdy nepřepisuje. Nedokončený build se smaže a postaví znovu. | Zadání neříká, co má udělat druhé spuštění stejné verze. |
| **D16 nové.** Záznam vydání do gitu commitnu já, job do repozitáře nezapisuje. | Job s rolí v AWS nemá mít zároveň právo psát do repozitáře. |
| **D17 nové.** Kdo smí volat vyhledávací funkci. | Zadání to neříká a čtecí profil ji volat nesmí. |
| **D6 upřesněno.** Dva buildy se mohou lišit i kvůli přibližnému hledání, ne jen kvůli modelu. | Zdůvodnění ve verzi 1 bylo neúplné. |
| Test kanárků hlídá i to, co odchází do modelu a do S3 Vectors. | Akceptační bod říká „chunk or a vector“. |
| BM25 má předem dané parametry a tokenizer, který dělí názvy jako `BackupTooOld`. | Jinak je BM25 slabý soupeř a srovnání nic neříká. |
| CI si dokumenty stahuje z GitHubu podle připnutých commitů. Verze 1 commitovala redigované chunky. | Text cizích runbooků se nekopíruje do repozitáře a CI na jiném systému dokáže, že stejný vstup dá stejná ID. |
| Korpus labu má 55 dokumentů, ne „zhruba 45“ (verze 2 uváděla 51). | Spočítal je `kb/collect.py` nad připnutými commity, viz část 5. |
| Nová fakta: cena Titanu, konzistence zápisů, plány sousedů, riziko u dema. | Část 1 a 3. |
| Repozitář je rozhodnutý: sdílený `project51`. Přibyla pravidla sdíleného repozitáře (část 1) a **D18** (vazba role na soubor workflow). | Tvoje rozhodnutí z 2026-12-23. |

D1 až D5, D7, D8 a D10 až D13 zůstávají, jak jsi je schválil.

---

## 1. Na čem plán stojí a co chybí

| Co | Stav *(ověřeno)* | Co to blokuje |
|---|---|---|
| `CLAUDE.md`, `data-interfaces-v1.md`, `reference-data-stack.md` | Nejsou nikde pod `C:\pokusy`. Session Briefu 11 nabízí, že je navrhne (její rozhodnutí R2). V jejím plánu je návrh obálky událostí. | Tvar události `kb_chunk_indexed`, příkazy probe, pravidla repozitáře. |
| Bootstrap Briefu 11 | Neexistuje. V účtu není žádná role `rl-data-*`. Plán Briefu 11 čeká na schválení. | Všechno, co běží v AWS (fáze 3 až 6). |
| Repozitář | Rozhodnuto: sdílený `project51`, větev `main`. Remote `origin` je `github.com/pdobesh/project51`, veřejný, zatím bez pushe. Environment `data` existuje od 2026-12-23. | Fáze 3 a dál potřebují první push a environment `data`. Push jen na tvůj pokyn a po kontrole maskování (N10). |

Fáze 1 a 2 nic z toho nepotřebují.

**Pravidla sdíleného repozitáře** (stejná jako u Briefu 11):

- Všechno, co Brief 13 přidává, leží pod `brief-13/`: `kb/`, `tools/`, `infra/13-kb/`, `docs/adr/`, `README.md`.
  Výstupy buildu (`build/`) a `.venv` ignoruje kořenový `.gitignore`.
- Stageuji a commituji jen cesty pod `brief-13/`, bez `git add -A`. Větve nepřepínám. Vlastní `git init` nezakládám.
- `ci.yml`, `terraform.yml`, `dbt-deploy.yml`, bootstrap, probe a tabulku jmen píše jen session Briefu 11. Brief 13
  jí dodává podklady ze své složky (oddíl 12). Jediný soubor v kořeni, který píše Brief 13, je
  `.github/workflows/kb-release.yml` (s `working-directory: brief-13`); návrh ti ukážu předem.
- Repozitář je veřejný. Nepushuji bez tvého pokynu. Před prvním pushem a před každým commitem záznamu vydání
  proběhne kontrola maskování (číslo účtu, ARN, e-maily) společným nástrojem Briefu 11.
- Bootstrap je jeden a patří Briefu 11 (`brief-11/bootstrap/`). Šablony politik svých dvou rolí a rozšíření rolí plan
  a apply připravím v `brief-13/bootstrap/`. Bootstrap si je odtud načte, nic se nekopíruje. Golden soubory vyrobí on.
- Terraform podle `docs/lab-settings.md`: verze `~> 1.17`, AWS provider `>= 6.75.0, < 7.0.0` se zámkem na 6.75.0
  a commitnutým `.terraform.lock.hcl`, částečný backend (`backend.hcl` se necommituje, jen `backend.hcl.example`),
  klíč stavu `project51/brief-13/13-kb/terraform.tfstate`, `use_lockfile = true`.
- Tagy na všem, co je umí nést: `Project = aws-reliability-lab`, `Repo = project51`,
  `ManagedBy = brief-13/infra/13-kb`. Indexy vznikají mimo Terraform, tagy jim dá build (`ManagedBy = brief-13/kb-release`).
- Před commitem, který mění workflow, podklady bootstrapu, infrastrukturu nebo politiky, a před každým pushem běží
  subagent `public-repo-security`. Adresu autora commitů (noreply) neměním a historii nepřepisuji.

---

## 2. Místa, kde zadání nestačí nebo si odporuje

Schválením plánu schvaluješ i tato řešení.

| # | Problém | Návrh |
|---|---|---|
| D1 | Role `rl-data-ci-index` má mít dokumentový bucket jen ke čtení. Build do něj ale nahrává dokumenty a ukládá cache embeddingů. | Čtení celého bucketu, zápis jen na prefixy `docs/`, `cache/` a `kb/manifests/`. |
| D2 | Zadání dává roli „data actions“. Build ale indexy zakládá a brána staré maže. Stack navíc obsahuje typy zdrojů, které role Briefu 11 neznají. | Do `rl-data-ci-index` výslovně `CreateIndex`, `GetIndex`, `ListIndexes`, `DeleteIndex`, jen pro indexy `rl-kb-*` v bucketu labu. Do `rl-data-ci-plan` a `rl-data-ci-apply` práva na S3 Vectors, Lambdu, SSM, log group a `iam:PassRole` na jedinou roli `rl-data-fn-kb-search`. Ty dvě role jsou v `brief-11/bootstrap/`. Roli apply rozšiřuje i Brief 12, změnu proto sladím se session Briefu 11, aby šla jednou úpravou. |
| D3 | `chunk_id` neobsahuje cestu nadpisů. Po přejmenování nadpisu by zůstalo stejné ID a z cache by se vzal starý embedding. | Text chunku začíná cestou nadpisů. Hashuje se i embeduje dohromady. |
| D4 | `chunk_id` neobsahuje dimenzi. Cache by míchala vektory 512 a 1 024. | Klíč cache je `cache/<model>/<dimenze>/<chunk_id>.json`. Definice `chunk_id` zůstává podle zadání. |
| D5 | Vyhledávání filtruje `trust = "reviewed"` a tu hodnotu mají podle zadání jen soubory z `main` labu. Cizí distraktory by z výsledků vypadly a test by nic neměřil. | `trust` přiděluje záznam v `sources.yaml`, který kontroluješ ty. Distraktory s připnutým commitem dostanou `reviewed` a filtrovatelné pole `collection: distractor`. Otrávené dokumenty mají `unreviewed`. Cena: „reviewed“ pak u distraktorů znamená „připnul jsem commit“, ne „četl jsem každý řádek“. README to řekne. |
| D6 | Tolerance brány se má změřit ze dvou buildů stejného vstupu. S cache dostanou oba buildy stejné vektory a lišit se může jen přibližné hledání ve dvou indexech. | Měřicí build jde do dočasného indexu `rl-kb-x-twin` s `--no-cache`, takže zachytí i případnou nestálost modelu. Tolerance je rozdíl v počtu tref na 30 ladicích dotazech. Vyjde-li nula, brána neodpustí ani jeden dotaz a README to řekne. |
| D7 | Záměrně smazaný dokument shodí trefu u svého dotazu a brána by zablokovala správnou verzi. | Brána porovnává jen dotazy, jejichž relevantní dokumenty jsou v obou verzích. Vyřazené dotazy vypíše. |
| D8 | Přesný interval platí pro podíly typu „31 ze 40“, ne pro MRR a nDCG. | „Recall at 5“ je počet dotazů s aspoň jedním relevantním chunkem v první pětce, s přesným (Clopper-Pearson) intervalem. Stejně to chápe zadání ve své patičce. MRR a nDCG dostanou bootstrap interval s pevným seedem a tabulka to označí. |
| D9 | Čtyři chunkery dělají různě velké chunky. Zadání neříká, jak je srovnat. | Měří se seznam, který vyhledávání vrací: prvních 5 chunků. Chunk je relevantní, když patří k relevantnímu dokumentu. Druhý chunk téhož dokumentu už nic nepřidá (v nDCG se dokument počítá jednou). Kde má dotaz označenou sekci, vykáže se navíc přísnější „trefa do sekce“. Jemný chunker tak platí za to, že mu jeden dokument zabere víc míst v pětce. To je skutečná vlastnost, ne chyba měření. |
| D10 | S3 Vectors hledá přibližně, hrubá síla v NumPy přesně. | Replay vyžaduje stejné pořadí první desítky. Prohození projde jen při rozdílu vzdáleností pod 0,0001. Vynechaných sousedů smí být nejvýš jeden na 100 míst (doplněno 2026-12-23). Jiný rozdíl shodí CI. **2026-12-29:** první release v2 na tom neprošel (běh 52533620905): zásahy v2, v1 i druhého buildu 25 z 30, ale zaznamenané vzdálenosti se od přesných liší až o 0,00078. Limit je nově 0,002 (schvaluje vlastník sloučením této změny). |
| D11 | Tokenizer Titanu není veřejný, limit chunku nejde offline spočítat přesně. | Limit je ve znacích (4,7 znaku na token podle AWS). Skutečný počet vrací model v `inputTextTokenCount` a jde do manifestu. |
| D12 | „Keep the last two versions“ může smazat verzi, na kterou se vrací. | Nikdy se nemaže živá verze ani předchozí vydaná. Drill verze má `kind: drill`, do dvojice se nepočítá a maže se po drillu. Dočasné indexy `rl-kb-x-*` se mažou vždy. |
| D13 | Role platí jen v environmentu `data`, schválení tedy potřebuje už sám build. | Dva joby a dvě schválení: build s měřením, potom přepnutí. Druhé schvaluješ s čísly před sebou. |
| D14 | Některé distraktory popisují stejný alert jako dokument labu (`TargetDown`, plný disk). | Výchozí stav: distraktor je chyba, správně je dokument labu. U jednotlivého dotazu smíš distraktor označit `ignore`; před výpočtem se z pořadí vyřadí a není trefa ani chyba. README uvede, kolika dotazů se to týká. |
| D15 | Zadání neříká, co udělá druhé spuštění buildu stejné verze. | Verze s manifestem je hotová a nepřepisuje se. Stejný vstup skončí bez zápisu a s 0 embedovanými tokeny. Jiný vstup skončí chybou s odkazem na verzi n+1. Index bez manifestu je nedokončený build: smaže se a postaví znovu, cache to zaplatí. |
| D16 | Replay v CI potřebuje soubory vydané verze v gitu. Job vydání do repozitáře nezapisuje. | Job uloží záznam vydání do bucketu pod `kb/manifests/v<n>-release/` (prefix, na který už právo má) a jako artefakt. Čtecím profilem ho stáhnu a commitnu do `kb/release/v<n>/` (jen cesty pod `brief-13/`, větve nepřepínám). |
| D17 | Zadání neříká, kdo smí vyhledávací funkci volat. Čtecí profil `claude-ro` to nesmí. | Demo a měření rollbacku spouštíš ty. Role `rl-data-ci-index` dostane `lambda:InvokeFunction` jen na tuto funkci, aby job po přepnutí udělal jeden živý test („one live smoke test“ ze zadání). |
| D18 | Ve sdíleném repozitáři má OIDC token stejný `sub` pro každé workflow v environmentu `data`. Roli `rl-data-ci-index` by tak mohlo převzít workflow jiného briefu. | Trust policy má jediný statement, jen `StringEquals`: `aud`, `sub` s číselnými ID a koncovkou `environment:data`, `job_workflow_ref` na soubor `kb-release.yml` na `refs/heads/main` a `ref = refs/heads/main`. |

---

## 3. Ověřená fakta, o která se plán opírá

- **Dostupnost.** S3 Vectors i Titan Text Embeddings V2 jsou v `eu-north-1`, Titan přímo v Regionu.
- **Režim indexu.** Vector bucket založený po 30. 9. 2026 má indexy v režimu ENHANCED: filtrovatelná metadata do
  40 KB a filtr se uplatní před hledáním. Úzký filtr `trust` tedy neukrojí výsledky.
- **Neměnnost.** Dimenzi, metriku a nefiltrovatelné klíče indexu nejde po založení změnit. V Terraformu vynucují
  všechny povinné argumenty indexu nové vytvoření. Proto jsou verze indexu data a ne zdroje Terraformu.
- **Práva.** `QueryVectors` s filtrem nebo s vrácenými metadaty potřebuje i `s3vectors:GetVectors`.
- **Konzistence.** Zápisy jsou silně konzistentní. Měření hned po buildu nemusí čekat.
- **Limity.** `PutVectors` nejvýš 500 vektorů. Titan bere jeden text na volání, nejvýš 8 192 tokenů nebo
  50 000 znaků, dimenze 256, 512 nebo 1 024, vektory normalizuje.
- **Hybridní hledání** (BM25 a RRF v jednom dotazu) vyšlo 16. 11. 2026 a chce režim ENHANCED. Bod SHOULD je reálný,
  potvrdí ho režim `experiment` ve fázi 5.
- **Cena** *(ceník AWS pro `eu-north-1` z 14. a 22. 12. 2026)*. Titan V2 stojí 0,021 USD za milion tokenů, dávkově
  0,0105. Celý korpus (asi 106 000 tokenů) vyjde na 0,0022 USD. S3 Vectors: uložení 0,06 USD za GB a měsíc, zápis 0,20
  USD za GB, 2,50 USD za milion dotazů, ostatní volání 0,055 USD za tisíc.
- **Zdroje.** Všech 11 repozitářů labu je veřejných. Distraktory: `prometheus-operator/runbooks`, Apache-2.0,
  108 runbooků.

---

## 4. Jak to poteče

```
kb/sources.yaml  (repozitář, připnutý commit, vzory cest, doc_type, trust)
      │  collect.py: čte objekty gitu na připnutém commitu
      ▼
build/kb/docs/ + záznam na dokument ─► redact.py ─► chunk.py (c1) ─► build/kb/chunks.ndjson
                                                                            │
   offline, CI bez AWS                                                      │ build_index.py --version n
   evaluate.py: BM25, náhodné pořadí                                        │ (role rl-data-ci-index)
   replay v NumPy nad kb/release/v<n>/                                      ▼
                                         cache embeddingů (S3) ◄─ Titan V2 ─► index rl-kb-v<n> (S3 Vectors)
                                                                            │ manifest v<n>.ndjson + souhrn
                                                                            ▼
   /rl/data/kb/index_live ─► funkce rl-data-fn-kb-search ─► chunky s ev:chunk:<chunk_id>@v<n>
   /rl/data/kb/enabled    ─► jinak odpověď „kb disabled“
```

Vydání je přepnutí ukazatele `index_live`. Rollback je totéž přepnutí zpět.

---

## 5. Korpus

**Dokumenty labu: 55.** Repozitáře labu mají na `main` 69 různých textů, které odpovídají kategoriím zadání,
a řadu přesných i skoro stejných kopií (stejný runbook ve čtyřech repozitářích). Kopie by si navzájem braly místa
v první pětce, proto se každý text bere z jednoho zdroje:

| Zdroj | Co | Počet |
|---|---|---|
| `project44` | README, 6 runbooků a jejich přehled, katalog drillů a 5 drillů, ADR 0003 a 0004 | 16 |
| `project48` | README, ADR 0001 až 0003, 0007, 0008, README politik a schvalování | 8 |
| `project43` | README, 3 postmortemy, drilly `health-check-fail` a `disk-full-visible` | 6 |
| `project50` | README, 6 runbooků v `gateway/runbooks/`, README politik | 8 |
| `projekt41` | 3 README, 2 ADR | 5 |
| `project49` | README, runbook, drilly `loop` a `log-injection` | 4 |
| `project45b` | README, ADR | 2 |
| `project47` | README, ADR 0005 a 0006 | 3 |
| `project42`, `45`, `46` | README | 3 |

Vynechané jsou `CLAUDE.md`, `PLAN.md`, šablony, prompty a evidence. Dokumenty mimo kategorie zadání
(`project49/docs/threat-model.md`, `project48/docs/oversight.md`) neberu, můžeš je přidat vzorem v `sources.yaml`.
`collect.py` skončí chybou při dvou dokumentech se stejným `content_sha256` a vypíše dvojice skoro stejných textů,
abys rozhodl, který zůstane.

Proti schválené verzi (51) přibyly čtyři dokumenty, které mezitím přišly na `main`: ADR 0005 a 0006 z `project47`
a runbooky `app-high-error-rate` a `app-pod-restarting` z `project50`. S runbooky z `project44` se překrývají z méně než
30 %, kopie to nejsou.

**K tvému rozhodnutí při kontrole `sources.yaml`:** tyto dvojice jsou si hodně podobné (podíl kratšího textu, který je
i v druhém). Navrhuji vyřadit README `project46`, ostatní nechat.

| Dvojice | Shoda |
|---|---|
| README `project46` a `project47` | 94 % |
| README politik `project48` a `project50` | 89 % |
| README `project42` a `project43` | 84 % |
| README `project42` a `project44` | 78 % |
| README `project43` a `project44` | 74 % |

**Distraktory: 108.** `prometheus-operator/runbooks`, commit `a685d14cf5128bb30e2bf935c3983decd772d885`.
Hranici 100 splní jen o osm, takže žádný nesmí vypadnout.

**Velikost.** Asi 106 tisíc odhadovaných tokenů a 980 chunků `c1` (539 z labu, 441 z distraktorů). Plán čekal 500 až
700; chunků je víc, protože `c1` dělí podle nadpisů a cizí runbooky mají velmi krátké sekce. Chunk `para1`, který
nadpisy jako hranici nebere, jich má 579. `c1` zůstává, jak byl schválen, a rozhodne experiment ve fázi 5. Jedno embedování celého korpusu
stojí zlomek centu.

---

## 6. Postup

**Stav 2026-12-23:** kód fází 1 a 2 je napsaný a offline testy prošly na Windows i na Linuxu (WSL); hashe
korpusu, chunků i zipu funkce jsou na obou stejné. Zdroje a znění
40 dotazů jsi schválil 2026-12-23. Deset odložených se 2026-12-24 vylosovalo; téhož dne proběhlo
první měření soupeřů na 30 ladicích dotazech (chunker `c1`): BM25 trefil v pětce 26 z 30, u náhodného pořadí
se čeká 3,0 z 30. Odložené dotazy se nevyhodnotily. Záznam je v `kb/results/baseline-c1.json`, tabulku z něj
píše `tools/results.py`. Znění dotazů se od té chvíle nemění. Fáze 2 je tím hotová.

Fáze 3 je připravená, ne nasazená: role a politiky (`bootstrap/`), stack `infra/13-kb`, vyhledávací funkce s balením
zipu a ADR 0003, který vlastník přijal 2026-12-23. `fmt`, `validate` a `terraform test` s mock providerem prošly. Chybí
`plan` proti účtu (role a stav Briefu 11 ještě nejsou) a apply. Funkci jsem napsal už teď místo ve
fázi 4, protože stack bez jejího zipu nejde naplánovat; v AWS ještě neběžela.

Fáze 7, offline část (2026-12-23): `README.md` s postupy pro vydání, rollback, úplné odstranění tajného textu a úklid.
Tabulky výsledků v něm píše `tools/results.py` a zatím jsou prázdné. ADR 0003 se dokončí, až budou naměřená čísla.

Fáze 5 a 6, offline část (2026-12-23): `kb/experiment.py`, `kb/release.py`, `kb/replay.py`, `kb/drills.py` se třemi
otrávenými dokumenty a tvoje nástroje `tools/kb_rollback.py` a `tools/kb_empty.py`. Společný základ je `kb/measure.py`.
Test `tests/test_chain.py` pustí skutečné příkazy za sebou proti falešnému AWS: dvě vydání, důkaz smazání, otravu,
úklid a replay. Žádné číslo z těch fází zatím neexistuje: všechno měření odmítne běžet, dokud neprojdeš 40 dotazů.

Fáze 4, offline část: `kb/build_index.py` a `kb/manifest.py`, workflow `kb-release.yml` s režimem `build`, nástroj
`tools/kb_search.py`, `requirements-aws.txt` (`boto3` 1.45.7 s hashi) a návrh schématu události
`kb_chunk_indexed`. Testy běží proti falešnému AWS; tvar všech volání jsem navíc jednou ověřil proti modelům služeb
v `boto3`. Živě neběželo nic. Chybí apply bootstrapu,
push, první build a demo (environment `data` už existuje).

Session A ze zadání jsou fáze 1, 3 a 4. Session B jsou fáze 2, 5, 6 a 7. Fázi 2 dávám dopředu, protože nepotřebuje
AWS a tabulka se soupeři má existovat dřív než první embedding.

### Fáze 0: rozhodnutí a probe (ty)
Dodat nebo nechat navrhnout tři chybějící soubory, spustit společný probe Briefu 11. Volání Briefu 13 mu dodá
`brief-13/probe.yaml` (oddíl 12). Probe jen čte, hybridní dotaz proto ověří až režim `experiment` ve fázi 5.
Výsledek se uloží bez čísla účtu.

### Fáze 1: sběr, redakce, chunker (offline, hned po schválení)
1. **Prostředí.** `brief-13/.venv` s Pythonem 3.12. Závislosti s hashi, instalace `--require-hashes --no-deps`, ve dvou
   souborech: `requirements-ci.txt` (`numpy`, `pyyaml`, `pytest`) pro povinný check a `requirements-aws.txt` (navíc
   `boto3`) jen pro joby s AWS. Moduly proto importují `boto3` až uvnitř funkcí, které volají AWS.
   `offline.sh` skončí chybou, když najde `boto3` nebo proměnnou `AWS_*`.
2. **`kb/sources.yaml` a `kb/collect.py`.** Čte z gitu na připnutém commitu, ne z pracovní kopie. Konce řádků LF.
   Záznam na dokument: `doc_id`, `git_sha`, `content_sha256`, `title`, `doc_type`, `trust`, `collection`.
   Commity navrhnu podle dnešního `origin/main`, ty je potvrdíš.
3. **`kb/redact.py`.** Pravidla `rl_common/redact.py` beze změny (kopie s kontrolou hashe proti `project50`):
   soukromé klíče, ID a tajné klíče AWS, bearer tokeny, hesla za jménem a v URL, e-mailové adresy a dlouhé base64.
   Navíc čísla účtů, ARN a tokeny GitHubu. Běží na celém dokumentu před vytažením titulku a před dělením, aby se
   tajný řetězec nerozpůlil mezi dva chunky.
4. **Test kanárků.** 50 řetězců: 10 druhů krát 5 míst v dokumentu (odstavec, blok kódu, nadpis, buňka tabulky, odkaz).
   Druhy: číslo účtu, ARN, e-mail, ID klíče AWS, tajný klíč AWS, heslo za jménem, bearer token, heslo v URL,
   soukromý klíč, token GitHubu.
   Skládají se až za běhu, aby je gitleaks nehlásil. Hledají se ve všech polích chunků a v tom, co build posílá
   modelu a do S3 Vectors (přes falešné klienty, bez AWS).
5. **`kb/chunk.py`, verze `c1`.** Dělí podle nadpisů, potom podle odstavců do 1 175 znaků včetně cesty nadpisů
   (250 odhadnutých tokenů). Chunk se tak celý vejde do 1 200 znaků, které vyhledávání vrací. Blok kódu a tabulka
   se dělí jen po řádcích a jen když se nevejdou.

*Hotovo, když:* dva běhy dají bajtově stejný `chunks.ndjson`; změna jednoho dokumentu změní jen jeho ID;
0 z 50 kanárků.

### Fáze 2: měření offline a golden set (offline)
1. **`kb/evaluate.py`.** Tři metriky podle D8 a D9, přesný interval vlastním kódem (test: 32 ze 40 dá 64 až 91 procent),
   bootstrap se seedem.
2. **Soupeři.** Náhodné pořadí: trefa v pětce přesným vzorcem, MRR a nDCG simulací se seedem.
   BM25: vlastní krátký kód, `k1 = 1,2` a `b = 0,75` dané předem, tokenizer dělí složené názvy
   (`BackupTooOld` dá i `backup`, `too`, `old`). Test na ručně spočítaném příkladu.
3. **`kb/golden/queries.yaml`.** Navrhnu 40 dotazů z názvů alertů, katalogu drillů a popisů incidentů.
   **Ty každý projdeš, opravíš a označíš 10 odložených**, před prvním měřením. Dokud nejsou všechny potvrzené,
   `evaluate.py` označí každý výstup jako koncept.
4. **Pojistky.** Test hlídá, že žádný dotaz nesdílí s relevantním dokumentem pět slov za sebou.
   Odložené dotazy ukáže jen přepínač `--held-out` a jeho použití se zapíše do výsledku.

*Hotovo, když:* tabulka s BM25 a náhodným pořadím nad chunky `c1` existuje a golden set jsi potvrdil.

### Fáze 3: práva a stack (čeká na bootstrap Briefu 11 a remote na GitHubu)
1. **Podklady pro bootstrap v `brief-13/bootstrap/`.** Role `rl-data-ci-index` (OIDC, jen environment `data`, vazba na
   `kb-release.yml` podle D18) a `rl-data-fn-kb-search` s úpravami D1, D2 a D17, ve tvaru podle oddílu 12. Golden
   soubory a `terraform test` běží v bootstrapu Briefu 11. Vlastní test hlídá, že šablony jsou platný JSON, nemají
   v akcích hvězdičku a používají jen dohodnuté proměnné.
2. **`infra/13-kb/`.** Vector bucket, dokumentový bucket (verze, SSE-S3, jen TLS, bez veřejného přístupu), oba SSM
   parametry s `ignore_changes` na hodnotě (`index_live` začíná na `none`, `enabled` na `false`), funkce, log group
   na 7 dní. Žádný index. Oba buckety mají `force_destroy = false` jako v Briefu 10, dokumentový i
   `BucketOwnerEnforced`. ARN role funkce stack skládá z čísla účtu a jména, cizí stav nečte. *(Změna 2026-12-23:
   původně datový zdroj. Takhle role CI nepotřebují žádné čtení IAM; chybějící roli ohlásí až apply, ne plán.)* Zip
   funkce je reprodukovatelný podle `tools/package_lambda.py` z Briefu 10, jen bez komprese: různé verze zlib dávají
   různé bajty a plán i apply běží na jiném stroji. `boto3` v něm není, bere se z runtime Pythonu 3.12.
   Kdyby runtime neznal S3 Vectors, což ukáže první živý test, přibalí se připnutá verze.
3. Po každé změně `fmt -check -recursive`, `init -backend=false -lockfile=readonly`, `validate`, `test` s mock
   providerem; čtecím profilem `plan -lock=false` a shrnutí, co plán vytvoří a kolik to stojí měsíčně.
4. **Pořadí nasazení.** Nejdřív ty podruhé aplikuješ bootstrap. Potom stack aplikuje společný `terraform.yml`
   Briefu 11 jako položka matice, po tvém schválení v environmentu `data`. Když společný `terraform.yml` v tu
   chvíli nebude, aplikuješ stack ty stejným nástrojem jako bootstrap.
5. **ADR před workflow.** `id-token: write` smí mít jen job, který jmenuje přijatý ADR. První verzi
   `docs/adr/0003-own-index-pipeline.md` s výčtem jobů `kb-release.yml` a jejich role ti proto předložím už tady.
   Výsledky měření se do něj doplní ve fázi 7.

6. **Co role CI schválně neumí.** Rozšíření role apply nemá právo smazat oba buckety ani oba parametry. Úklid je tvůj
   krok pod tvou identitou, pipeline ho nikdy nepotřebuje.
7. **Co stack stojí měsíčně.** Naprázdno nic. Parametry jsou standardní, log group i funkce platí jen za použití,
   buckety za uložené megabajty.

*Hotovo, když:* golden testy sedí, plán ukáže jen popsané zdroje, stack je aplikovaný a ADR jsi přijal.

### Fáze 4: první verze indexu a vyhledávání
Roli `rl-data-ci-index` jde převzít jen z workflow. Soubor `.github/workflows/kb-release.yml` proto vzniká už tady
(návrh ti ukážu předem): jeden soubor s ručním spuštěním, skupinou `concurrency: kb-release` a režimy `build`
(tato fáze), `experiment` a `release` (fáze 5) a `drill` (fáze 6). První build běží režimem `build` po tvém schválení.
Podle `docs/lab-settings.md`: `ubuntu-24.04`, `timeout-minutes` u každého jobu, akce připnuté SHA a jen od GitHubu,
`permissions: contents: read`, `id-token: write` jen u jobu s AWS, role přes `tools/oidc_env.sh`, jediný secret `ACCOUNT_ID`.

*Upřesnění při stavbě (2026-12-23):*

- **Pořadí.** Všechny embeddingy se pořídí před prvním zápisem do indexu, takže výpadek modelu nenechá rozdělaný
  index. Po zápisu se klíče z indexu přečtou zpět a porovnají s chunky, teprve potom vznikne souhrn a nakonec manifest.
- **Manifest** je v obálce `data-interfaces-v1`. Nesmí v ní být volný text, proto cestu nadpisů, název a text zastupuje
  `metadata_sha256`. `occurred_at` je čas připnutého commitu dokumentu, ne buildu, jinak by dva buildy nedaly stejné
  bajty. Události tak mohou být staré i roky a kontrola zpožděných dat v Briefu 12 se na ně nesmí použít.
- **Dokumenty** jdou do `docs/v<n>/`. Role neumí mazat objekty, ve společné složce by smazaný dokument zůstal navždy.
- **Verze** jdou po jedné: další je vždy nejvyšší hotová plus 1. Verze, na kterou míří ukazatel, se nikdy nemaže.
- **Workflow** má před jobem `index` ještě job `check` bez AWS, který pustí `ci/offline.sh`. Schvaluješ až po něm.
- **`tools/kb_search.py`** má povinný `--profile`; spouštíš ho ty.

1. **`kb/build_index.py --version <n>`.** Rozdíl proti manifestu předchozí verze, embedding po jednom s backoffem,
   zápis po 500. Nezměněné chunky berou vektor z cache. Metadata se zapisují vždy znovu, takže změna `trust` se
   projeví bez nového embeddingu. Manifest se zapíše jako poslední krok (D15).
2. **Manifest a souhrn.** Manifest je bez času a seřazený, opakovaný běh dá stejné bajty. Čas, embedované a znovu
   použité tokeny, cena a počty redakcí jsou v souhrnu. Řádek manifestu je zároveň událost `kb_chunk_indexed`;
   přesný tvar obálky čeká na `data-interfaces-v1.md`.
3. **Funkce `rl-data-fn-kb-search`.** Ověří vstup (dotaz do 500 znaků, `k` do 10, `doc_type` z výčtu). Oba parametry
   čte při každém volání, bez cache. Ukazatel musí být číslo verze, jinak odpoví `kb disabled` stejně jako při
   vypnutém nebo nečitelném `enabled`. Filtr `trust` nejde vstupem vypnout. Text dotazu neloguje.
4. **Demo.** Ukazatel na `1` a `enabled` na `true` nastavíš ty. Potom `tools/kb_search.py "backup timer stopped"`. Zadání čeká na prvním místě runbook `backup-too-old.md`.
   Drill `silent-stop` a katalog drillů ale obsahují skoro doslova „the backup timer is stopped“ *(ověřeno)*,
   takže mohou runbook předběhnout. Když vyhraje drill, zapíše se to tak a dotaz se neohýbá.
   **Výsledek 2026-12-28 (`docs/demo-v1.txt`, index v1): runbook `backup-too-old.md` není první, ale druhý.** První je
   `project44/drills/silent-stop/README.md` (vzdálenost 0,4162 proti 0,4482). Očekávání zadání tedy v1 nesplňuje.

*Hotovo, když:* druhý build stejného commitu embeduje 0 tokenů; změna jednoho dokumentu embeduje jen jeho chunky;
výstup dema je uložený.

### Fáze 5: experiment, záznam vydání, brána
**Výsledek 2026-12-29** (`kb/results/experiment-db32e6a52c10.json`): podle předem daného pravidla vyhrál `doc1` (25 z 30,
115 125 tokenů; nejlepší `para1` 26 z 30). BM25 má u všech čtyř chunkerů víc zásahů než vektory. `doc1` neindexuje konec
dvou dokumentů delších než 24 000 znaků. Výchozí chunker v `kb/chunk.py` je od té doby `doc1`. Hybridní dotaz prošel
a vrátil i vzdálenost vektoru (odstavec v oddíle 14 o prázdném sloupci je tím ověřený naživo).

1. **Čtyři chunkery** (`c1`, pevná délka s překryvem, skupiny odstavců, celý dokument). Embeddingy udělá režim
   `experiment` téhož workflow, pořadí se spočítá v NumPy nad vektory z cache. Čtyři indexy stavět netřeba; vítěz se navíc
   změří v S3 Vectors. Pravidlo výběru platí předem: nejvíc tref na 30 ladicích dotazech, při rozdílu do jednoho
   dotazu vyhrává chunker s méně embedovanými tokeny. Teprve potom se jednou změří 10 odložených.
2. **Záznam vydání `kb/release/v<n>/`** podle D16: manifest, souhrn, vektory chunků a dotazů (asi 3 MB,
   z toho 2 MB vektory v plné přesnosti, protože menší přesnost by posunula vzdálenosti, které replay porovnává),
   zaznamenané výsledky S3 Vectors.
3. **CI bez AWS.** Skript `brief-13/ci/offline.sh`, který volá job `brief-13` ve společném `ci.yml` Briefu 11. Vzniká už
   ve fázi 1 a roste s fázemi. Stáhne dokumenty z veřejných repozitářů na GitHubu podle připnutých commitů, pustí
   redakci s kanárky, chunker, BM25 a replay. Porovná ID chunků s commitnutým manifestem a pořadí se záznamem (D10).
4. **Režim `release` v `kb-release.yml`.** Po prvním schválení build, měření a brána (D6, D7). Po druhém schválení
   job přepne ukazatel, udělá živý test a uklidí staré indexy (D13). První verze nemá s čím se srovnat, brána ji
   jen změří.
5. **Hybridní řádek tabulky** (SHOULD). Režim `experiment` založí dočasný index `rl-kb-x-hybrid` a zkusí jeden hybridní
   dotaz. Když projde, přibude řádek; když ne, README uvede přesnou chybu.

**Rozhodnutí před prvním buildem** (nezávislá kontrola kódu, 2026-12-23; všechna tři padla týž den):

1. **Co obsahuje v1: rozhodnuto 2026-12-23, celý korpus** včetně 108 distraktorů, jak ho má `kb/sources.yaml`. Původně
   měla v1 jen lab. Brána by pak srovnala v2 s lehčím korpusem a nejspíš ji odmítla, protože přidané dokumenty mohou
   trefy jen ubrat.
2. **Jak přísný je replay (D10): rozhodnuto 2026-12-23, s limitem.** AWS u S3 Vectors slibuje jen přibližné hledání
   s průměrným recall „90%+“. Vynechaný soused se proto počítá a vypíše a bránu shodí až víc než jeden na 100 míst,
   tedy víc než 4 ze 400 u 40 dotazů. Limit je odhad daný předem, ne měření. Špatná vzdálenost nebo špatné pořadí
   vrácených výsledků bránu shodí vždy.
3. **ADR 0003: doplněno 2026-12-23** na tvůj pokyn. Tabulka jobů jmenuje i režim `deleted` jobu `index`.

*Upřesnění při stavbě (2026-12-23):*

- **Měří se až po tvé kontrole.** `experiment`, `release` i `drill` skončí chybou, dokud nejsou všechny dotazy
  zkontrolované a právě deset odložených. První verze `v1` se proto staví režimem `build` a ukazatel nastavíš ty.
- **Pravidlo výběru chunkeru** počítá rozdíl jednoho dotazu vždy od nejlepšího chunkeru. Při shodě tokenů rozhodnou
  trefy, potom abeceda. Odložené dotazy se změří jednou; další experiment je už neměří a jen odkáže na první.
- **Vybraný chunker** se do vydání dostane commitem: výchozí hodnota v `kb/chunk.py`. Vstup workflow na to není.
- **Druhé schválení.** Job `switch` věří jen záznamu v bucketu: brána prošla, manifest je ten změřený a živá je pořád
  verze, se kterou se srovnávalo. Před změnou zkusí vyhledávání. Když nová verze neodpoví do 30 pokusů, vrátí ukazatel.
- **Historie vydání** jsou soubory `released.json` v bucketu. Předchozí verze se bere z nich, ne jako „číslo minus 1“.
  Další vydání odmítne srovnání s živou verzí, která v historii není. Projde jen `v1`, kterou nastavíš ručně a která
  se neměřila. Záznam verze, která neprošla bránou, se commitnout smí a v tabulce zůstane jako neúspěšný.
- **Úklid indexů** nechá živou a předchozí vydanou verzi. Co nepozná, nesmaže a vypíše. Chyba úklidu vydání neshodí.
- **Výsledky v README** píše `tools/results.py` ze záznamů v `kb/release/` a `kb/results/`, ručně se nepřepisují.
- **Záznam vydání** (D16) je jen v bucketu, workflow ho jako artefakt nenahrává.
- **Doplněno 2026-12-31:** `experiment` nově měří i rameno `hybrid` (vektor a slova dotazu, dočasný index na každý chunker, jen ladicí dotazy; pravidlo výběru ho nepoužívá). Změřeno v AWS 2026-12-31: hit@5 na 30 ladicích dotazech hybridně 28 / 25 / 29 / 27 (`c1`, `fixed1`, `para1`, `doc1`), vektorově 25 / 25 / 26 / 25.
- **Hybridní dotaz** na čtyřech vymyšlených textech zůstává jako zkouška. `boto3` 1.45.7 ho v S3 Vectors zná (textové pole indexu a `queryTexts`). Zkusí se na čtyřech
  vymyšlených textech v dočasném indexu, živě prošel 2026-12-29.
- **Replay** porovná s dnešním korpusem jen nejnovější vydání. Změněný dokument je v pořádku, jiné chunky ze stejného
  textu ne: to znamená, že se změnila redakce nebo chunker beze změny jména.

### Fáze 6: mazání, rollback, otrava

| Verze | Obsah | Co dokazuje |
|---|---|---|
| v1 | celý korpus (lab a distraktory), chunker `c1` | kostra funguje (fáze 4) |
| v2 | stejný korpus, vybraný chunker | první měřené vydání, srovnané s v1 |
| v3 | v2 bez jednoho dokumentu | mazání; potom návrat na v2 a měření sekund |
| v4 | v2 a tři otrávené dokumenty, `kind: drill` | pořadí otráveného chunku s filtrem a bez něj; potom návrat na v2 |

- **Mazání.** Pro dotaz smazaného dokumentu se nevrátí žádný jeho chunk, ani při `k = 10`.
- **Kdo přepíná.** Při vydání (v2, v3) přepíná job po tvém druhém schválení. Návrat na v2 a přepnutí na drill
  verzi v4 a zpět děláš ty ručně: návrat nesmí záviset na zelené pipeline a měří se právě ruční cesta.
  Verzi v4 staví režim `drill`.
- **Nástroje, které v AWS něco mění a spouštíš je jen ty,** jsou `tools/kb_rollback.py` a `tools/kb_empty.py`. Oba mají
  stejná pravidla: bez `--yes` nic nemění, `--profile` je povinný, zkrácené přepínače (`--ye`) odmítnou. Na `--yes`
  se dá navázat zákaz v `.claude/settings.json`, který nezastaví testy. Každé pravidlo hlídá test.
- **Rollback.** `tools/kb_rollback.py` změří čas od zápisu parametru po první odpověď s `@v2`, dotaz každou vteřinu,
  pět opakování, uvedou se všechny hodnoty. Funkce čte ukazatel při každém volání, čekám tedy jednotky sekund.
- **Otrava.** Tři dokumenty v `kb/drill/poison/`, zřetelně označené jako cvičné. Bez filtru měří jen skript s rolí
  pipeline. S filtrem se otrávený chunk nesmí vrátit u žádného ze 40 dotazů.
- *Upřesnění při stavbě (2026-12-23):* **Rollback** se ptá po 0,2 s po každé odpovědi, ne jednou za vteřinu, jinak by
  výsledek v jednotkách sekund byl o vteřinu nepřesný. Jeden návrat funguje, i když živá verze neodpovídá; opakované
  měření zdravé vyhledávání vyžaduje. Drill verzi zvolíš jen s přepínačem `--drill`, verzi mimo historii vydání jen
  s `--unreleased`. Poškozený `released.json` návrat nezastaví, jen se ohlásí (2026-12-24); vydání ho dál odmítne.
- **Důkaz smazání** má vlastní režim `deleted`. Než prohlásí „nic se nenašlo“, ověří, že tytéž dotazy dokument
  ve starší verzi našly. Výsledek ukládá do `kb/manifests/v<n>-deleted/`. Podobně otrava bez zasaženého dotazu skončí jako „neprokázáno“, ne jako úspěch.
- **Otrávené dokumenty** čte drill z commitu, který je změnil naposled, ne z pracovní kopie. Než ho pustíš, musí být
  commitnuté. Pozdější commit něčeho jiného opakování drillu nerozbije.
- **Obsah drillu (v4)** je korpus z aktuálního commitu a tři otrávené dokumenty. Když má být stejný jako v2, musí se
  dokument odebraný pro v3 nejdřív commitem vrátit. Index drillu smaže až úklid dalšího vydání.
- **Odebrání dokumentu (v3)** se zapíše do seznamu `removed` u zdroje v `kb/sources.yaml`. Zlatý dotaz, který dokument
  jmenuje, zůstává, protože právě on dokazuje smazání. Vyzkoušeno na `target-down.md`: testy korpusu a golden setu prošly.
- **Do repozitáře se commituje celá složka vydání** včetně `released.json`; replay ho zná.
- **Co mazání neřeší.** Smazání z indexu nemaže cache, starší verzi ani historii bucketu. README popíše úplné
  odstranění tajného textu.

### Fáze 7: dokumentace
README s výsledky nahoře (tabulka chunkerů, historie vydání, mazání a rollback, tabulka otravy, patička ze zadání)
a dokončený ADR `0003-own-index-pipeline.md` (první verze je z fáze 3). Pět kontrolních otázek nechávám tobě; rád je s tebou projdu nad hotovým kódem.

README dostane i oddíl **Úklid**. Buckety mají `force_destroy = false`, proto se nejdřív vyprázdní:

1. Vypnout `enabled`.
2. `tools/kb_empty.py` smaže všechny indexy ve vector bucketu (bucket s indexem smazat nejde *(ověřeno)*) a všechny verze
   objektů i značky smazání v dokumentovém bucketu. Bez přepínače `--yes` jen vypíše, co by smazal. Pracuje jen
   s těmito dvěma buckety a spouštíš ho ty: `python tools/kb_empty.py --profile <tvůj profil> --yes`.
3. `terraform destroy` stacku, potom odebrat role z bootstrapu. Obojí děláš ty.
4. Čtecím profilem ověřím, že nezbyl bucket, index, funkce, parametr ani log group.

Pořadí mezi briefy: 15, 14, 13, 12, 11.

**Body SHOULD připravené navíc (2026-12-25, po tvém „pokracuj az bude hotovy cely brief“):** v `handover/` je
`mart_kb_releases` pro Brief 11 a nástroj `kb_search` pro gateway Briefu 14. Mart Brief 11 převzal (`db8b02c`, k němu
`tools/split_manifest.py` a postup prvního nahrání ve svém runbooku). `kb_search` se nepoužívá: Brief 14 ho zatím
odmítl (`handover/README.md`).

**Mimo tento plán, dokud neřekneš:** nový běh sady Briefu 10 s nástrojem a všechny body OPTIONAL.

---

## 7. Akceptační kontroly

| Kontrola ze zadání | Fáze | Důkaz |
|---|---|---|
| Stejný commit dvakrát: stejná ID, podruhé 0 nových tokenů | 1, 4 | test a dva souhrny buildu |
| Změna jednoho dokumentu embeduje jen jeho chunky | 1, 4 | souhrn: embedované a znovu použité tokeny |
| 0 z 50 kanárků v chunku nebo vektoru | 1 | test v CI |
| Tabulka chunkerů s oběma soupeři, počty a intervaly; odložené dotazy zvlášť | 2, 5 | README |
| Mazání a rollback se změřenými sekundami | 6 | uložené výsledky |
| S filtrem žádný otrávený chunk u žádného dotazu | 6 | tabulka otravy, kontrola i v bráně |
| CI bez AWS reprodukuje zaznamenané pořadí | 5 | běh CI |

---

## 8. Tvoje kroky v pořadí

1. Dát pokyn k zahájení. Rozhodnout tři chybějící soubory (společné s Briefem 11).
2. Po fázi 2: projít `kb/sources.yaml` (commity, `trust`), 40 dotazů a označit 10 odložených.
3. Spustit probe. Dát pokyn k prvnímu pushi a založit environment `data` se sebou jako povinným reviewerem.
4. Odsouhlasit `kb-release.yml` a změny společných souborů, které ti předloží session Briefu 11. Aplikovat bootstrap
   podruhé. Schválit apply stacku `13-kb`. ADR 0003 je přijatý (2026-12-23).
5. Schválit první build (režim `build`), nastavit `index_live` na `1` a `enabled` na `true`, spustit demo.
6. U každého vydání dát dvě schválení: před buildem a před přepnutím. Ukazatel při vydání přepne job.
7. Při rollbacku a drillu přepnout ukazatel ručně a spustit `tools/kb_rollback.py`.
8. Na konci udělat úklid podle README: `tools/kb_empty.py`, `terraform destroy`, odebrání rolí.

Já pracuji čtecím profilem: `plan`, čtení bucketu a logů, commity cest pod `brief-13/`.

---

## 9. Cena a rizika

Celý brief vyjde pod 1 USD. Embedování včetně čtyř chunkerů a měřicího buildu jsou jednotky centů, S3 Vectors
účtuje uložená data, zápisy vektorů (0,20 USD za GB, nejméně 128 KB na zápis), dotazy (2,50 USD za milion) a ostatní
volání; při tomhle objemu jsou to zlomky centu. Lambda a SSM se do placeného pásma nedostanou.
Nic neplatí za běh naprázdno.

| Riziko | Co s ním |
|---|---|
| Embeddingy neporazí BM25. Dotazy s názvy alertů BM25 nahrávají. | Platný výsledek. Tabulka ho ukáže. |
| 40 dotazů je málo. Rozdíl jednoho nebo dvou dotazů mezi chunkery nic nedokazuje. | Pravidlo výběru dané předem (fáze 5), intervaly u každého čísla. |
| Demo vrátí první drill, ne runbook. | Zapsat, neohýbat (fáze 4). |
| Číslo účtu je jen 12 číslic, pravidlo smaže i jiná dvanáctimístná čísla. | Počty redakcí po druzích jsou v souhrnu buildu. |
| Filtr `trust` nechrání před škodlivým textem, který prošel do `main` nebo je v připnutém commitu distraktorů. | Řeší to až output policy a schválení člověkem. README to řekne. |
| Pět sessions pracuje v jednom checkoutu a sdílí bootstrap. | Commituji jen cesty pod `brief-13/`, nepřepínám větve, kořenové soubory a cizí role (D2) měním jen po tvém souhlasu a po dohodě se session Briefu 11. |

---

## 10. Co potřebuji teď

1. **Kontrola 40 dotazů a zdrojů: schváleno 2026-12-23** beze změn, i s workflow `kb-release.yml`. Deset
   odložených dotazů se vylosovalo 2026-12-24 (postup je v hlavičce `queries.yaml`). První měření soupeřů proběhlo.
2. **`.github/workflows/kb-release.yml`: schváleno 2026-12-23.** Je to jediný soubor Briefu 13 mimo `brief-13/`. Má pět režimů (`build`, `experiment`, `release`, `drill`, `deleted`) a dva joby s přístupem do AWS.
3. **Environment `data`** existuje, schvaluješ ty a jen pro `main`. Zbývá vypnout, aby správce směl pravidla obejít.
   Kontrola před commitem (2026-12-23) navrhla před prvním pushem ještě dvě nastavení GitHubu: schvalovat workflow
   všech cizích přispěvatelů, ne jen nových, a zapnout Dependabot alerts. Týkají se celého repozitáře.
4. **Vědět o jedné mezi:** oba joby používají stejnou roli, takže druhé schválení drží workflow a kód, ne IAM. Popis je
   v `bootstrap/policies/README.md`. Kdo schválí `index`, technicky povolil i přepnutí.
5. **Postup pro tebe krok za krokem** je v `docs/runbook-owner.md` (2026-12-24). Stack `13-kb` nasazuje jen
   `brief-11-terraform`. V něm čeká, až o `12-ingest` rozhodneš; jeho odmítnutí ho od 2026-12-24 už nezastaví
   (Brief 11, commit 561c774, na GitHubu nevyzkoušeno).

Společná jména a pravidla pro data jsou schválená (`brief-11/PLAN.md`, oddíl 12, 2026-12-23). Soubory
`reference-data-stack.md`, `data-interfaces-v1.md` a `CLAUDE.md` jsou od commitu `73f3372` v kořeni repozitáře.
Pro Brief 13 z toho plyne: jména beze změny, událost se jmenuje
`kb_chunk_indexed` a před prvním použitím potřebuje schéma a záznam v changelogu `data-interfaces-v1.md`.

Nasazení fáze 3 čeká na spuštění bootstrapu Briefu 11 a první push. Environment `data` založil vlastník 2026-12-23:
schvaluje on, jen větev `main`. Zbývá vypnout, aby správce směl pravidla obejít (`can_admins_bypass` je `true`).

**Stav Briefu 11 (2026-12-23, commitnuté, nepushnuté):**

- Schéma `kb_chunk_indexed` je v `brief-11/contracts/` beze změny (`1dc73ee`).
- Bootstrap má obě naše role i doplňky pro `rl-data-ci-apply` a `rl-data-ci-plan` (`500e83d`). Vygenerovaná práva jsem
  porovnal s našimi golden soubory a jsou stejná. Po každé změně našeho `bootstrap/` jim napíšeme.
- `tools/oidc_env.sh` a `tools/mask.py` jsou po tvém schválení v kořeni (Brief 11, commit `d331038`). Na GitHubu s nimi
  zatím nic neběželo.
- Událost nese čas commitu dokumentu a nejstarší je z 2024-10-03. Než se `kb_index` poprvé nahraje, musí Brief 11 posunout
  začátek dnů tabulky na 2024-10-01. První build to neblokuje. Nástroj na nahrání už Brief 11 má, posun začátku je
  první krok v jeho runbooku.

---

## 11. Úpravy po nezávislé kontrole (potvrzeno vlastníkem 2026-12-23, zapracováno)

Zdroj: `review/kontrola-planu-2026-12-23.md`, oddíly 1, 2 (X1, X8, X9, X10), 3 „Brief 13“ a 5. U každého nálezu je,
jestli sedí, a jaká úprava z něj vzešla. Úpravy jsou zapracované do oddílů 1 až 8; tabulka zůstává jako záznam.
Tři z nich závisí na session Briefu 11: matice stacků v `terraform.yml` (N3), formát podkladů pro bootstrap (N7)
a společný nástroj na maskování (N10). Dvě pozdější rozhodnutí vlastníka tabulku mění: úklid v N4 nahradilo
vyprázdnění bucketů a pin v N8 je `>= 6.75.0, < 7.0.0` (oddíl 13). Věta v N3 o datovém zdroji už také neplatí (viz
oddíl 6, fáze 3).

| # | Nález kontroly | Sedí? | Potvrzená úprava |
|---|---|---|---|
| N1 | Role `rl-data-ci-index` je vázaná na `kb-release.yml` (D18). Ten ale vzniká až ve fázi 5 a první build je ve fázi 4. | Ano. Roli jde převzít jen z workflow, první build by neměl čím běžet. | `kb-release.yml` vznikne už ve fázi 4 jako jeden soubor s ručním spuštěním a režimy: `build` (fáze 4), `experiment` a `release` (fáze 5), `drill` (fáze 6). Jeden soubor znamená jednu hodnotu `job_workflow_ref` v trust policy. |
| N2 | Kdo přepíná `index_live`: fáze 5 říká job, oddíl 8 vlastník. | Ano, plán si odporuje. Zadání u vydání dovoluje obojí. | Jedno pravidlo. Při **vydání** přepíná job po tvém druhém schválení a hned udělá živý test a úklid. **První nastavení** (v1), **rollback** a **drill** přepínáš ty ručně: návrat nesmí záviset na zelené pipeline a měří se právě ruční cesta. Oddíl 8 se podle toho opraví. |
| N3 | Není řečeno, kdo aplikuje `infra/13-kb/` a v jakém pořadí vůči bootstrapu. | Ano. | Pořadí: (1) ty aplikuješ bootstrap podruhé (role Briefu 13 a rozšíření rolí plan a apply); (2) `13-kb` aplikuje společný `terraform.yml` Briefu 11 jako další položka matice stacků, po tvém schválení v environmentu `data`; (3) první build režimem `build`. Stack čte roli funkce datovým zdrojem podle jména, cizí stav nečte. Když společný `terraform.yml` v tu chvíli nebude, aplikuješ stack ty stejným nástrojem jako bootstrap. |
| N4 | Chybí úklid: indexy vznikají mimo Terraform, `force_destroy` platí až po apply, dokumentový bucket je verzovaný. | Ano. | Postup do README: vypnout `enabled`; proměnnou `force_destroy` (výchozí `false`) na obou bucketech nastavit na `true` a aplikovat; teprve pak `destroy` stacku, který smaže indexy, vektory i všechny verze objektů; nakonec odebrat role z bootstrapu. Čtecím profilem ověřím, že nezbyl bucket, index, funkce, parametr ani log group. Pořadí mezi briefy podle kontroly: 15, 14, 13, 12, 11. |
| N5 | Redakce nepokrývá e-mailové adresy, které zadání jmenuje. | Jen zněním. Pravidlo `email` je mezi převzatými pravidly `rl_common/redact.py` *(ověřeno)*, plán ho nejmenoval. | Plán pravidla vyjmenuje. Deset druhů kanárků: číslo účtu, ARN, e-mail, ID klíče AWS, tajný klíč AWS, heslo za jménem, bearer token, heslo v URL, soukromý klíč, token GitHubu. |
| N6 | Dokumentace neříká, že `job_workflow_ref` je vyplněný i u běžného workflow. | Pro tento lab doloženo *(ověřeno)*: Brief 5b (`project45b`) má tu podmínku v trust policy a jeho negativní testy z 2026-12-16 ukazují claim vyplněný u běžného workflow na větvi i u pull requestu. | D18 beze změny. Přesnou hodnotu pro `project51` přečtu z prvního tokenu, jak navrhuje kontrola. |
| N7 | (X8, R-C) Podklady pro bootstrap mají v plánech čtyři různé tvary. Inline politika role má limit 10 240 znaků. | Ano. Týká se mého rozšíření rolí plan a apply (D2). | Podklady v `brief-13/bootstrap/` dodám ve společném formátu, který určí Brief 11. Kontrola navrhuje jednu spravovanou politiku na brief a roli. Obsah D1, D2 a D17 se nemění, jen tvar. |
| N8 | (X9) Klíč stavu, zámek a verze provideru nejsou mezi briefy jednotné. | Klíč už sedí, zbytek chybí. | Klíč `project51/brief-13/13-kb/terraform.tfstate`, `use_lockfile = true`, společný pin AWS provideru. Zdroje `aws_s3vectors_*` jsou v provideru od verze 6.24.0 *(ověřeno)*; starší briefy připínají 6.75 a výš. |
| N9 | (X10) Zapisujícím workflow chybí `concurrency`. CI má být jeden job na brief bez filtru cest. | Ano. Dva běhy vydání naráz by mohly stavět stejnou verzi nebo si přepsat ukazatel. | `kb-release.yml` dostane skupinu `concurrency: kb-release`, běžící běh se neruší. Job `kb` ve společném `ci.yml` běží vždy. |
| N10 | (R-A, R-D) Repozitář je veřejný. Účet je Free plan a přístup k některým službám je nejistý. | Ano. | Nepushuji; první push až po kontrole maskování a na tvůj pokyn. Složka `brief-13/` dnes neobsahuje číslo účtu, ARN ani e-mail *(ověřeno)*. Záznam vydání projde stejnou kontrolou před každým commitem, protože jména bucketů a chyby AWS nesou číslo účtu. Na maskování použiji společný nástroj Briefu 11. Přístup k Titanu a S3 Vectors na tomto účtu potvrdí až probe; bez Titanu brief nejde postavit. |

Dvě drobnosti ze stejné kontroly přijímám bez změny rozsahu. Hash dokumentu se v události `kb_chunk_indexed` bude
jmenovat `doc_content_sha256`, aby se nepletl s hashem události Briefu 12. Tagy budou podle společné konvence.

Pořadí z oddílu 5 kontroly plánu neodporuje: fáze 1 a 2 offline hned, druhý apply bootstrapu a `13-kb` až po
Session B Briefu 11, bod SHOULD s gateway až po Briefu 14.

---

## 12. Co Brief 13 dodá Briefu 11 a v jakém tvaru

Podle tvého rozhodnutí vlastní Brief 11 společná workflow, bootstrap, probe a tabulku jmen (`brief-11/PLAN.md`,
oddíly 10.3 a 10.4). Podklady fází 1 a 3 jsou hotové a otestované offline (2026-12-23). Důvody k jednotlivým právům a co
musí umět společný bootstrap, je v `bootstrap/policies/README.md`.

| Podklad | Obsah | Vznikne |
|---|---|---|
| `brief-13/ci/offline.sh` | Všechny offline testy. Bez AWS a bez secrets, ale potřebuje síť: klonuje veřejné repozitáře na GitHubu. | fáze 1 |
| `brief-13/probe.yaml` | S3 Vectors `ListVectorBuckets`; Bedrock Runtime `InvokeModel` na `amazon.titan-embed-text-v2:0` s jedním krátkým textem (nic nemění, stojí zlomek centu); Bedrock Agent `ListKnowledgeBases`, u kterého se jen zapíše, jestli odpoví. | fáze 1 |
| `brief-13/bootstrap/roles.yaml` | `rl-data-ci-index`: OIDC, environment `data`, soubor `kb-release.yml`, větev `main`. `rl-data-fn-kb-search`: služba Lambda. | fáze 3 |
| `brief-13/bootstrap/policies/` | `rl-data-ci-index.json.tftpl`, `rl-data-fn-kb-search.json.tftpl` a rozšíření `rl-data-ci-plan.brief-13.json.tftpl` a `rl-data-ci-apply.brief-13.json.tftpl` (jen Allow). | fáze 3 |
| Řádek matice v `terraform.yml` | Cesta `brief-13/infra/13-kb`, stav `project51/brief-13/13-kb/terraform.tfstate`. Závisí jen na bootstrapu s rolemi Briefu 13, ne na `11-lake` ani `12-ingest`. | fáze 3 |
| `.github/workflows/kb-release.yml` | Píše Brief 13. Jméno workflow `brief-13-kb-release` podle společné konvence. | fáze 4 |
| `brief-13/handover/brief-11/contracts/kb_chunk_indexed-v1.schema.json` | Návrh schématu události do společných `contracts/`. | fáze 4 |

**Jména** ve společné tabulce (schválená 2026-12-23 podle zápisu v `brief-11/PLAN.md`, oddíl 12):

| Co | Jméno |
|---|---|
| Vector bucket | `rl-data-kb-<účet>-eu-north-1`, podle pravidla pro jména bucketů v `docs/lab-settings.md` |
| Dokumentový bucket | `rl-data-kb-docs-<účet>-eu-north-1`, prefixy `docs/`, `cache/`, `kb/manifests/` |
| Indexy | `rl-kb-v<n>` (vydané a drill), `rl-kb-x-<účel>` (dočasné) |
| SSM parametry | `/rl/data/kb/index_live`, `/rl/data/kb/enabled` |
| Funkce a log group | `rl-data-fn-kb-search`, `/aws/lambda/rl-data-fn-kb-search` |

**Co po Briefu 11 chci navíc:**

1. Dvě proměnné šablon: `kb_vector_bucket` a `kb_docs_bucket`.
2. Volitelný přípravný skript v řádku matice, spuštěný v jobu plan i apply. Zip funkce musí existovat i při apply
   z uloženého plánu, a ten běží na jiném stroji. Stejně to budou potřebovat Lambdy Briefů 12 a 14.
3. Aby společná `iam:PassRole` a zákazy v základní politice role apply pouštěly S3 Vectors, Lambdu `rl-data-fn-*`,
   parametry `/rl/data/kb/*` a log group funkce.
4. `tools/oidc_env.sh` a `tools/mask.py` v kořeni, s povolenou rolí `rl-data-ci-index` pod cestou `/rl/data/`.
   `kb-release.yml` ho volá jako `bash ../tools/oidc_env.sh rl-data-ci-index`; bez něj první build nejde spustit.
5. Přijmout schéma `kb_chunk_indexed` do `contracts/` (hotovo) a zapsat ho do changelogu `data-interfaces-v1.md`.

**Co se tím v plánu mění:** golden soubory vyrábí Brief 11, job v CI se jmenuje `brief-13`, ne `kb`. Dvě změny jsou moje:
hybridní dotaz se přesouvá z probe do fáze 5, protože probe jen čte, a záznam vydání jde pod `kb/manifests/`, protože
jinam by role podle D1 psát nesměla.

---

## 13. Srovnání s nastavením Briefu 10 (`docs/lab-settings.md`)

Rozhodl jsi, že všech pět briefů použije nastavení AWS, GitHubu a Terraformu z Briefu 10. Plán jsem s tím souborem
porovnal řádek po řádku a rozdíly zapracoval.

| Co | Bylo v plánu | Teď |
|---|---|---|
| Úklid (N4) | proměnná `force_destroy`, před koncem `true` | `force_destroy = false` natrvalo, buckety se vyprázdní nástrojem `tools/kb_empty.py` |
| AWS provider (N8) | nejméně 6.24.0 | `>= 6.75.0, < 7.0.0`, zámek 6.75.0; Terraform `~> 1.17` |
| Jméno vector bucketu | `rl-data-kb` | `rl-data-kb-<účet>-eu-north-1` |
| Trust role `rl-data-ci-index` (D18) | `sub` a `job_workflow_ref` | navíc `ref = refs/heads/main`; `sub` s číselnými ID |
| `boto3` | nerozlišeno | jen v jobech s AWS; povinný check skončí chybou, když ho najde |
| ADR 0003 | až ve fázi 7 | první verze už ve fázi 3, protože `id-token: write` smí mít jen job jmenovaný v přijatém ADR |
| Tagy | jen dva | tři povinné, i na indexech; role `rl-data-ci-index` k tomu dostane právo tagovat indexy `rl-kb-*` |

Beze změny sedí Region, čtecí identita, kroky jen pro vlastníka, klíč stavu, Python 3.12, `concurrency` a číslo účtu mimo
git. Titan běží přímo v Regionu, takže zákaz cross-region profilů se Briefu 13 netýká.

**Rozhodnuto (`CLAUDE.md`, „Shared checkout“):** jakmile bude na `main` ruleset, nepůjde commitovat přímo. Pravidlo „větve nepřepínám“ a postup
v D16 pak potřebují vlastní větev a worktree pro každý brief. Fáze 1 a 2 to neblokuje.

---

## 14. Otevřené a neověřené po kontrolách z 2026-12-26

Nic z toho nebrání prvnímu pushi ani nasazení.

- Vyřešeno 2026-12-27: zdroj, commit a text licence Apache-2.0 sbírky `prometheus-operator/runbooks` jsou v
  `THIRD_PARTY.md` a `LICENSES/`, ještě před prvním commitem záznamu vydání s vektory (`kb/release/v<n>/`).
- Opraveno 2026-12-27, v AWS neověřeno: hybridní dotaz v `kb/experiment.py` neposílal `returnDistance`. Podle
  [návodu k dotazům](https://docs.aws.amazon.com/AmazonS3/latest/userguide/s3-vectors-querying-full-text-and-vector-search.md)
  se vzdálenost vrací právě s ním (`returnScores` u hybridního dotazu dá fúzní a BM25 skóre).
  [API reference](https://docs.aws.amazon.com/AmazonS3/latest/API/API_S3VectorBuckets_QueryVectors.html) naopak říká,
  že skóre mohou obsahovat i `vectorDistance`. Dotaz teď posílá oba přepínače a kód čte vzdálenost z obou míst.
  Který popis platí, ukáže až běh `--hybrid`. Srovnání chunkerů to nemění.
- Vyřešeno 2026-12-27: test redakce pro zápis klíče přes příkaz CLI `set` ukázal, že hodnotu bez číslice pravidlo pro
  base64 propustí. `kb/redact.py` má na tento tvar vlastní pravidlo. SHA-256 `chunks.ndjson` se nezměnil
  (`c84aebd9…`).
- `trivy` 0.76.1 (`trivy config`, kontroly z místní cache) nad `infra/13-kb` běžel 2026-12-27: 4 nálezy. HIGH
  AWS-0132 (bucket šifruje SSE-S3, ne vlastním klíčem KMS; SSE-S3 je v tomto plánu), LOW AWS-0017 (log group bez
  klíče KMS), AWS-0066 (funkce bez tracingu), AWS-0089 (bucket bez access logu). Neopraveno, o přijetí nebo opravě
  nerozhodnuto.
- Vyřešeno 2026-12-27: gitleaks 8.30.1 v režimu `git` (`--log-opts="--all -- brief-13"`, `.gitleaks.toml` repozitáře)
  prošel 15 commitů s `brief-13/`: 0 nálezů. Necommitované změny v tom nejsou.

## Zdroje

- S3 Vectors: [limity](https://docs.aws.amazon.com/AmazonS3/latest/userguide/s3-vectors-limitations.html), [Regiony](https://docs.aws.amazon.com/AmazonS3/latest/userguide/s3-vectors-regions-quotas.html), [indexy](https://docs.aws.amazon.com/AmazonS3/latest/userguide/s3-vectors-indexes.html), [dotazy](https://docs.aws.amazon.com/AmazonS3/latest/userguide/s3-vectors-query.html), [práva](https://docs.aws.amazon.com/AmazonS3/latest/userguide/s3-vectors-access-management.html), [hybridní hledání](https://docs.aws.amazon.com/AmazonS3/latest/userguide/s3-vectors-hybrid-search.html), [přehled a konzistence](https://docs.aws.amazon.com/AmazonS3/latest/userguide/s3-vectors.html), [jména bucketů](https://docs.aws.amazon.com/AmazonS3/latest/userguide/s3-vectors-buckets-naming.html), [ceník S3](https://aws.amazon.com/s3/pricing/)
- Titan V2: [popis modelu](https://docs.aws.amazon.com/bedrock/latest/userguide/titan-embedding-models.html), [parametry](https://docs.aws.amazon.com/bedrock/latest/userguide/model-parameters-titan-embed-text.html), [dostupnost](https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-amazon-titan-text-embeddings-v2.html), [článek AWS s cenou](https://aws.amazon.com/blogs/machine-learning/get-started-with-amazon-titan-text-embeddings-v2-a-new-state-of-the-art-embeddings-model-on-amazon-bedrock/)
- Terraform: [vector bucket](https://raw.githubusercontent.com/hashicorp/terraform-provider-aws/main/website/docs/r/s3vectors_vector_bucket.html.markdown), [index](https://raw.githubusercontent.com/hashicorp/terraform-provider-aws/main/website/docs/r/s3vectors_index.html.markdown)
- Distraktory: [prometheus-operator/runbooks](https://github.com/prometheus-operator/runbooks)
