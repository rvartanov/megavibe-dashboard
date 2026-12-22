# ADR 0020: Bestanden bij een bericht of taak, en een afgeefbak

- Status: aanvaard om te bouwen, 22-12-2026; alle stappen zijn gebouwd
- Issue: #156, overgenomen van de hub
- Bouwt op: [ADR 0003](0003-roles-and-entities.nl.md) (rechten),
  [ADR 0013](0013-entrances-hub-and-wiki.nl.md) (gesprekken, openbare ingangen),
  [ADR 0015](0015-tasks.nl.md) (taken)
- English: [0020-files.md](0020-files.md)

## Context

Een schermafbeelding, een logboek of een document moet mee kunnen met een bericht of een taak,
voor mensen en voor agents. En iemand moet een bestand kunnen afgeven zonder te zien wat anderen
daar achterlieten. Nu plakken mensen tekst of gebruiken ze een andere dienst, buiten de rechten
en de audit van MVD om.

Een bestand is het gevaarlijkste wat MVD zou bewaren: er kan een pagina in zitten die de browser
van de lezer aanvalt, tekst die een agent opdrachten probeert te geven, of iets privés op een
plek die elke nacht wordt gekopieerd.

## Besluit

### A. Wat een bestand is

1. **Een bestand hoort bij één ding**: een bericht, een taak of een afgeefbak. Het heeft een
   naam, een grootte, een herkend type, wie het toevoegde en wanneer. Het verandert nooit: een
   nieuwe versie is een nieuw bestand.
2. **Eén klein onderdeel in core** (`mvd/core/files.py`) bewaart en levert bestanden. Core kent
   geen gesprekken of taken: een domein meldt voor zijn soort ding een **bestandshouder** aan, die
   twee vragen beantwoordt: "mag deze aanroeper het lezen" en "mag deze aanroeper iets toevoegen".

### B. Wie mag lezen

3. **Hetzelfde recht als het bericht of de taak, gecontroleerd bij elk verzoek.** Wie de toegang
   tot het gesprek of het bord verliest, verliest het bestand. Een id of adres kennen geeft niets,
   en een weigering ziet eruit als "geen bestand". Er zijn geen openbare of ondertekende links.
4. **Toevoegen hoort bij schrijven.** Bij een bericht is het recht nodig om in dat gesprek te
   schrijven, bij een taak het recht om die te wijzigen. Geen apart recht om te vergeten.
5. **Eerst uploaden, dan toevoegen.** Een upload is een concept dat alleen de uploader kan lezen.
   Het bericht versturen met het id van het bestand voegt het toe, in dezelfde transactie; een
   concept dat nergens bij komt, verdwijnt na 24 uur.
6. Een **koppeling** naar een bericht of taak elders (ADR 0015) geeft de bestanden nooit door.

### C. Leveren zonder gevaar

7. **Altijd een download, nooit een pagina op het eigen adres van MVD.** Elk bestand gaat eruit
   als `application/octet-stream` met `Content-Disposition: attachment`, `nosniff` en een content
   security policy die niets toestaat en het bestand opsluit.
8. **Eén uitzondering: een afbeelding in de pagina.** Een PNG, JPEG, GIF of WebP, herkend aan de
   eerste bytes en nooit aan de naam, wordt met dat afbeeldingstype geleverd, zodat MVD hem in een
   `<img>` kan tonen. De andere headers blijven, dus het adres openen is nog steeds een download.
   SVG, HTML en PDF zijn altijd alleen een download.
9. **Namen en inhoud zijn onvertrouwde gegevens.** Een naam wordt opgeschoond (geen pad, geen
   stuur- of richtingstekens, hooguit 200 tekens), als tekst getoond en nooit als pad op schijf
   gebruikt. Naam en inhoud komen niet in de audit; daar staan het id, de grootte en het ding waar
   het bij hoort. Een agent krijgt de tekst van een bestand als gegevens, nooit als opdracht.
10. **Geen virusscan, en MVD zegt dat** naast een download van een ander. Een scanner als
    ClamAV vraagt een gigabyte geheugen of meer en vangt weinig van wat op één omgeving is gericht.
    Hij kan er later tussen uploaden en toevoegen bij.

### D. Grenzen

11. Standaard, op de pagina Instellingen: 25 MB per bestand, 10 bestanden per bericht of taak,
    1 GB per persoon of agent en 5 GB in totaal. Een upload stopt ook als er minder dan 10% schijf
    vrij zou blijven. De grens wordt geteld terwijl het bestand binnenkomt, niet overgenomen van
    wat de afzender zegt.
12. Elk type mag: een lijst met toegestane types geeft schijnveiligheid als er op het adres van
    MVD toch niets wordt geopend.
13. **Bewaard tot iemand het weghaalt.** De uploader, of wie het gesprek of bord mag beheren, haalt
    een bestand weg: de inhoud verdwijnt en er blijft een regel met wie dat deed en wanneer. Een
    afgeefbak leegt zichzelf (19). Verder verdwijnt er niets vanzelf; een vol quotum vraagt een
    persoon.

### E. Op schijf en in de back-up

14. **Buiten de database, versleuteld.** De inhoud staat in bestanden met een willekeurige naam
    onder `files/` in de gegevensmap, modus 0600; de rest staat in de database. Elk bestand heeft
    een eigen willekeurige sleutel en is versleuteld met AES-256-GCM in stukken van 1 MB, elk
    gebonden aan het bestand, de plek en of het het laatste is, zodat stukken niet te verwisselen
    of af te knippen zijn.
15. **Een eigen hoofdsleutel**, een systemd-credential `files-master` met dezelfde regels als de
    kluissleutel, die de bestandssleutels inpakt. Het is niet de kluissleutel: een fout in de ene
    opent de andere niet. Zonder de sleutel staan bestanden uit en zegt Instellingen dat. Een
    sleutel in de gegevensmap zou niets beschermen, want de back-up bevat dan allebei.
16. **Back-up: eerst de database, dan `files/`.** Inhoud wordt geschreven vóór de rij die ernaar
    verwijst, en weggehaalde inhoud blijft nog zeven dagen op schijf, dus elke rij in de kopie heeft
    zijn bestand. `mvd files check` vergelijkt die twee en kan een steekproef ontsleutelen, ook op
    een teruggezette kopie. De hoofdsleutel staat elders in de back-up, zoals de kluissleutel.

### F. De afgeefbak

17. Een **afgeefbak** heeft een naam, een regel over waar hij voor is, en ontvangers (een persoon,
    een rol of een groep). Twee acties met de scope `dropbox:<naam>`: `files.drop.send` en
    `files.drop.read`; een derde, `files.drop.manage`, maakt en wijzigt afgeefbakken. Lezen telt
    als een wijziging, zodat een rol die alleen kijkt het niet heeft. De ontvangers van een bak
    zijn wie een melding krijgt; dat geeft geen recht, en ieder moet kunnen lezen.
18. **Eén richting.** Een afzender ziet een ontvangstbewijs van de eigen afgiftes (wanneer, grootte,
    of het is opgehaald), niet opnieuw de inhoud, en niet dat anderen iets achterlieten. De
    ontvangers zien alles. Geen lijst, telling of foutmelding vertelt een afzender iets over de
    afgifte van een ander.
19. Ontvangers horen van een afgifte zoals van een taak (wekken of push, zonder naam of tekst), elke
    download staat in de audit, en een afgifte verdwijnt 30 dagen nadat alle bestanden
    ervan zijn opgehaald. Wat niemand ophaalt, blijft, met een zaak bij de Concierge na 14 dagen.
20. **Alleen mensen en agents met een MVD-account sturen.** Een bak voor buitenstaanders vraagt een
    openbaar uploadadres en is een eigen besluit, geen instelling. Voor een wachtwoord of sleutel
    verwijst de bak naar de kluis.

### G. API en tools

21. `POST /api/core/files` leest de ruwe inhoud als stroom (naam in een header, geen
    formulierlezer), daarna `GET` en `DELETE /api/core/files/{id}`. Berichten en taken
    krijgen een lijst `files`.
22. MCP: `file_add` (inhoud in base64, tot 1 MB), `file_read` (tekst tot 100 kB in delen, een
    afbeelding als afbeelding, anders naam, grootte en het adres om het met het eigen token van de
    agent op te halen), `file_remove`, `dropbox_send` en `dropbox_list`. Dezelfde controles als de
    API.
23. Bestanden staan niet op een openbare ingang, behalve wat MCP geeft, en de
    `/v0`-listener van de hub noemt ze alleen: de hub heeft ze nooit gehad.

## Alternatieven

- **Inhoud in de database.** Eén ding om te back-uppen, maar elke nachtelijke kopie en controle
  sleept dan alle bestanden mee, en een grote schrijfactie houdt al het andere op.
- **Een aparte bestandsdienst of objectopslag.** Nog een login, nog een stel rechten en nog een
  back-up voor een paar gigabyte.
- **Een tweede adres voor onvertrouwde inhoud.** Wat grote sites doen om elk bestand veilig te
  tonen. Dat vraagt een tweede naam en certificaat en inloggen over beide; met alleen downloads is
  het niet nodig. Het is wel de weg als documenten ooit binnen MVD open moeten.
- **Een afgeefbak die de server niet kan lezen** (verzegeld voor de eigen sleutel van de
  ontvanger). Sterker, maar een verloren sleutel kost de bestanden, en een agent of rol heeft geen
  privésleutel om te bewaren. Nu niet.
- **Bestanden na een vaste tijd weghalen.** Houdt de schijf klein, maar kost de schermafbeelding
  onder een oud besluit zonder dat iemand daarvoor koos.

## Gevolgen

- Nog een sleutel om in te stellen, te bewaren en terug te zetten; een installatie zonder die
  sleutel werkt, zonder bestanden.
- De gegevensmap kan 5 GB groeien, en de back-upketen mee.
- Een lek van alleen de gegevensmap of de back-up toont groottes en namen van bestanden, niet de
  inhoud. Namen blijven leesbaar in de database, net als berichttekst.
- Wie mag lezen, kan altijd een kopie bewaren; een bestand weghalen maakt dat niet ongedaan.

## Bouwvolgorde

Elke stap is een eigen pull request; stap 1, 2 en 4 vragen een onafhankelijke review.

1. Core: versleutelde opslag, sleutel, grenzen, concepten, `mvd files check`, headers.
2. Bestanden bij berichten, API, tools en pagina; daarna hetzelfde voor taken.
3. Instellingen (grenzen, status van de sleutel) en de stappen voor back-up en terugzetten in de
   documentatie, met één geoefende terugzetting.
4. De afgeefbak.
