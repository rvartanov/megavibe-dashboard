# Migratieplan: Secrets Service naar het beveiligingsdomein

[English](secrets-service.md)

Status: voorstel. Dit is het geschreven plan dat de [migratiepoort van ADR 0001](../adr/0001-mvd-monorepo.nl.md)
vraagt voordat de Secrets Service (SS, repository `simple-ai-secrets-manager`) naar het
`security`-domein van MVD mag. Per poortpunt staat wat er verhuist, hoe het met verzonnen
gegevens getest wordt en hoe het één keer op de testmachine geoefend wordt. De Engelse versie
is leidend bij verschil.

## Wat de Secrets Service nu is

- **Kluisbestand.** Eén SQLite-database (schemaversie 3) in een privé-map. Een hoofdsleutel
  van 32 bytes komt binnen als systemd-credential `vault-master`. Daaruit worden met
  HMAC-SHA256 drie sleutels afgeleid: envelop, index en tokencontrole.
- **Mappen en items.** Namen staan als HMAC-index plus versleutelde naam; waarden zijn
  AES-256-GCM-blobs, met extra gegevens die elke blob aan soort en plek binden. Een recht op
  een map geldt ook voor submappen.
- **Tokens.** Drie tabellen met dezelfde kolommen (id, SHA-256 van het token, versleutelde
  reikwijdte, label, toegang, gemaakt, verloopt, ingetrokken, een HMAC-zegel op de rij, en het
  uitgevende beheertoken):
  - agenttokens `sas_…` met mappen (of alle mappen) en `read`, `write` of `read_write`;
  - beleidstokens `sas_…` met een standaardtoegang en regels per map; de meest specifieke regel
    wint, `none` mag als uitzondering;
  - beheertokens `sasadm_…` die mappen tonen en maken en agenttokens uitgeven of intrekken
    (kinderen verlopen niet later dan hun beheertoken), maar nooit een geheim lezen of
    schrijven. Intrekken van een beheertoken trekt zijn kinderen mee in.
  Verloopt `-1` betekent "nooit".
- **Mens.** Eén beheerder met naam en scrypt-wachtwoordhash (N=2^14, r=8, p=1). Sessies
  alleen in het geheugen (vier uur); tonen of wijzigen van een waarde vraagt een
  wachtwoordcontrole in de laatste vijf minuten, tonen hooguit 12 keer per minuut.
- **Koppelvlakken.** De agent-API `POST /api/v1/get`, `/put`, `/folders/create`,
  `/folders/list`, `/search`, `/tokens/list`, `/tokens/create`, `/tokens/revoke` (JSON, een
  browser-`Origin` wordt geweigerd) en de pagina's voor de mens. Luistert alleen op loopback;
  een proxy mag doorsturen van apparaten op een lijst.
- **Audit.** Een begrensde tabel (tijd, actie, actor) zonder namen of waarden.

## Het doel

- Het `security`-domein beheert de kluis. **De kluis blijft een eigen versleuteld bestand met
  een eigen hoofdsleutel**, los van de hoofddatabase van MVD. De herschreven opslag leest en
  schrijft precies het SS-formaat: bij de overstap wordt niets opnieuw versleuteld.
- **Wie wat mag staat in de kern.** Elk SS-token wordt een principal met kernrechten op
  kluisscopes (`vault:<map>`), gecontroleerd via `Core.perform`. Geen tweede rechtenpad.
- **Nieuwe acties:** `security.secret.read` (risicovol), `security.secret.write`
  (risicovol), `security.folder.read`, `security.folder.create`, `security.token.manage`
  (risicovol). Waarden zijn risicovol, zodat geen joker of sjabloon ze weggeeft; een persoon
  in de browser leest ze met dezelfde actie na een verse passkey-aanmelding.
- **De mens** meldt aan via MVD (passkey). Tonen of wijzigen vraagt een verse
  passkeybevestiging in de laatste vijf minuten; tonen blijft hooguit 12 keer per minuut.
- **Kwantumbestendig** (regel 3f): alleen symmetrische bouwstenen in rust (AES-256-GCM,
  HMAC-SHA256, SHA-256, scrypt), geen publieke-sleutelcrypto die Shor kan breken. Onderweg
  onderhandelen de publieke ingangen al hybride X25519MLKEM768.

## Poortpunt 1: sleutels en gezag

`mvd security import` (één transactie, standaard proefdraaien) zet om:

- agenttoken met mappen `A`, `B`, read → agent-principal `vault-<eerste 8 hex van het token-id>`
  met `security.secret.read` op `vault:A` en `vault:B`;
- agenttoken op alle mappen, read_write → lezen en schrijven zonder scope;
- beleidstoken, standaard read, `A` none → lezen zonder scope, met uitzondering `vault:A`;
- beheertoken → `security.folder.read`, `security.folder.create`, `security.token.manage`;
- SHA-256 van het token → dezelfde digest via `Identities.import_token_hash`;
- label, gemaakt, verloopt, ingetrokken → precies behouden; `-1` wordt "verloopt niet";
- uitgevend beheertoken → bewaard als koppeling, zodat intrekken nog steeds de kinderen in één
  transactie meeneemt.

Verder:

- **Precies het oude bereik.** Een geïmporteerde principal krijgt alleen bovenstaande rechten,
  geen groep, rol of browsersessie, en wint dus niets in andere domeinen.
- **Beheertokens geven rechten die ze zelf niet hebben.** De kern staat dat niet toe. Daarom
  vraagt het beheertoken met `security.token.manage` het domein om uit te geven, en de
  domeinprincipal `vault` (die bij installatie eenmalig de geheimrechten van de beheerder
  krijgt) maakt het recht. De audit noemt beide.
- **Uitzonderingen vragen een kleine kernwijziging.** Kernrechten staan alleen toe. Een
  `except`-lijst van subscopes op een recht komt in een eigen pull request met tests, vóór de
  import. De import weigert een beleid dat hij niet kan omzetten en zegt welk.
- **Namen.** Bij een botsing stopt de import met een duidelijke melding; er wordt niets
  geschreven.
- **Compatibiliteitstests** met een verzonnen kluis gemaakt met de SS-code op een vaste commit:
  per tokensoort, map, submap, toekomstige map en API-aanroep geven SS en MVD hetzelfde
  antwoord. Ze draaien in CI.
- **Integriteit.** SS verzegelt elke tokenrij met een HMAC; de tokentabel van de kern niet. De
  import controleert elk zegel en weigert een rij die faalt. Een bewuste, vastgelegde afweging.

## Poortpunt 2: passkeys

SS heeft geen passkeys. Niets te verhuizen.

## Poortpunt 3: wachtwoorden en sessies

- SS-sessies leven alleen in het geheugen: **men meldt één keer opnieuw aan**, nu met de
  MVD-passkey.
- **Het SS-wachtwoord wordt niet overgenomen** (besluit van de beheerder, 18-12-2026). MVD
  heeft één manier van aanmelden, de passkey. Het SS-wachtwoord stopt als SS uitgaat; de
  beheerder meldt op de kluispagina's aan met de MVD-passkey. Dit is voor deze dienst de
  vastgelegde uitzondering op de wachtwoordbelofte van ADR 0001 besluit 12.

## Poortpunt 4: OAuth

SS heeft geen OAuth. Nieuwe AI-clients komen bij geheimen via de MCP-server van MVD met hun
rol, nooit met een SS-token.

## Poortpunt 5: oude koppelvlakken

- **Zelfde API.** `/api/v1/*` via een compatibiliteitslaag met dezelfde methoden, velden,
  statuscodes en foutteksten, dezelfde weigering van een browser-`Origin` en dezelfde grenzen.
  Nieuwe `sas_`- en `sasadm_`-waarden hebben hetzelfde formaat.
- **Zelfde adres.** Na het stoppen van SS opent MVD een tweede luisteraar op precies het oude
  loopbackadres, alleen voor `/api/v1/*`. Een proxyroute voor de oude naam blijft met dezelfde
  apparatenlijst. De mensenpagina's van het oude adres verwijzen door naar de kluispagina van
  MVD.
- **Getest** met dezelfde verzonnen gegevens als punt 1, byte voor byte op de JSON.

## Poortpunt 6: afleveringen

SS verstuurt geen webhooks en heeft geen wachtrijen. Niets te verhuizen.

## Poortpunt 7: gegevens en terugdraaien

**Eerst tellen** (testmachine, alleen aantallen, nooit namen of waarden): mappen, items,
tokens per soort, levend en ingetrokken, met en zonder verloop, beleid met een `none`-regel.

**Overstap** (eerst één keer geoefend met een verzonnen kluis):

1. Schrijfstop: SS stoppen.
2. Consistente kopie met de SQLite-backup-API naar de map van MVD; SHA-256 vastleggen.
3. Dezelfde `vault-master`-credential aan de MVD-unit geven (`LoadCredentialEncrypted=`,
   buiten elke gegevensmap en backup); MVD leest het credentialbestand van systemd (root,
   0400 of 0440) direct.
4. `mvd security import --apply`: zegels controleren, tokens en rechten importeren.
5. De luisteraar van MVD op het oude loopbackadres openen in proefstand: hij antwoordt alleen
   op het verzonnen proeftoken voor deze controle, dus gewone clients blijven bevroren.
6. Afstemming met alleen aantallen en geslaagd/mislukt: zelfde aantallen, elk item te
   ontsleutelen, elk token omgezet, en het proeftoken leest en schrijft in een proefmap via het
   oude adres (daarna gaan proeftoken en proefmap weg).
7. De luisteraar naar de gewone stand: de schrijfstop eindigt.

**Terugdraaivenster: 14 dagen.** Het kluisbestand houdt het SS-formaat, dus waarden die na de
overstap geschreven zijn kan SS al lezen. In het venster schrijft het domein elke
tokenwijziging ook terug in de SS-tabellen met geldige zegels. Terugdraaien: schrijfstop
voor het hele beveiligingsdomein (oude luisteraar, kluispagina en MCP-acties weigeren
schrijven, lopende schrijfacties maken af), een laatste consistente kopie met de
SQLite-backup-API, de luisteraar van MVD op het oude adres sluiten zodat SS het weer kan
openen, die kopie voor SS neerzetten, SS starten, en de schrijvers van MVD voor de
kluis daarna uit laten. Vooraf geoefend, inclusief een token
dat aan MVD-kant is uitgegeven en een dat is ingetrokken. Na 14 dagen zonder terugdraaien gaat
SS uit, wordt de repository gearchiveerd met een verwijzing en stopt het terugschrijven.

**Backups.** Het kluisbestand gaat mee in de backup van MVD (het is al versleuteld); de backup
van de hoofdsleutel blijft apart.

## Bouwvolgorde

1. Dit plan (Codex-review).
2. Kern: `except`-scopes op rechten, als de telling een beleid toont dat ze nodig heeft.
3. Beveiligingsdomein: herschreven kluisopslag, acties, API en kluispagina, met de
   compatibiliteitstests.
4. `mvd security import` en het terugschrijven, geoefend op de testmachine.
5. Overstap op het sein van de beheerder, daarna het venster van 14 dagen.

Elke stap is gevoelig (geheimen en toegang) en krijgt een Codex-review vóór het mergen.
