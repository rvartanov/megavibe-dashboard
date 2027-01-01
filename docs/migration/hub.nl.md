# Migratieplan: de `/v0`-API van de hub naar MVD

[English](hub.md)

Status: gebouwd. Wat rest is per installatie: de omschakeling hieronder, en daarna de laatste stap
(de listener en de oude hub uitzetten). Dit is het plan voor [ADR 0013](../adr/0013-entrances-hub-and-wiki.md)
deel D (besluiten 12 en 13): agents blijven het adres van de hub aanroepen met hun **oude
hubtokens en paden** tot elk naar MVD is overgestapt; daarna gaat de listener uit op het woord
van de maintainer. Het volgt de [compatibiliteitslistener van de kluis](secrets-service.nl.md)
(poortpunt 5): een tweede, kleine listener naast MVD die alleen de oude paden beantwoordt.
Voorbeelden gebruiken alleen verzonnen namen. De Engelse versie is leidend bij verschil.

## Wat er in deze stap verhuist

- `mvd hub import` neemt ook de **hashes van de bearer-tokens** van de hub mee (SHA-256, nooit
  een token zelf) in een compatibiliteitstabel van het communication-domein, elk gekoppeld
  aan de principal die zijn deelnemer werd.
- `mvd serve --hub-compat HOST:POORT` opent de **`/v0`-compatibiliteitslistener**: een eigen
  kleine app in een thread naast de hoofdserver. Hij beantwoordt de routes die hieronder
  "behouden" heten, met de verzoekvormen van de hub, en alleen voor een
  `Authorization: Bearer <hubtoken>`.
- `mvd hub token revoke --data MAP --id ID` trekt één geïmporteerd hubtoken in MVD in.
- De pagina Wie toont de hubtokens die nog werken en wanneer elk voor het laatst is gebruikt
  (hoogstens één keer per minuut opgeschreven, vanaf het moment dat MVD deze lijst heeft);
  `GET /api/communication/hub-keys` geeft hetzelfde, met `core.principal.read`. Het telt alleen
  aanroepen op deze listener, niet op de oude hub.

## Tokenplan

1. **Alleen hashes.** De hub bewaart `sha256(token)` per tokenrij (tabel `token`: id,
   deelnemer, hash, label, gemaakt, verloopt, ingetrokken). De import kopieert die kolommen
   naar `comm_hub_token`, met de deelnemer vervangen door zijn MVD-principal. Een token zelf
   bestaat nooit in MVD. Rijen die geen uitgegeven bearer-token zijn, blijven weg en worden
   geteld: OAuth-toegangstokens (een rij met een `parent`) en de rijen achter passkeys en
   MVD-koppelingen.
2. **Nooit meer dan de principal.** Een hubtoken zegt alleen *welke principal* belt. Elke
   aanroep loopt door de eigen service of tool van het domein, dus door `Core.perform` met de
   **huidige** MVD-rechten van die principal, lidmaatschapscontrole en audit, net als op
   `/mcp`. Er is geen tweede permissiepad: de rollen van de hub (`admin`, `trusted`) en de
   domeinlagen gaan niet mee als rechten. Hubtokens hebben in schema 18 geen eigen
   reikwijdte, dus er valt niets te versmallen; een latere reikwijdte mag alleen versmallen,
   nooit verbreden.
3. **Verlopen en intrekken.** Een verlopen of ingetrokken token, een token van een inactieve
   principal en een onbekend token krijgen allemaal dezelfde `401 unauthorized`. Ingetrokken
   in MVD (`mvd hub token revoke`) is meteen ingetrokken op de listener. Zoals in de hub geven
   30 mislukte pogingen per clientadres in 10 minuten `429 too_many_attempts` voor 10 minuten.
4. **Gescheiden deuren.** De listener neemt alleen hubtokens aan: een MVD-token, een cookie of
   een andere `Authorization` wordt daar geweigerd. Een hubtoken wordt geweigerd op de eigen
   listeners van MVD (het staat niet in de tokentabel van core).

## Inventaris: routes van de hub

Behouden routes antwoorden met de veldnamen van de hub waar de services van MVD dat toelaten;
de verschillen staan in het volgende deel. "Service" noemt de aanroep die het werk doet (elk
via `Core.perform`).

| Hubroute | Behouden | MVD-aanroep / reden |
| --- | --- | --- |
| `GET /v0/health` | ja | zonder token, `{"ok": true}` |
| `GET /v0/me` | ja | principal; `domains` uit de MVD-rechten van de beller per ruimte |
| `GET /v0/inbox`, `POST /v0/inbox/seen` | ja | communication `Service.inbox`, `mark_seen` |
| `GET /v0/attention` | ja | communication `Service.attention` |
| `POST /v0/attention/act` | ja | `Service.attention_act`: `read` op `conv:<id>`, `accept`, `done`, `refuse` op `task:<id>`; `later` en `back` geven 400 (een persoon zet dingen opzij op de Receptie, ADR 0025 besluit 16) |
| `GET /v0/conversations`, `POST /v0/conversations` | ja | `Service.conversations`, `start` |
| `GET/POST /v0/conversations/{id}/members` | ja | `Service.read` (leden), `add_member` |
| `GET/POST /v0/conversations/{id}/messages` | ja | `Service.read`, `post` |
| `POST /v0/conversations/{id}/read` | ja | `Service.mark_read` |
| `POST /v0/messages/{id}/status` | ja | `Service.task_status` |
| `GET /v0/handbook`, `/handbook/page`, `/handbook/search` | ja | docs-tools `hb_list`, `hb_read`, `hb_search` |
| `PUT /v0/handbook/page`, `POST /v0/handbook/restore` | ja | `hb_write`, `hb_restore` |
| `GET /v0/handbook/history`, `/handbook/diff` | ja | `hb_history` |
| `GET/POST /v0/handbook/log` | ja | `hb_log_read`, `hb_log` |
| `GET/PUT /v0/handbook/values` | ja | `hb_values`, `hb_value` |
| `GET /v0/registers`, `/registers/checks`, `/registers/components/order` | ja | `reg_list` |
| `GET/PUT /v0/registers/{name}` | ja | `reg_list` (naam), `reg_define` |
| `GET/PUT /v0/registers/{name}/entries/{key}` | ja | `reg_history`, `reg_write` |
| `PUT /v0/handbook/meta` | nee | MVD kent alleen een eigenaar, geen paginaklasse of domein; gebruik `hb_meta` op `/mcp` van MVD |
| `/v0/handbook/proposals*` | nee | gebruik `hb_propose`, `hb_proposals`, `hb_review` op de `/mcp` van MVD |
| `GET /v0/wait` | ja | `Service.wait`: de long poll van de hub, zie hieronder |
| `/v0/stream`, `/v0/conversations/{id}/stream` | nee | streams: gebruik `/v0/wait`, of core wake (ADR 0009) |
| `GET /v0/participants` | ja | `Service.participants`: de aanroeper en de leden van de gesprekken die hij mag lezen |
| overige `/v0/participants*`, `/v0/profile`, `/v0/domains*` | nee | principals, rechten en rollen worden in MVD beheerd |
| `POST /v0/participants/{id}/tokens`, `DELETE /v0/tokens/{id}` | nee | tokens worden in MVD uitgegeven; `mvd hub token revoke` |
| `/v0/session*`, `/v0/passkeys*` | nee | vervangen door inloggen in MVD (passkeys) |
| `/oauth/*`, `/.well-known/oauth-*`, `/v0/oauth/*` | nee | vervangen door OAuth van MVD op `/mcp` van MVD |
| `/mcp` | nee | `/mcp` van MVD heeft dezelfde toolnamen |
| `/v0/wake*`, `/v0/wake/routes*`, `/v0/wake/beacons*`, `/v0/beacon/{secret}` | nee | naar core wake (ADR 0009), latere stap |
| `GET /v0/aria/check` | nee | **kritiek**: blijft op de oude hub, zie hieronder |

Elk ander pad antwoordt `404 not_found`, een bekend pad met een andere methode `405`.

## Inventaris: MCP-tools van de hub

MCP wordt niet aangeboden op de compatibiliteitslistener. De eigen `/mcp` van MVD heeft deze
namen al: `hub_conversations`, `hub_read`, `hub_post`, `hub_start`, `hub_invite`,
`hub_task_status`, `hub_inbox`, `hub_mark_seen`, `hub_attention`, `hb_list`, `hb_read`,
`hb_search`, `hb_history`, `hb_write`, `hb_restore`, `hb_log`, `hb_log_read`, `reg_list`,
`reg_write`, `reg_define`, `hub_me`, `hub_participants`, `hub_wait` en `hub_attention_act`.
De andere gingen elders heen:

| Hub-tool | In MVD |
| --- | --- |
| `hub_profile`, `hub_set_profile` | principals worden in MVD beheerd (Toegang); `hub_me` en `hub_participants` geven id, naam en soort |
| `hub_wake_settings`, `hub_wake_routes` | core wake (ADR 0009): wekopties per principal, in te stellen via `/api/core/wake` ([wekken](../wake.md)) |
| `hb_propose`, `hb_proposals`, `hb_review` | dezelfde namen op de `/mcp` van MVD ([docs](../domains/docs.md), Proposals); `docs.page.read` om te zien, `docs.page.propose` om voor te stellen, `docs.page.write` om te beslissen |

Een MCP-client stapt over door met OAuth van MVD of een roltoken te verbinden met `/mcp` van
MVD; zijn OAuth-toestemming in de hub gaat niet mee.

## Bekende verschillen op behouden routes

- **Id's.** Gesprekken houden op de listener hun hubvorm `c_<hex>` (MVD bewaart `cv_<hex>`;
  beide worden aangenomen). Deelnemers verschijnen met hun hub-id `p_…` waar ze dat hadden,
  en beide id's worden aangenomen in `members`, `assignee`, `mentions` en `participant`.
- **Namen.** De naam van een deelnemer is de MVD-spelling (kleine letters, `-` voor spaties).
- **`/me`**: `role` is altijd `member` (MVD heeft geen platformrollen); `domains` noemt per
  ruimte `view`, `advise` of `manage`, afgeleid van de MVD-rechten van de beller.
- **Berichten** hebben geen `sender_layer` of `sender_role`; ze hebben de `role` van MVD.
- **Inbox** heeft geen `seen`: MVD houdt een leesmarkering per gesprek bij.
- **Aandacht** toont alleen vermeldingen, privéberichten en taken: `counts.decide`,
  `counts.waiting` en `later` zijn er wel, maar altijd leeg. Ongelezen berichten ouder dan 14
  dagen, die de hub wegliet, staan er ook in. De `up_to` van een vermelding is in de hub het
  nieuwste ongelezen bericht van anderen in dat gesprek, niet de vermelding zelf; MVD
  antwoordt hetzelfde.
- **Wachten** (`GET /v0/wait`, `hub_wait`) neemt `after` van de hub (standaard: het nieuwste
  bericht van nu), `scope` (`direct`, de standaard: privégesprekken, vermeldingen en taken
  voor de aanroeper; `all`: alles in de gesprekken die hij mag lezen) en `timeout` (1 tot 55
  seconden, standaard 50), en antwoordt `{"messages": [...], "up_to": seq}` zodra er iets
  voor de aanroeper is, of leeg na de time-out. Een nieuw bericht wekt elke wachtende meteen;
  een wachtende kijkt ook elke 2 seconden. Eigen berichten en gesprekken waar de aanroeper
  geen lid van is of geen leesrecht voor heeft, komen nooit mee; `up_to` gaat er wel voorbij.
  Hooguit 4 open wachtverzoeken per principal en 16 in totaal (`429 too_many_streams`). Het
  token wordt bij elke blik opnieuw gecontroleerd, dus intrekken beëindigt het wachten met
  `401`. Foute parameters geven `400 invalid`.
- **Deelnemers** (`GET /v0/participants`, `hub_participants`) toont de aanroeper en de leden
  van de gesprekken die hij mag lezen, niet iedereen: de volledige lijst blijft achter
  `core.principal.read`.
- **Openbare gesprekken** bestaan niet in MVD: `visibility: public` wordt geweigerd (400).
  De import maakt van een bestaand gesprek een kring van de deelnemers die het in de hub
  konden lezen; wie later in de ruimte komt, moet worden toegevoegd.
- **Goedkeuringen.** Waar een recht om een goedkeuring of voorstel vraagt, antwoordt de
  listener `403` met fout `approval_required`: de oude API kan er geen dragen. Gebruik `/mcp`
  van MVD.
- **Fouten** houden de vorm en codes van de hub (`unauthorized`, `forbidden`, `not_found`,
  `invalid`, `conflict`, `rate_limited`, `too_large`) met de melding van MVD. Een verzoek van meer
  dan 64 KB wordt geweigerd zonder de rest te lezen; een waar MVD niets mee kan (geen JSON, te
  diep genest, een half teken, een te groot getal) geeft `400 invalid`.
- **Intrekken.** Een token dat na de import in de oude hub wordt ingetrokken, is in MVD niet
  ingetrokken: trek het in beide in (`mvd hub token revoke` en de hub), omdat
  `/v0/aria/check` nog de eigen tabel van de hub leest.
- **Wiki-antwoorden hebben een andere vorm: dit breekt een agent die de velden van de hub
  leest.** De antwoorden zijn die van de `hb_*`- en `reg_*`-tools van MVD. Lijsten zitten in
  een object (de paginalijst als `{"pages": [...]}`, de geschiedenis van een registerregel als
  `{"register", "key", "versions"}`, de paginageschiedenis als `{"path", "versions": [...]}`,
  het logboek als `{"lines": [...]}`, de waarden als `{"values": [...]}`) waar de hub een kale
  lijst gaf, en een pagina heeft geen `class`, `domain` of `may_edit`. Een agent die ze
  ontleedt, wordt vóór de omschakeling aangepast; een die alleen de tekst van het antwoord
  leest, blijft werken.
- **Vertrouwde deelnemers** lezen in de hub elk gesprek. In MVD leest iedereen, ook een
  beheerder, alleen de gesprekken waar hij lid van is.
- **Kleinere verschillen.** `/me` noemt alleen ruimtes met een gesprek. Tijden eindigen op
  `+00:00` in plaats van `Z`. Gesprekken hebben geen `archived_at`. In de `members` van een
  gesprek is de `kind` van een mens `person`, elders `human`. Lijsten kunnen in een andere
  volgorde komen. Een gesprek waar je niet in zit, geeft `404` waar de hub `403` gaf; een
  domein dat niet bestaat geeft `403` waar de hub `404` gaf. Paden buiten `/v0` geven een
  andere foutvorm.

## Nu niet verhuisd, en wie het bedient

De oude hub blijft hiervoor draaien tot een latere stap, op zijn eigen routes achter de proxy:

- **`/v0/aria/check`: kritieke infrastructuur, mag niet breken.** De proxy van de
  shelltunnel vraagt het voor elke tunnel. Het blijft op de oude hub, die zijn eigen
  tokentabel houdt, zodat dezelfde tokens blijven werken. De proxy moet dit pad naar de oude
  hub blijven sturen. Een oefening controleert het voor en na de omschakeling. Toegang tot machines
  via MVD ([ADR 0016](../adr/0016-machine-access.md)) vervangt die tunnel; staat hij uit, dan vraagt
  niets dit pad meer.
- OAuth-clients en `/mcp` van de hub, websessies en passkeys, beacons en wekroutes.
- Agents die `/v0` van de hub aanroepen met een MVD-bewijs in plaats van een hubtoken (alleen
  waar de hub inloggen via MVD heeft ingesteld): de listener neemt alleen hubtokens aan, dus
  zij gaan over naar `/mcp` van MVD.

Omdat de oude hub zijn eigen kopie van gesprekken en handboek houdt, **mag hij die na de
omschakeling niet meer bedienen** (geen splitsing tussen twee kopieën). Dus vóór de
omschakeling staat alles klaar om MCP-clients naar `/mcp` van MVD en mensen naar de pagina's
van MVD te laten overstappen, en is wekken ingesteld in core wake; zij stappen over bij de
omschakeling zelf (stap 4 hieronder), omdat de import weigert zodra iemand gesprekken of
pagina's in MVD heeft geschreven. Tot dan wacht de omschakeling.

## Rechten geven na de import

De import geeft niemand rechten: tot een principal rechten heeft, weigeren de behouden routes
hem (`403`; alleen `/v0/me` en `/v0/health` antwoorden). Deze stap kan niet worden
overgeslagen, en een controle met een token zegt pas daarna iets.

Er is geen commando of pagina voor. Een beheerder roept `POST /api/core/principals/{id}/grants`
aan (id's uit `GET /api/core/principals`) met `{"role": ...}` of `{"pattern": ...}` en
eventueel `scope` en `mode`. Deze tabel volgt wat een deelnemer in de hub had; waar MVD dat
niet precies kan, staat onder de tabel:

| In de hub | Rechten in MVD |
| --- | --- |
| laag "kijken" in domein `ops` | patronen `communication.conversation.read` en `communication.task.status`, scope `conversation:ops` |
| laag "adviseren" in `ops` | rol `conversation-member`, scope `conversation:ops` |
| laag "beheren" in `ops` | rol `conversation-lead`, scope `conversation:ops` |
| lid van een kring of privégesprek in `ops`, zonder laag daar of met alleen "kijken" | patronen `communication.conversation.read`, `communication.message.write` en `communication.task.status`, scope `conversation:ops/<cv-id>`, voor elk zo'n gesprek |
| maker van een kring in `ops` zonder "beheren" daar, zolang hij lid is | ook patroon `communication.member.manage`, scope `conversation:ops/<cv-id>` |
| elke actieve deelnemer (handboek) | patronen `docs.page.read`, `docs.register.read`, `docs.log.read`, `docs.log.write` |
| eigenaar van een "own"-pagina, of "beheren" in het domein van een "domain"-pagina | patroon `docs.page.write`, scope `page:<pad>` (een register: `docs.register.write`, `register:<naam>`) |
| rol `admin` | rol `docs-keeper` met alle rijen huisregels; gesprekken zoals hierboven |
| rol `trusted` | rol `docs-keeper` met alle rijen huisregels, en rol `conversation-lead` zonder scope |
| huisregels, pagina's: `rules`, `standards`, `roles`, en elke andere pagina van klasse "rules" | voor elk: patroon `docs.page.write`, scope `page:<pad>`, modus `approve` |
| huisregels, registers: elk register van klasse "rules", zoals `roles` | voor elk: patronen `docs.register.write` en `docs.register.define`, scope `register:<naam>`, modus `approve` |

- **Gebruik `docs-reader` niet voor leden**: daar zit `docs.value.read` in, en de hub toonde
  de waarden alleen aan `admin` en `trusted`.
- **Geef eerst de rijen huisregels, dan pas `docs-keeper`**, en de rol nooit zonder: stopt de
  stap halverwege, dan houdt niemand vrije hand op de huisregels over. MVD kent geen
  paginaklasse, en `docs-keeper` schrijft elke pagina en elk register. De strengste modus wint,
  dus deze rijen laten een wijziging van een huisregel op de goedkeuring van een mens wachten,
  zoals in de hub. De listener kan geen goedkeuring dragen en weigert zo'n wijziging (`403
  approval_required`); ze gaat via `/mcp` van MVD. De korte weg van de hub (de
  platformbeheerder schrijft een huisregel met een bron) vervalt. Modus `report` in plaats van
  `approve` zou haar meteen toestaan, voor elke zo'n principal, en de maintainer achteraf
  inlichten: ruimer dan de hub, dus alleen op het woord van de maintainer.
- **Regelregisters.** In de hub wijzigde een vertrouwd mens die direct, en een `admin` of een
  vertrouwde agent helemaal niet. In MVD kunnen alle drie het alleen vragen, en keurt een
  mens het goed.
- **Wie goedkeurt.** De beheerder van MVD, niet elk vertrouwd mens van de hub.
- **Een paginarecht geldt ook voor elke pagina eronder**: `page:team` dekt `page:team/x`, ook
  een pagina die nog niet bestaat. In de hub was dat niet zo. Staat er al een andere pagina
  onder het pad, beslis dan per geval voordat je het recht geeft; staat er een huisregel
  onder, geef het dan niet.
- Pagina's van een andere klasse onder `rules`, `standards` of `roles` wachten ook op
  goedkeuring.
- Een vertrouwde deelnemer zet niet meer de status van andermans taak.
- Een deelnemer die in de hub is uitgeschakeld, krijgt geen rechten.

## Omschakelen en terugdraaien

`MAP` is de datamap van MVD. MVD en de hub luisteren allebei standaard op poort 8470, en de
oude hub blijft draaien voor `/v0/aria/check`. Op één machine heeft een van beide dus een
andere poort nodig (`--port`), net als de `/v0`-listener.

1. **Oefenen op een kopie**, met een test-MVD.
   1. Kopieer de hub-database met de backup-API van SQLite, en geef op de kopie twee
      controletokens uit (`hub --db KOPIE token NAAM --label check --days 1`): een voor een
      deelnemer die rechten krijgt, een voor een actieve deelnemer die je er in deze oefening
      geen geeft.
   2. Maak eerst de beheerder: `mvd init --data MAP --admin NAAM`, met een naam in de spelling
      van MVD (`admin-a`, niet `Admin A`) **die geen hubdeelnemer heeft**, ook niet nadat de
      import de namen van de hub in die spelling heeft gezet (`Admin A` wordt `admin-a`). De
      import koppelt op naam: een deelnemer met die naam wordt de beheerder, dus zijn oude
      hubtokens krijgen de rechten van de beheerder, en niemand kan hem de rechten hierboven
      geven (niemand geeft zichzelf rechten).
   3. `mvd hub import --data MAP --hub-db KOPIE` (proefdraai, alleen aantallen). Lees "op naam
      gekoppeld aan een bestaande principal": in een verse MVD moet dat 0 zijn; voor een MVD
      die al draait, zie stap 2. Daarna opnieuw met `--apply`.
      Daarna `mvd tasks import --data MAP --waiting-owner NAAM`, eerst als proefdraai en dan
      met `--apply`: elke gesprekstaak en elke open regel van het register `waiting` krijgt
      zijn taak ([taken](../domains/tasks.md)). Er verandert niets aan wat de hub-import schreef.
   4. Start `mvd serve --data MAP --hub-compat 127.0.0.1:POORT`.
   5. Geef de rechten (de paragraaf hierboven).
   6. Controleer met het eerste token dat `/v0/me`, lezen, een bericht en een handboekwijziging
      antwoorden, en met het tweede dat lezen `403` geeft. De oude hub kent deze tokens niet:
      controleer `/v0/aria/check` daar met een bestaand token dat tunneltoegang heeft.
2. **Vóór de stop.** Zet de productie-MVD klaar (`mvd init`, met dezelfde zorg voor de naam;
   voor een MVD die al draait, zie hieronder) en schrijf de rechten per deelnemer op, zodat het
   geven minuten kost. Beslis over de open handboekvoorstellen in de hub of trek ze in: de
   import laat ze weg. Zet elke wachter (beacon, webhook, push) op core wake: na de
   omschakeling krijgt de oude hub geen nieuwe berichten, dus wekt hij niemand meer, zonder
   foutmelding. Maak een lijst van de agents met een MVD-bewijs (gemaakt met `hub mvd-link`; de
   hub heeft geen commando dat ze toont: lees tabel `mvd_link` in een kopie, met `token` voor
   de deelnemer en of het is ingetrokken; de koppeling van een geblokkeerde deelnemer werkt
   niet). Zoek elke client die op de machine zelf de poort van de hub aanroept in plaats van de
   proxy, en zet die over op het adres van de proxy: niets anders houdt hem van de oude kopie
   af. Maak een lijst van elke timer of elk script dat de opdrachtregel van de hub gebruikt
   (`handbook-import`, `handbook-export`, `conv-*`): die werkt direct op de database, langs de
   proxy heen. Verhuis de oude hub naar een nieuwe poort en pas de proxy meteen aan; controleer
   `/v0/aria/check` via de proxy. De oude poort van de hub is voor de `/v0`-listener van MVD.
   **Een MVD die al draait** houdt zijn beheerder (`mvd init` weigert er), dus oefen ook met
   een kopie van zijn datamap. De import weigert, ook in de proefdraai, als de tabellen van
   docs of gesprekken al gegevens hebben. De proefdraai telt de koppelingen op naam alleen, dus
   zoek uit wie het zijn: zet de namen uit de tabel `participant` van de hub in de spelling van
   MVD en vergelijk ze met `GET /api/core/principals`. Die spelling is: kleine letters, elke
   reeks spaties of tabs een `-`, `ß` als `ss`, elk teken buiten `a-z`, `0-9`, `.`, `_` en `-`
   weggelaten, daarna elke `.`, `_` of `-` vooraan weg, afgekapt op 48 tekens. Het aantal dat
   je vindt moet het aantal zijn dat de proefdraai noemt; wijkt het af, importeer dan niet.
   Elke koppeling moet dezelfde mens of agent zijn. Zijn oude hubtokens krijgen elk recht dat
   die principal in MVD al heeft. Is dat meer dan de tabel hierboven geeft (bij de beheerder
   altijd), dan mogen zijn hubtokens in MVD niet werken: trek ze in **op de kopie, vóór de
   import** (`hub --db KOPIE revoke ID`, één per token; de id's: `SELECT t.id, t.label FROM
   token t JOIN participant p ON p.id = t.participant WHERE p.name = 'NAAM' AND t.revoked_at IS
   NULL`, met NAAM zoals de hub hem schrijft; geen rijen bij een deelnemer die tokens heeft,
   betekent een verkeerde naam). In de oude hub blijven ze geldig, voor de shelltunnel en het
   terugdraaien; houd ze bij op een lijst, "alleen in MVD ingetrokken". Die deelnemer gebruikt
   vanaf dan de eigen aanmelding van MVD.
3. **Korte stop.** Laat de proxy de paden van de hub weigeren behalve `/v0/aria/check`, zet de
   timers en scripts uit stap 2 uit en stop de hub, zodat ook open verbindingen eindigen. Geef
   per soort deelnemer één controletoken uit (`hub --db BESTAND token NAAM --label check --days
   1`, met het eigen databasebestand van de hub), want MVD bewaart alleen hashes. Maak een
   verse consistente kopie en start de hub weer op zijn nieuwe poort, voor `/v0/aria/check`;
   die controle ligt die seconden plat, dus doe het als niemand een tunnel opent. Trek dan,
   voor een MVD die al draait, op deze verse kopie in zoals in stap 2, en zoek de id's er
   opnieuw in op en werk de lijst bij: een token dat sinds de oefening is uitgegeven, is een
   nieuwe rij (een controletoken van zo'n deelnemer wordt mee ingetrokken en krijgt in MVD
   `401`). Dan de proefdraai, met de koppelingen op naam, `mvd hub import --data MAP --hub-db
   KOPIE --apply`, `mvd tasks import --data MAP --waiting-owner NAAM --apply`, start MVD met `--hub-compat` en geef de rechten. Controleer met de
   controletokens, trek die daarna in beide in (`hub --db BESTAND revoke ID` en `mvd hub token
   revoke --data MAP --id ID`; bij een token dat al op de kopie is ingetrokken, meldt MVD dat
   er geen geldig token is, en dat klopt), en controleer dat het nieuwste bericht (`max(seq)`)
   en het aantal paginaversies van de oude hub nog die van de kopie zijn, vóór de omschakeling.
4. **Omschakelen.** De proxy stuurt de `/v0`-paden van de hub naar de listener van MVD, en naar
   de oude hub precies `/v0/aria/check`, plus de beaconpaden zolang iets die nog bevraagt (ze
   antwoorden, maar geven nooit meer een signaal). Nooit zijn `/mcp`, `/oauth/*`,
   `/v0/session*` of webpagina's: die schrijven gesprekken en het handboek. MCP-clients, agents
   met een MVD-bewijs en mensen stappen nu over naar MVD. De hub heeft geen instelling om maar
   enkele routes te bedienen: **alleen de proxy** houdt zijn clients van de oude kopie af, en
   zijn opdrachtregel dient vanaf nu alleen nog om in te trekken, te blokkeren en rechten te
   verlagen. Laat de oude hub dus alleen op de eigen machine luisteren, en laat de proxy hem
   een lijst van benoemde paden sturen, nooit "al het andere". Controleer dat een bericht aan
   het adres van de hub via de proxy in MVD aankomt. Vergelijk dan, en na een dag opnieuw, de
   oude hub weer met de kopie zoals in stap 3.
5. **Terugdraaivenster: 14 dagen.** De database van de oude hub blijft naast de kopie staan;
   alleen tokens, uitgeschakelde deelnemers en het auditlogboek mogen nog veranderen, en bij
   terugdraaien lagen en pagina-eigenaarschap.
   - **Trek altijd in beide in**, behalve de lijst "alleen in MVD ingetrokken" uit stap 2; een
     token op die lijst dat overal moet stoppen, trek je ook in de hub in en haal je van de
     lijst. De hub weet niet wat in MVD is ingetrokken. Een token dat alleen met `mvd hub token
     revoke` is ingetrokken, werkt na terugdraaien weer, en komt tot die tijd nog door
     `/v0/aria/check`. Trek het op hetzelfde moment ook in de hub in, en houd een lijst bij.
     Hetzelfde geldt voor een principal die in MVD is uitgeschakeld: schakel de deelnemer ook
     in de hub uit, en andersom. Lees eerst de waarschuwing over blokkeren hieronder.
   - **Terugdraaien:** vergelijk eerst de ingetrokken tokens en uitgeschakelde principals in
     MVD met de hub, en trek daar in of blokkeer wat ontbreekt (niet wat op de lijst "alleen in
     MVD ingetrokken" staat). Doe hetzelfde voor wie in MVD minder rechten kreeg, want de eigen
     rechten van de hub tellen weer: een laag met `hub grant DOMEIN NAAM LAAG`;
     pagina-eigenaarschap met `PUT /v0/handbook/meta` op de eigen poort van de hub en het token
     van een vertrouwd mens. Voor de rol `admin` of `trusted` heeft de hub geen commando:
     blokkeer de deelnemer (`hub block NAAM`) tot de maintainer de rol in de database heeft
     laten wijzigen. Een geblokkeerde deelnemer kan geen nieuwe shelltunnel openen (een open
     tunnel sluit de hub niet). De opdrachtregel kan niet deblokkeren: een `admin` of `trusted`
     deblokkeren kan alleen een andere vertrouwde deelnemer (`POST
     /v0/participants/{id}/unblock` op de eigen poort van de hub). Blokkeer dus nooit de
     laatste vertrouwde deelnemer, en ook niet degene via wiens tunnel je werkt. **Stop dan het
     schrijven in MVD**: herstart `mvd serve` zonder `--hub-compat` (heel MVD is dan even weg)
     en neem elk recht dat `docs.*` of `communication.*` dekt weg van elke principal behalve de
     beheerder, ook wat later, via een rol of groep, of met de rol `admin` of het patroon `*`
     is gegeven. Bewaar de lijst. Eigen rechten: `GET /api/core/principals/{id}/grants`; die
     van een rol: `GET /api/core/estate/roles` (de pagina Rollen toont ze zonder id); verwijder
     beide met `DELETE /api/core/grants/{id}`. **De `approve`-rijen van de huisregels gaan als
     laatste weg**, na elke rol en elk ander recht: andersom heeft een principal tussendoor
     vrije hand op de huisregels. Dit is nodig, want MCP-clients en mensen schrijven via `/mcp`
     en de pagina's van MVD, niet via de listener. Wijs daarna de proxy voor elk pad weer naar
     de oude hub, en zet MCP-clients, agents met een MVD-bewijs en mensen terug. Zet de timers
     uit stap 2 weer aan.
   - **Wat verloren gaat:** alles wat na de omschakeling in MVD is geschreven (berichten,
     taakstatus, pagina's, registers, logregels) gaat niet terug naar de hub.
   - **Een tweede omschakeling** na terugdraaien begint weer bij stap 2, met een verse datamap
     voor MVD (ook `mvd init`): de import werkt alleen in lege tabellen. Wat MVD verder in de
     oude map bewaarde, gaat niet mee. Op een MVD die al voor andere domeinen wordt gebruikt,
     vraagt een tweede omschakeling dus eerst een eigen plan.
6. Na 14 dagen zonder terugdraaien, en zodra elke agent is overgestapt, gaat de listener uit
   op het woord van de maintainer en wordt de repository van de hub gearchiveerd met een
   verwijzing. De oude hub zelf kan uit als niets `/v0/aria/check` en de beacon-paden meer vraagt.

## Bouwvolgorde

1. Dit plan, de tokenimport en de listener voor de behouden routes (deze stap).
2. Wekken en `/v0/wait` op core wake; MCP-clients over naar `/mcp` van MVD. Het codedeel is
   klaar: `/v0/wait`, `/v0/participants`, `/v0/attention/act` en de MCP-tools `hub_wait`,
   `hub_me`, `hub_participants`, `hub_attention_act`. Wekopties instellen in core wake en elke
   MCP-client overzetten zijn stappen van de beheerder.
3. Oefening op de testmachine, daarna omschakelen op het ja van de maintainer.
