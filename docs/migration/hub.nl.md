# Migratieplan: de `/v0`-API van de hub naar MVD

[English](hub.md)

Status: voorstel. Dit is het plan voor [ADR 0013](../adr/0013-entrances-hub-and-wiki.md)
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
- `mvd hub token revoke --id ID` trekt één geïmporteerd hubtoken in MVD in.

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
| `POST /v0/attention/act` | ja | `Service.attention_act`: `read` op `conv:<id>`, `accept`, `done`, `refuse` op `task:<id>`; `later` en `back` geven 400 (nog geen "later"-markeringen in MVD) |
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
| `/v0/handbook/proposals*` | nee | de beoordeling van voorstellen in MVD komt in een eigen wijziging |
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
| `hb_propose`, `hb_proposals`, `hb_review` | de eigen voorstellen en goedkeuringen van MVD (`mvd_propose`, `mvd_proposal` bij elke toolaanroep), in een eigen wijziging voor de wiki |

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
  `invalid`, `conflict`, `rate_limited`) met de melding van MVD.
- **Intrekken.** Een token dat na de import in de oude hub wordt ingetrokken, is in MVD niet
  ingetrokken: trek het in beide in (`mvd hub token revoke` en de hub), omdat
  `/v0/aria/check` nog de eigen tabel van de hub leest.
- De antwoorden van de wikiroutes zijn die van de `hb_*`- en `reg_*`-tools van MVD.

## Nu niet verhuisd, en wie het bedient

De oude hub blijft hiervoor draaien tot een latere stap, op zijn eigen routes achter de proxy:

- **`/v0/aria/check`: kritieke infrastructuur, mag niet breken.** De proxy van de
  shelltunnel vraagt het voor elke tunnel. Het blijft op de oude hub, die zijn eigen
  tokentabel houdt, zodat dezelfde tokens blijven werken. De proxy moet dit pad naar de oude
  hub blijven sturen. Een oefening controleert het voor en na de omschakeling.
- OAuth-clients en `/mcp` van de hub, websessies en passkeys, beacons en wekroutes.

Omdat de oude hub zijn eigen kopie van gesprekken en handboek houdt, **mag hij die na de
omschakeling niet meer bedienen** (geen splitsing tussen twee kopieën). Dus vóór de
omschakeling: MCP-clients stappen over naar `/mcp` van MVD, mensen gebruiken de pagina's van
MVD, en wekken is ingesteld in core wake. Tot dan wacht de omschakeling.

## Omschakelen en terugdraaien

1. **Oefenen op een kopie.** Kopieer de hub-database met de backup-API van SQLite, draai
   `mvd hub import --hub-db KOPIE` (proefdraai, alleen aantallen), dan `--apply` in een
   test-MVD, en start `mvd serve --hub-compat 127.0.0.1:POORT`. Controleer met een verzonnen
   token dat `/v0/me`, lezen, een bericht en een handboekwijziging antwoorden, en dat
   `/v0/aria/check` op de oude hub blijft antwoorden.
2. **Korte stop.** Stop de hub, maak een verse consistente kopie, `mvd hub import --apply`.
3. **Omschakelen.** Start MVD met `--hub-compat` op het adres waar de proxy de `/v0`-paden van
   de hub heen stuurt; de proxy stuurt `/v0/aria/check` (en de routes die nog op de hub zijn)
   naar de oude hub, die alleen daarvoor weer start.
4. **Terugdraaivenster: 14 dagen.** De database van de oude hub blijft onaangeroerd naast de
   kopie. Terugdraaien: stop de listener van MVD, wijs de proxy voor elk pad weer naar de oude
   hub. Wat na de omschakeling in MVD is geschreven, gaat niet terug naar de hub (een open vraag).
5. Na 14 dagen zonder terugdraaien, en zodra elke agent is overgestapt, gaat de listener uit
   op het woord van de maintainer en wordt de repository van de hub gearchiveerd met een
   verwijzing.

## Bouwvolgorde

1. Dit plan, de tokenimport en de listener voor de behouden routes (deze stap).
2. Wekken en `/v0/wait` op core wake; MCP-clients over naar `/mcp` van MVD. Het codedeel is
   klaar: `/v0/wait`, `/v0/participants`, `/v0/attention/act` en de MCP-tools `hub_wait`,
   `hub_me`, `hub_participants`, `hub_attention_act`. Wekopties instellen in core wake en elke
   MCP-client overzetten zijn stappen van de beheerder.
3. Oefening op de testmachine, daarna omschakelen op het ja van de maintainer.
