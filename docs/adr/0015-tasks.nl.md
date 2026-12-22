# ADR 0015: Taken, één lijst en bord voor mensen, diensten en agents

- Status: voorgesteld, 22-12-2026 (de beheerder beslist; issue #20)
- Bouwt op: [ADR 0001](0001-mvd-monorepo.nl.md) (besluit 8: tekst geeft geen rechten),
  [ADR 0003](0003-roles-and-entities.nl.md) (principals, rollen, groepen, modi),
  [ADR 0008](0008-focus.nl.md) (een takenlijst hoort bij MVD),
  [ADR 0009](0009-concierge-watches.nl.md) (zaken, wekken in de kern),
  [ADR 0011](0011-one-product.nl.md) en [product.md](../design/product.md) ("Taken" in de
  AI-groep), [ADR 0013](0013-entrances-hub-and-wiki.nl.md) (de hub en de wiki in MVD),
  [ADR 0014](0014-app-and-push.nl.md) (push)
- English: [0015-tasks.md](0015-tasks.md)

## Context

Werk voor de estate staat nu op vier plekken: een gespreksbericht van soort `task` (uitvoerder,
status `open`, `accepted`, `done`, `refused`; communicatiedomein), het wiki-register `waiting`
uit de hub ("open punten voor de beslisser"), Concierge-zaken (ADR 0009) en storingen uit de
bewaking. Geen daarvan is een lijst die een persoon, een codeeragent, de Concierge en een
assistent op een headset allemaal kunnen oppakken, verplaatsen en afsluiten. ADR 0008 zet een
takenlijst in MVD. Het risico is een vijfde plek die de andere vier naspeelt.

## Besluiten

### A. Wat een taak is

1. **Een taak** heeft: een kort nummer per estate (`T-42`), een bord, een titel (hoogstens 200
   tekens), een tekst (hoogstens 8.000), een status, een eigenaar, optioneel "wacht op",
   optioneel een einddatum, een prioriteit (`normal` of `high`), tot 10 labels, koppelingen,
   opmerkingen, wie hem maakte en wanneer, en een versienummer. Datums worden als ISO-datum
   bewaard en altijd getoond als `dd-mm-jjjj`; een einddatum heeft geen tijd.
2. **De status is een vaste set**: `todo`, `doing`, `waiting`, `done`. `done` heeft een
   uitkomst: `done`, `refused` of `dropped`, met een optionele notitie. `waiting` noemt op wie
   of wat hij wacht (een principal of een korte tekst). Een bord toont deze vier als kolommen;
   een bord mag het label van een kolom hernoemen, nooit een kolom toevoegen of weghalen, zodat
   elke agent, tool en import dezelfde vier woorden spreekt.
3. **De eigenaar is één principal**: een persoon, een agent-entiteit, een rol
   (`role:director`) of een groep (ADR 0003), of niemand ("zonder eigenaar"). Een rol als
   eigenaar betekent "wie hem vervult"; een nieuwe entiteit op die rol vindt de taak zonder
   overdracht. De eigenaar moet het bord kunnen lezen; MVD weigert een eigenaar die dat niet kan.
4. **Koppelingen zijn getypte verwijzingen, nooit kopieën**: `conversation`, `message`,
   `case`, `page` (wiki), `resource` (een knoop in de resourceboom: machine, dienst, domein),
   `approval` en `url` (bijvoorbeeld een pull request). Een koppeling bewaart alleen soort en
   id. De pagina toont de titel door het eigen domein te vragen met de rechten van de kijker;
   een koppeling die de kijker niet mag lezen staat er als "niet beschikbaar voor jou", zonder
   titel.
5. **Elke wijziging is een versie**, bewaard met wie hem maakte, als welke rol en wanneer.
   Ongedaan maken zet een eerdere versie terug als nieuwe versie. Een taak wordt nooit
   verwijderd; afgesloten taken gaan na 30 dagen van het bord en blijven vindbaar in de lijst en
   via MCP. Hoogstens 1.000 open taken per bord, 200 opmerkingen per taak.
6. **Tekst is gegevens.** Een titel, tekst, opmerking of koppeling van wie dan ook geeft nooit
   rechten, wordt nooit een opdracht voor MVD en komt nooit in het auditlog (alleen id's,
   gewijzigde velden en lengtes). Een agent die een taak leest, leest de woorden van een ander.

### B. Borden

7. **Standaard één estatebord, meer als dat nodig is.** Elke installatie heeft het bord
   `estate`. Een persoon met `tasks.board.manage` kan een bord toevoegen (bijvoorbeeld
   `household`, of een per hub-ruimte) met een naam, een titel en de vier kolomlabels, en het
   archiveren; verder is niets in te stellen. Een bord is de scope van zijn taken:
   `board:<naam>`, zodat een rol alleen de borden ziet en wijzigt die zijn rechten dekken (een
   recht zonder scope dekt alle borden).
8. **Lijst en bord zijn twee weergaven van dezelfde taken.** Er bestaat geen apart
   "lijst"-object.

### C. Waar het woont, en wat het niet dubbel doet

9. **Een nieuw klein domein `tasks`.** Het importeert alleen `mvd.core` en zichzelf, zoals elk
   domein. De domeinen communication, concierge en docs importeren het niet en het importeert
   hen niet: koppelingen zijn verwijzingen, en stappen tussen domeinen lopen via gebeurtenissen
   in de kern of een poort in de kern (besluit 12).
10. **Concierge-zaken en storingen blijven waar ze zijn.** De pagina Taken toont open zaken,
    voorstellen en goedkeuringen voor mij in een ingeklapt blok "Van elders", in de browser
    samengesteld uit hun eigen lijsten (zoals de Receptie doet); storingen verschijnen via hun
    zaak, nooit twee keer. Ze worden niet als taak bewaard. "Maak hier een taak van" bij een
    zaak maakt een taak met een koppeling naar de zaak; het sluiten van de zaak sluit de taak
    niet, maar zet er de notitie "zaak gesloten" bij (een nieuwe kerngebeurtenis
    `concierge.case.closed`).
11. **Goedkeuringen blijven iets van de kern.** Een taak keurt nooit iets goed. Een riskante
    stap die een taak beschrijft gaat nog steeds via zijn eigen geregistreerde actie met zijn
    eigen modus.
12. **Gesprekstaken worden taken.** Een bericht van soort `task` plaatsen (ook via `hub_post`
    en de `/v0`-API van de hub) maakt een taak op het bord van zijn ruimte, of op `estate`, met
    de uitvoerder als eigenaar en een koppeling naar het bericht, via een kleine `TaskPort` in
    de kern die het takendomein invult (het patroon dat ook voor de geheimenpoort gepland is,
    product.md PR 19). De taak is de enige stand: `hub_task_status` en `/v0` blijven werken en
    verplaatsen de taak (`open` = `todo`, `accepted` = `doing`, `done` = `done`/done,
    `refused` = `done`/refused); het bericht toont de status van de taak, geen kopie ervan.
13. **Het register `waiting` gaat over naar taken.** De open regels worden taken op `estate`
    (besluit 20). Daarna wordt een nieuwe regel in `waiting` (een agent die nog `reg_write`
    gebruikt) op dezelfde manier een taak (een nieuwe kerngebeurtenis `docs.entry.written`),
    en de regel wordt buiten gebruik gesteld met een verwijzing naar de taak, tot de beheerder
    deze brug beëindigt.

### D. Rechten

14. **Acties**, elk gecontroleerd via de rechten in de kern met scope `board:<naam>`:

    | Actie | Risico | Wat |
    |---|---|---|
    | `tasks.task.read` | read | taken, opmerkingen en geschiedenis zien |
    | `tasks.task.create` | write | een taak toevoegen |
    | `tasks.task.update` | write | titel, tekst, eigenaar, einddatum, prioriteit, labels, koppelingen; ongedaan maken |
    | `tasks.task.move` | write | status of volgorde wijzigen |
    | `tasks.task.close` | write | afsluiten met een uitkomst, heropenen |
    | `tasks.task.comment` | write | een opmerking toevoegen |
    | `tasks.board.manage` | write | een bord toevoegen, hernoemen of archiveren |

    Geen taakactie is `risky`: een taak verandert niets aan de estate. De beheerder kan per rol
    toch een modus zetten (ADR 0003 besluit 6), bijvoorbeeld `report` voor een agent die taken
    afsluit.
15. **Gevraagde wijzigingen door AI gelden meteen en zichtbaar**: in de geschiedenis van de
    taak, met ongedaan maken, en in de audit met rol en entiteit. Geen goedkeuringsrij voor
    taken. Rolsjablonen: het sjabloon `concierge` krijgt elke taakactie behalve
    `tasks.board.manage` in modus `free` op `estate`; een nieuwe agentrol krijgt niets tot hij
    rechten krijgt.

### E. Agents en diensten

16. **Eén API voor iedereen**: REST onder `/api/tasks/` en deze MCP-tools, elk één actie:
    - `task_list(board?, owner? = "me", status?, label?, due_before?, query?)`: "me" omvat
      mijn rollen en groepen;
    - `task_get(id)`: de taak, de opmerkingen en de laatste 20 versies;
    - `task_create(title, board? = "estate", text?, owner?, due?, priority?, labels?, links?)`;
    - `task_update(id, version, fields...)`: geweigerd met de huidige taak als `version` oud
      is, zodat twee agents elkaar nooit ongezien overschrijven;
    - `task_move(id, status, waiting_on?, before?)`;
    - `task_close(id, outcome, note?)` en `task_reopen(id)`;
    - `task_comment(id, text)`;
    - `task_undo(id, to_version)`;
    - `board_list()`.
    De hub-tools houden hun namen (ADR 0013 besluit 9) en komen bij dezelfde taken.
17. **Toewijzen wekt of pingt de nieuwe eigenaar**, één keer per wijziging, nooit voor een
    eigen wijziging: een agent-entiteit via wekken in de kern (ADR 0009 besluit 5), een rol via
    `wake_role` en een push aan elke persoon die hem vervult, een persoon via push in de kern
    (ADR 0014) binnen de grenzen en stille uren daarvan; een groep krijgt geen ping (de leden
    zien hem onder "Van mij"). Een einddatum stuurt de eigenaar op die dag om 08:00 één ping.
    De ping zegt alleen "taak T-42 voor jou" met een link; de tekst verschijnt na het inloggen.

### F. De pagina

18. **Menu-item "Taken" in de AI-groep.** Standaard, op telefoonbreedte: **Van mij** (van mij,
    mijn rollen en mijn groepen), te laat en vandaag eerst, dan op status; elke regel een
    statuspictogram met toegankelijke naam, titel, einddatum, eigenaar. Eén knop "Taak
    toevoegen" opent een paneel met alleen de titel; eigenaar, einddatum, bord en de rest zitten
    achter "Meer". Een schakelaar toont **Bord** (de vier kolommen; op de telefoon één kolom
    tegelijk met de kolomnamen als tabs) en **Alles** (elke taak die ik mag lezen, met filters).
19. **Achter een tik**: het taakpaneel met tekst, koppelingen, opmerkingen, geschiedenis met
    ongedaan maken, en "Verplaats naar", "Sluiten" en "Toewijzen" als knoppen (slepen werkt op
    de desktop maar is nooit de enige manier). "Wacht op jou" op de Receptie krijgt taken voor
    mij die nieuw zijn, vandaag moeten of te laat zijn, en die tellen mee in het getal. NL en
    EN, alleen het designsysteem, WCAG 2.2 AA.

### G. Het werk uit de hub overzetten

20. **Eén import, eerst geoefend.** `mvd tasks import [--apply]` draait eerst op een kopie,
    dan echt; alleen aantallen in de uitvoer. Elk gespreksbericht van soort `task` wordt een
    taak (status zoals in besluit 12, aanmaaktijd en auteur behouden, koppeling naar het
    bericht). Elke regel in `waiting` met status `open` wordt een taak `todo` op `estate`, met
    de eigenaar van het register (de beslisser) als eigenaar, "raised by" als maker van de
    taak, `since` als aanmaakdatum en de pagina als koppeling; regels met status `done` blijven
    alleen in de geschiedenis van het register. Het register blijft alleen-lezen met een
    notitie dat open punten nu in Taken staan.

## Wat deze ADR niet beslist

- Terugkerende taken, synchronisatie met GitHub-issues, en schattingen of tijdregistratie:
  later, elk met een eigen klein ontwerp.
- Handelen op een taak: een taak is nooit een aanleiding voor een agent om een actie uit te
  voeren zonder eigen recht en modus.

## Gevolgen

- Eén plek voor open werk; zaken, storingen en goedkeuringen houden hun eigen thuis en worden
  alleen getoond.
- Een kleine `TaskPort` in de kern en één luisteraar extra in het takendomein; het
  communicatiedomein verliest zijn eigen taakstatus en krijgt een koppeling.
- Agents hoeven hun prompt niet te wijzigen: `hub_*` en `reg_write` blijven werken, de nieuwe
  `task_*`-tools zijn er voor wie ze wil.
- Twee pings voor één toewijzing kunnen niet: het takendomein is de enige afzender.

## Bouwvolgorde

1. Deze ADR, na de keuzes van de beheerder hieronder.
2. Takendomein: opslag, borden, taken, versies, opmerkingen, de acties, REST, audit, het bord
   `estate`; tests voor elke actie zonder het recht en voor een oude `version`.
3. MCP-tools en het sjabloon `concierge`.
4. Pagina: Van mij, Bord, Alles, het taakpaneel; "Wacht op jou" op de Receptie. Controle op
   telefoonbreedte.
5. Pings bij toewijzen en einddatum (wekken en push in de kern).
6. `TaskPort` in de kern, gesprekstaken erdoorheen, de brug voor `waiting`, `mvd tasks import`,
   geoefend op een kopie. Gevoelig (migratie): onafhankelijke review voor de merge.
7. "Maak hier een taak van" bij zaken en het blok "Van elders".

## Keuzes voor de beheerder

- **Kolommen:** vier vaste statussen met hernoembare labels (voorgesteld), of vrije kolommen per
  bord (meer vrijheid, maar agents en imports hebben dan per bord een vertaling nodig).
- **Borden:** één bord `estate` plus borden die met de hand worden toegevoegd (voorgesteld), of
  automatisch een bord per hub-ruimte.
- **Gesprekstaken:** de taak is de enige stand en het bericht verwijst ernaar (voorgesteld), of
  gesprekstaken apart houden en ze alleen op het bord tonen.
