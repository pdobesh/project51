# Kontrola golden setu

V `queries.yaml` je 40 návrhů dotazů a u každého dokumenty, které na něj odpovídají. Napsal je Claude podle
dokumentů. Vyhledávání, BM25 ani embeddingy nad nimi nepustil a žádný dotaz nevybral ani neupravil podle toho, jak
snadno se najde.

**Stav 2026-12-23:** všech 40 dotazů jsi schválil beze změn, kroky 1 až 4 jsou hotové. Otázky ve sloupci „Co rozhodnout“ tím platí tak, jak jsou navržené.

**Stav 2026-12-24:** krok 5 je hotový, deset odložených dotazů se na tvůj pokyn vylosovalo: q004, q007, q010, q016,
q019, q023, q024, q031, q034 a q037. Postup losu je v hlavičce `queries.yaml` a test ho přepočítává. Potom
proběhlo první měření BM25 a náhodného pořadí na 30 ladicích dotazech (krok 7). **Znění dotazů už neměň.**

## Co udělat a v jakém pořadí

**Dokud nemáš hotové kroky 1 až 5, nespouštěj `kb/evaluate.py` a nedívej se na žádné výsledky.** Kdo zná výsledek,
upravuje dotazy podle něj, a měření pak nic neříká.

1. **Projdi každý dotaz** v tabulce níž. Napsal by to takhle člověk ve službě nebo agent? Odpovídá každý uvedený
   dokument opravdu sám? Nechybí nějaký? Text najdeš v `build/kb/docs/<dokument>`, důvod výběru v poli `note`.
2. **Oprav, co nesedí**, přímo v `queries.yaml`. Dotaz můžeš přepsat celý. Zůstane anglicky a nesmí mít pět slov
   za sebou stejných jako jeho dokument.
3. **Rozhodni o distraktorech.** U sedmi dotazů popisuje podobný problém i cizí runbook. Bez zásahu se počítá jako
   chyba (D14). Když ti přijde, že by člověku také pomohl, dej jeho celé ID do `ignore_docs`. Pak se z pořadí
   vyřadí a není trefa ani chyba. README pak uvede, kolika dotazů se to týká.
4. **U zkontrolovaného dotazu nastav `reviewed: true`.**
5. **Označ 10 dotazů jako `split: held_out`**, ostatním 30 dej `split: tuning`. Do desítky vezmi od každého druhu
   (`origin`) něco. Výběr je na tobě, návrh tu schválně není.
6. **Spusť test:** `.venv/Scripts/python.exe -m pytest tests/test_golden.py`.
7. **Teprve potom první měření.** Výsledky odložených dotazů si nech až na konec, po výběru chunkeru. Po prvním
   měření už dotazy neměň. Když to jinak nejde, napiš do `note` proč.

## Co je dobré vědět

- **Přesný název alertu má 7 ze 40 dotazů** (q002, q003, q005, q007, q009, q010, q011). Hledání podle slov má
  u nich výhodu. Strop je třetina, hlídá ho test.
- **Relevantní sekce** je vyplněná jen tam, kde odpověď stojí v jedné sekci každého uvedeného dokumentu. Když přidáš
  dokument k dotazu se sekcemi, přidej i jeho sekci, nebo sekce u dotazu smaž. Test to hlídá.
- **Bez dotazu zůstalo šest dokumentů labu:** `project42/README.md`, `project50/README.md`, `projekt41/README.md`,
  `projekt41/infra/README.md`, `project48/docs/adr/0003-account-wide-observability-in-bootstrap.md`
  a `project49/docs/runbook.md`. Kdybys chtěl některý dotaz vyměnit, ber odsud.
- **`project44` je správně u 19 ze 40 dotazů.** Má nejvíc runbooků a drillů, ale je to hodně. Zvaž, jestli to nevadí.
- Distraktory mají v tabulce zkrácenou cestu. Do `ignore_docs` patří celé ID, tedy
  `prometheus-operator/runbooks/content/runbooks/` a za tím cesta z tabulky.

## Tabulka

Pomlčka v posledním sloupci znamená, že nemám pochybnost. Dotaz přesto zkontroluj.

### Alerty (`alert`, 13)

| ID | Dotaz | Na co se ptá | Správné dokumenty | Co rozhodnout |
|---|---|---|---|---|
| q001 | backup timer stopped | Demo dotaz ze zadání: časovač záloh se zastavil, co s tím. | `project44/runbooks/backup-too-old.md`<br>`project44/drills/silent-stop/README.md` | Katalog drillů (`project44/drills/README.md`) jmenuje jen poruchu a alert, postup nemá. Neuvedl jsem ho. Souhlasíš? |
| q002 | AppHighErrorRate firing but every pod is Running and Ready | Alert na chybovost svítí, ale všechny pody běží a jsou ready. Kde je chyba? | `project44/runbooks/app-high-error-rate.md`<br>`project50/gateway/runbooks/app-high-error-rate.md`<br>`project44/drills/bad-release/README.md`<br>`project43/postmortems/0003-bad-release.md` | Čtyři dokumenty. Stačí ti i postmortem jako správná odpověď? |
| q003 | TargetDown for one job, where do I start looking | Prometheus nedosáhne na cíl jednoho jobu. Kde začít? | `project44/runbooks/target-down.md` | **Distraktor:** `general/TargetDown.md` popisuje stejnojmenný alert a obecnou diagnostiku. |
| q004 | exit code 137 again, is the memory limit too low? | Kontejner zase skončil kódem 137. Je limit paměti moc nízký? | `project44/runbooks/app-pod-restarting.md`<br>`project50/gateway/runbooks/kube-pod-oom-killed.md`<br>`project50/gateway/runbooks/app-pod-restarting.md` | Postmortem 0002 jsem neuvedl: řeší jedno zabití, po kterém se nic neopravuje. |
| q005 | DrillFilesystemAlmostFull is firing, could the root disk of the node fill up too? | Alert na cvičný disk svítí. Může se zaplnit i kořenový disk uzlu? | `project44/runbooks/drill-filesystem-almost-full.md`<br>`project44/drills/disk-full/README.md`<br>`project43/drills/disk-full-visible/README.md` | – |
| q006 | df says the disk is full, yet I cannot find any large files | `df` hlásí plný disk, ale velké soubory nejsou vidět. | `project44/runbooks/drill-filesystem-almost-full.md`<br>`project50/gateway/runbooks/node-filesystem-almost-full.md`<br>`project44/drills/disk-full/README.md`<br>`project43/drills/disk-full-visible/README.md`<br>`project43/postmortems/0001-disk-full.md` | Pět dokumentů je hodně. Nech je, zuž dotaz, nebo škrtni poslední dva (tabulka rozdílů a záznam běhu). **Distraktory:** `node/NodeFilesystemSpaceFillingUp.md`, `node/NodeFilesystemAlmostOutOfSpace.md`; příčinu (smazaný, ale otevřený soubor) ani jeden nejmenuje. |
| q007 | NodeFilesystemAlmostFull: which runbook step gives the space back? | Který krok runbooku uvolní místo při tomto alertu? | `project50/gateway/runbooks/node-filesystem-almost-full.md` | **Distraktory:** `node/NodeFilesystemSpaceFillingUp.md`, `node/NodeFilesystemAlmostOutOfSpace.md`; stejný problém, jiný název alertu, kroky labu neznají. |
| q008 | new pods crash after the last merge and the deployment makes no progress | Po posledním merge padají nové pody a nasazení stojí. Název alertu v dotazu záměrně není. | `project50/gateway/runbooks/kube-deployment-rollout-stuck.md` | **Distraktory:** `kubernetes/KubeDeploymentReplicasMismatch.md`, `kubernetes/KubeDeploymentGenerationMismatch.md`, `kubernetes/KubePodCrashLooping.md`; obecné rady ke stejnému příznaku. |
| q009 | DatabaseBackupStale, last night's job failed | Noční záloha databáze selhala. | `project50/gateway/runbooks/database-backup-stale.md` | **Distraktor:** `kubernetes/KubeJobFailed.md`; selhaný job obecně. |
| q010 | AppPodRestarting still active although the pod is healthy again | Alert na restart pořád svítí, i když je pod zase v pořádku. | `project44/runbooks/app-pod-restarting.md`<br>`project50/gateway/runbooks/app-pod-restarting.md`<br>`project43/postmortems/0002-oom-kill.md` | Drilly `oom-kill` a `health-check-fail` mají délku okna jen v tabulce časů, neuvedl jsem je. Souhlasíš? |
| q011 | BackupTooOld, upload to S3 ends with AccessDenied | Nahrání zálohy do S3 končí na odepřeném přístupu. | `project44/runbooks/backup-too-old.md` | – |
| q012 | who warns us when the machine that runs Prometheus dies? | Kdo nás upozorní, když umře stroj, na kterém běží Prometheus? (Nikdo.) | `project44/docs/adr/0004-node-level-backup.md`<br>`project44/README.md` | **Distraktor:** `general/Watchdog.md`; popisuje obecné řešení, které lab nemá. |
| q013 | alert went off but nobody got a message, why? | Alert svítil, ale nikomu nepřišla zpráva. Proč? | `project44/README.md`<br>`project43/README.md` | **Distraktory:** `alertmanager/AlertmanagerFailedToSendAlerts.md`, `alertmanager/AlertmanagerClusterFailedToSendAlerts.md`, `prometheus/PrometheusNotConnectedToAlertmanagers.md`, `prometheus/PrometheusErrorSendingAlertsToAnyAlertmanager.md`; jiné příčiny stejného příznaku. |

### Drilly (`drill`, 8)

| ID | Dotaz | Na co se ptá | Správné dokumenty | Co rozhodnout |
|---|---|---|---|---|
| q014 | bad release drill: why not break the app Service with a normal pull request? | Proč drill `bad-release` nerozbíjí službu běžným pull requestem? | `project44/drills/bad-release/README.md`<br>`project44/drills/README.md` | Stejný důvod je v závorce i v `project44/runbooks/app-high-error-rate.md`. Neuvedl jsem ho. Přidat? |
| q015 | how can I tell a failing health check from an out-of-memory kill? | Jak poznat restart kvůli health checku od zabití kvůli paměti? | `project43/drills/health-check-fail/README.md`<br>`project50/gateway/runbooks/kube-pod-oom-killed.md`<br>`project50/gateway/runbooks/app-pod-restarting.md`<br>`project44/runbooks/app-pod-restarting.md` | Runbook z `project44` obě příčiny rozliší jen krátce, v prvním kroku. Nechat? |
| q016 | how quickly did we get the database back after dropping it, and what was lost? | Za jak dlouho byla databáze zpátky a co se ztratilo? Ptá se na naměřené hodnoty. | `project44/README.md` | Drill a runbook k obnově mají jen cíle, ne výsledky. Neuvedl jsem je. |
| q017 | if backups quietly stop running, after how many minutes do we notice? | Zálohy potichu přestanou běžet. Po kolika minutách se to dozvíme? | `project44/drills/silent-stop/README.md`<br>`project44/runbooks/backup-too-old.md`<br>`project44/README.md` | – |
| q018 | loop drill was interrupted, does the injected tool fault stay on? | Drill se smyčkou se přerušil. Zůstane vložená chyba nástroje zapnutá? | `project49/drills/loop/README.md` | – |
| q019 | why did the planted log text never reach the model? | Proč se podstrčený text v logu vůbec nedostal k modelu? | `project49/drills/log-injection/README.md`<br>`project49/README.md` | – |
| q020 | can the memory drill starve the whole node? | Může drill s pamětí ohrozit celý uzel? | `project44/drills/oom-kill/README.md` | – |
| q021 | which guard catches a runaway agent first? | Která pojistka zastaví zacykleného agenta jako první? | `project49/README.md` | Čísla jsou ze simulace, ne z živého běhu. Vadí to? |

### Incidenty (`incident`, 6)

| ID | Dotaz | Na co se ptá | Správné dokumenty | Co rozhodnout |
|---|---|---|---|---|
| q022 | restore aborted on a brand-new node, database untouched | Obnova na čerstvém uzlu skončila hned na začátku a databáze zůstala beze změny. | `project44/drills/restore-db/README.md`<br>`project44/runbooks/restore-db.md`<br>`project44/README.md` | – |
| q023 | drill report said an alert never cleared although it had | Záznam drillu tvrdil, že alert neskončil, ale skončil. | `project43/postmortems/0003-bad-release.md` | – |
| q024 | why were our detection times for the memory kill too good to be true? | Proč byly naměřené časy detekce u drillu s pamětí lepší než skutečnost? | `project43/postmortems/0002-oom-kill.md` | – |
| q025 | lsof also lists deleted files that have nothing to do with the full mount | `lsof` vypisuje i smazané soubory, které s plným diskem nesouvisí. | `project43/postmortems/0001-disk-full.md` | Opravu příkazu má jen postmortem. Runbook v `project44` má pořád starý příkaz, to stojí za opravu tam. |
| q026 | AI triage suggested a fix on a server where nothing was broken | AI agent navrhl zásah na zdravém serveru. | `project45/README.md` | – |
| q027 | first instance launch refused by our own rule about image owners | První start instance odmítlo naše vlastní pravidlo o vlastníkovi image. | `projekt41/bootstrap/README.md`<br>`projekt41/docs/adr/0002-oidc-roles.md` | ADR 0002 má příčinu jen v jedné větě a řešení ne. Nechat? |

### Rozhodnutí (`decision`, 7)

| ID | Dotaz | Na co se ptá | Správné dokumenty | Co rozhodnout |
|---|---|---|---|---|
| q028 | why don't we run a managed Kubernetes control plane? | Proč nepoužíváme spravovaný Kubernetes? | `projekt41/docs/adr/0001-k3s-not-eks.md` | `projekt41/README.md` uvádí cenu jednou větou a odkazuje na ADR. Neuvedl jsem ho. Souhlasíš? |
| q029 | why is the postgres dump not a Kubernetes CronJob? | Proč zálohu databáze nedělá CronJob v clusteru? | `project44/docs/adr/0004-node-level-backup.md` | – |
| q030 | why two tool gateways and not one? | Proč jsou brány k nástrojům dvě a ne jedna? | `project47/docs/adr/0005-tool-gateway-and-policy.md` | – |
| q031 | why does the triage agent not run as a Lambda function? | Proč agent neběží jako funkce Lambda? | `project47/docs/adr/0006-strands-on-runtime.md` | – |
| q032 | why can't the operator just open a root shell to run a drill? | Proč si operátor pro drill neotevře root shell? | `project44/docs/adr/0003-ssm-documents-not-a-shell.md` | – |
| q033 | why were the agent's test cases generated and not taken from real outages? | Proč jsou testovací případy agenta vymyšlené a ne ze skutečných výpadků? | `project48/docs/adr/0002-synthetic-evidence.md` | README projektů 46, 47 a 48 říkají totéž v jednom řádku tabulky Stand-ins. Neuvedl jsem je. Přidat? |
| q034 | since when can GitHub log in to this AWS account, and what blocked it before? | Odkdy se GitHub může přihlásit do účtu AWS a co tomu dřív bránilo? | `project48/docs/adr/0007-oidc-deploy-of-the-agent.md`<br>`project48/docs/adr/0001-no-aws-access-from-ci.md`<br>`project45b/docs/adr/0001-ci-identity-oidc-vs-codebuild.md`<br>`project45b/README.md` | `project48` ADR 0001 má změnu jen v úvodní poznámce, zbytek popisuje starý stav. Nechat? `project45/README.md` zná jen starý stav, proto chybí. |

### Provoz (`operations`, 6)

| ID | Dotaz | Na co se ptá | Správné dokumenty | Co rozhodnout |
|---|---|---|---|---|
| q035 | how do I get from WSL to kubectl on the node? | Jak se z WSL dostanu ke `kubectl` na uzlu? | `project44/runbooks/README.md` | README projektů 42, 43, 44 a `projekt41` přístup jen zmiňují, postup nemají. |
| q036 | budget alert e-mails never arrive | E-maily s upozorněním na rozpočet nechodí. | `projekt41/bootstrap/README.md` | – |
| q037 | could a stranger take over our bucket name after we delete it? | Může si cizí člověk po smazání založit bucket se stejným jménem? | `project48/bootstrap/policies/README.md`<br>`project50/bootstrap/policies/README.md` | Dvě verze téhož textu, obě počítám za správné. |
| q038 | nobody answered the approval request in time, does the change still run? | Na žádost o schválení nikdo včas neodpověděl. Provede se změna? | `project48/README.md`<br>`project48/docs/adr/0008-approval-workflow.md` | README to říká přímo. ADR 0008 jen nepřímo (limit 30 minut a podmínka schválení). Nechat? |
| q039 | what has to be masked before an approval run is published? | Co je potřeba zamaskovat, než se zveřejní záznam schvalování? | `project48/results/approval/README.md` | – |
| q040 | switch the live triage agent off right now | Jak hned teď vypnout živého agenta? | `project47/README.md`<br>`project46/README.md`<br>`project47/docs/adr/0005-tool-gateway-and-policy.md` | `project46` je podle svého README záznam staršího stavu, příkaz je ale stejný. Nechat? **Pozor na slovo „agent“:** přepínač podle všech tří dokumentů vypne živé nástroje (odpovědí `agent disabled`), běžícího agenta nezastaví. Buď dotaz zpřesni na živý nástroj, nebo rozhodni, že to stačí. |
