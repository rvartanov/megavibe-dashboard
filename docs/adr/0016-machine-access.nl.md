# ADR 0016: Machinetoegang per rol, uitgevoerd door de eigen agent van de machine

- Status: aanvaard, 22-12-2026 (de beheerder koos 2, "Overal vrij", zie
  [De keuze van de beheerder](#de-keuze-van-de-beheerder); gebouwd in de volgorde hieronder)
- Issues: [#102](https://github.com/rvartanov/megavibe-dashboard/issues/102),
  [#54](https://github.com/rvartanov/megavibe-dashboard/issues/54) (het deel over de tunnel)
- Bouwt op: [ADR 0003](0003-roles-and-entities.nl.md),
  [ADR 0006](0006-central-routes-dns-certificates.nl.md) (de agent haalt op),
  [ADR 0008](0008-focus.nl.md), [ADR 0014](0014-app-and-push.nl.md) (push)
- Wijzigt:
  - ADR 0006 besluiten 1 en 4 ("MVD voert daar nooit een commando uit", "geen vrije commando's"):
    blijft gelden voor `mvd-agent`, niet meer voor de aparte uitvoerder uit deze ADR.
  - ADR 0003 besluit 11: SSH-sleutels, sudo-regels en een tunnel zijn niet nodig (besluiten 1 en 5).
  - ADR 0003 besluiten 6 en 7: bij `ssh` en `root` gelden de modus en de goedkeuring voor het openen
    van een sessie, niet voor elk commando daarin (besluit 7).
  - ADR 0003 besluit 10: MVD controleert een opdracht live als de agent die opeist; de uitvoerder,
    die geen netwerk heeft, controleert de handtekening van MVD van hooguit 60 seconden oud
    (besluiten 3 en 10).
  - ADR 0008: de tunnel naar de machine wordt deze module.
- English: [0016-machine-access.md](0016-machine-access.md)

## Context

De agent die de rol directeur vervult, bereikt de machines nu buiten MVD om: een WebSocket-tunnel
naar elke SSH-server, één langlevende SSH-sleutel, een eigen account en volledige sudo zonder
wachtwoord. MVD kan dat niet zien, begrenzen of beëindigen. Wie die sleutel en het token van de
tunnel heeft, is root op elke machine, ook op productie. De rol overdragen aan een andere aanbieder
betekent een sleutel overdragen.

ADR 0003 besluit 11 geeft de ladder van rechten al (`read`, `files`, `actions`, `ssh`, `sudo`,
`root`). Open zijn het transport, wat `sudo` op de machine betekent en hoe een sessie wordt
vastgelegd. Een dashboard dat rootcommando's op machines kan uitvoeren is ook het meest waardevolle
doelwit van de estate. Daarom zegt deze ADR eerlijk wat er nog geldt als een onderdeel gekraakt is.

## Besluit

### A. Transport

1. **Geen tunnel en geen SSH: de machine haalt haar opdrachten op.** `mvd-agent` praat al met MVD
   via uitgaande HTTPS met een eigen token. Naast het melden krijgt hij een tweede lus die bij MVD
   op **opdrachten** wacht (een lange aanvraag van ongeveer 25 seconden) en de uitvoer terugstuurt.
   Er gaat geen poort open, er komt geen SSH-server aan te pas en er bestaat geen inlogsleutel die
   kan lekken. Een entiteit gebruikt dit via de MCP-server van MVD, dus elke aanbieder die MCP
   spreekt kan de rol vervullen. Het recht houdt de naam `system.machine.ssh` ("een shell als de
   eigen gebruiker van de rol").
2. **Twee programma's op de machine, zodat het programma met netwerk geen macht heeft.**
   - `mvd-agent` (bestaat): eigen gebruiker zonder rechten, praat met MVD, is hier alleen koerier.
   - `mvd-agent-runner` (nieuw, "de uitvoerder"): draait als root, heeft geen netwerk, luistert op
     een lokale socket die alleen de gebruiker van `mvd-agent` mag openen, en voert opdrachten uit.
   De uitvoerder is een aparte unit die een beheerder bewust installeert. Een machine zonder
   uitvoerder kan alleen melden, zoals nu.
3. **De uitvoerder vertrouwt een handtekening, niet de koerier.** MVD tekent elke opdracht met een
   Ed25519-sleutel die nergens anders voor dient; de publieke helft wordt bij de installatie op de
   machine vastgezet en alleen daar met de hand gewijzigd. De uitvoerder voert een opdracht alleen
   uit als dit allemaal klopt: de handtekening is goed; de opdracht noemt deze machine; ze is
   hooguit 60 seconden geleden getekend, met 5 seconden speling voor de klok; haar nummer is hoger
   dan het vorige (bewaard in een lokaal bestand, geschreven voordat het commando start); ze noemt de
   controlesom van het huidige beleid van de machine en, bij een actie, van het actiebestand; en het
   beleid staat het toe. Al het andere wordt geweigerd en gemeld.
   Een gestolen agenttoken of een gekraakte koerier kan geen opdracht maken of wijzigen. Wel kan hij
   opdrachten vertragen of weglaten, en lezen of vervalsen wat er terugkomt. Door de controlesommen
   kan hij MVD geen milder beleid of mildere actie tonen dan wat er echt draait.
4. **De machine heeft het laatste woord.** `/etc/mvd-agent/policy.toml`, van root en alleen op de
   machine te wijzigen, begrenst wat welke toekenning in MVD daar ook kan:

   ```toml
   [role.director]
   account = "mvd-r-director"                   # maakt de uitvoerder; nooit een bestaand account
   allow = ["actions", "ssh", "sudo", "root"]
   max_minutes = 60                             # de langste sessie
   ```

   Zonder het bestand mag er niets. MVD toont het beleid per machine en kan het niet wijzigen. Het
   beleid bindt niemand die al root op de machine is: een rol `root` geven betekent haar die machine
   toevertrouwen.

### B. De ladder op de machine

5. **Wat elk recht doet.** Elk recht is een eigen actie met risico `risky`, op exacte naam toegekend
   en met een modus (`free`, `report` of `approve`). Het ene recht geeft nooit het andere.

   | Recht | Op de machine |
   |---|---|
   | `system.machine.read` | De melding van de agent: toestand, controles, diensten. Bestaat; voert niets uit op verzoek. |
   | `system.machine.actions` | Een actie van de lijst van de machine (besluit 6) uitvoeren die `actions` vraagt. |
   | `system.machine.ssh` | Elk commando als het eigen account van de rol. `sudo`, `su` en andere set-user-id-programma's werken niet (`NoNewPrivileges`). |
   | `system.machine.sudo` | Een actie van dezelfde lijst uitvoeren die `sudo` vraagt: de zware, zoals pakketten bijwerken of productie herstarten. |
   | `system.machine.root` | Elk commando als root, alleen binnen een sessie (besluit 7). |

   `system.machine.files` (alleen genoemde mappen) wacht tot een rol wel bestanden maar geen `ssh`
   nodig heeft: voor een rol met `ssh` begrenst het niets. Het krijgt dan een eigen ontwerp. Nu al vast
   (22-12-2026): alleen mappen die het beleid van de machine noemt, geen koppeling of schijf daarbuiten,
   en nooit sleutels (SSH, GPG, API), wachtwoordkluizen, kluisgegevens, gezondheidsgegevens of
   back-ups, ook niet als een genoemde map die bevat.

   **Er worden geen sudo-regels geschreven.** De uitvoerder start het commando zelf als root of als
   het account van de rol. Er kan dus niets in `/etc/sudoers.d` fout staan, vergeten worden of
   achterblijven.

   **Altijd voor een rol, altijd voor een genoemde machine.** Deze rechten werken alleen met een
   scope `machine:<naam>`: een toekenning zonder scope geeft geen opdracht, anders dan elders in
   MVD. Alleen een entiteit die via een toewijzing handelt krijgt opdrachten; een persoon die als
   zichzelf handelt niet, dus een gestolen sessie of token van de beheerder opent op zichzelf geen
   machine.
6. **Acties zijn bestanden op de machine, geen tekst uit MVD.**
   `/etc/mvd-agent/actions.d/<naam>.toml` (van root) geeft: het vaste programma met argumenten, de
   parameters met elk de toegestane tekens of een lijst toegestane waarden, het account waaronder de actie
   draait, het recht dat ze vraagt (`actions` of `sudo`) en een tijdslimiet. Er is geen shell en de
   omgeving ligt vast. Een parameter wordt in zijn geheel vergeleken en begint nooit met `-`. Een
   opdracht noemt een actie en haar parameters; wat niet past wordt geweigerd. MVD toont de lijst per
   machine. Een nieuwe actie is een wijziging op de machine, beoordeeld als code. Die beoordeling
   gaat na dat het account van een rol niets kan schrijven wat de actie uitvoert of laadt; voor het
   programma en de mappen erboven controleert de uitvoerder dat zelf.
7. **Een sessie gaat één keer open en wordt dan gebruikt.** Voor `ssh` en `root` vraagt de entiteit
   een sessie: machine, recht, reden en duur. Dat verzoek is de rechtencontrole met de modus van de
   toekenning, dus bij `approve` keurt een persoon één keer goed, niet per commando, en ziet precies
   deze vier dingen. Een sessie duurt hooguit 60 minuten, of korter als het beleid dat zegt. Ze hoort
   bij één entiteit in één toewijzing, en een machine heeft hooguit één rootsessie tegelijk. Er is
   geen aparte opening: elk getekend commando draagt zijn sessie bij zich, met begin en eind. De
   uitvoerder toetst de duur aan zijn beleid en beëindigt het commando aan het eind van de sessie,
   op zijn eigen klok, ook als MVD onbereikbaar is. (Gewijzigd bij het bouwen, 22-12-2026: zo houdt
   de machine geen sessiestand bij die van MVD kan afwijken.)
8. **Elke rol heeft een eigen account** op de machine, gemaakt door de uitvoerder onder de naam uit
   het beleid: geen wachtwoord, geen inlogshell, geen SSH, geen eigen timers of cron. De uitvoerder
   weigert een naam die al bestaat en die hij niet zelf maakte. Elk commando draait in een eigen
   tijdelijke systemd-unit, met een limiet op tijd en geheugen, en wat bij het einde van het
   commando nog in de unit zit wordt gestopt. Het account zit vanaf het begin op slot en wordt nooit
   verwijderd, zodat het nummer niet opnieuw wordt gebruikt. (Toegevoegd 23-12-2026: het beleid kan
   elke agent van een rol binnen dat ene account een eigen map, `/tmp`, poorten en aantal opdrachten
   geven. Zo zitten ze elkaar niet in de weg; het is geen muur ertussen. Een account per agent viel
   af: dat is meer dan nodig.)

### C. Gebruik, einde en vastlegging

9. **De MCP-tools:** `machine_list`, `machine_actions`, `machine_action_run`,
   `machine_session_open`, `machine_run`, `machine_output` en `machine_stop`. `machine_run` wacht
   hooguit 50 seconden op het resultaat en geeft anders een nummer om later op te vragen. Er is geen
   interactieve terminal: een commando krijgt zijn invoer vooraf, in zijn eigen tekst (een heredoc). MVD krijgt ook geen terminalpagina
   (ADR 0008); een persoon gebruikt de eigen SSH-toegang, waar deze ADR van afblijft.
10. **Controle op het laatste moment.** De agent eist een opdracht op vlak voor de uitvoering. In die
    ene transactie controleert MVD opnieuw of entiteit, toewijzing, toekenning en sessie nog gelden,
    markeert de opdracht als gebruikt, schrijft de auditregel en tekent dan pas. Een recht dat een
    seconde geleden eindigde geeft dus geen opdracht, en niets draait zonder dat het eerst is
    vastgelegd. Opdrachten van één machine worden één voor één opgeëist, zodat hun nummers op volgorde
    aankomen.
11. **Beëindigen.** Een toekenning, toewijzing, entiteit of sessie beëindigen geeft vanaf dat moment
    geen nieuwe opdrachten, en stopt een lopend commando bij het volgende contact van de agent
    (normaal binnen een halve minuut). Heeft de agent geen contact, dan loopt een commando door tot
    zijn eigen tijdslimiet (10 minuten tenzij gevraagd, hooguit 60) en nooit langer dan het einde van
    zijn sessie; het resultaat wacht op de machine en komt later. Zo kan MVD ook zelf langs deze weg
    worden bijgewerkt.
    **Alles stoppen** op de pagina Machines beëindigt alles op elke machine; elke persoon en de
    Concierge mogen erop drukken. Weer starten is een eigen recht met risico `risky` dat alleen een
    persoon kan gebruiken. Op de machine doet `mvd-agent-runner stop` hetzelfde zonder MVD.
12. **Wat wordt vastgelegd, en waar.**
    - De **auditketen** krijgt per sessie en per opdracht: rol, entiteit, machine, recht, sessie,
      tijd, een controlesom van het commando en de uitkomst. Geen tekst van commando's, want de keten
      is nooit op te schonen.
    - Het **sessielog** in MVD bewaart de reden (wie goedkeurde staat in de keten), en per commando de tekst, begin,
      eind, exitcode, en de grootte en controlesom van de uitvoer, een jaar lang. Waarden die op
      geheimen lijken worden afgedekt. Lezen is een eigen recht, `system.session.read`.
    - De **uitvoer** blijft 30 dagen op de machine, in een map die alleen root kan lezen. MVD geeft
      haar door aan de entiteit en vergeet haar na 10 minuten, zodat privégegevens van een machine
      zich niet ophopen in MVD en de back-ups.
    Een opdracht zonder resultaat na haar tijdslimiet wordt een zaak voor de Concierge.
13. **Tekst wordt nooit een recht.** Uitvoer en redenen zijn gegevens van buiten. Wie goedkeurt, ziet
    de reden gemarkeerd als eigen woorden van de entiteit.
14. **Geheimen gaan niet in commando's.** Een actie die een geheim nodig heeft, leest het op de
    machine. MVD een geheim aan één commando laten geven (`security.secret.use`) is een latere stap met
    een eigen ontwerp.

## De keuze van de beheerder

Wat de rol directeur waar mag. **Gekozen op 22-12-2026: 2, "Overal vrij".** De rest van deze ADR
blijft bij elke keuze gelijk, en het is later per machine te wijzigen.

| | Ontwikkelmachine | Thuisserver en productie |
|---|---|---|
| **1. Tik waar het telt** | alles, ook root: `report` | acties en `ssh`: `free`; `sudo`: `report`; root: `approve`, één tik per sessie van hooguit 60 minuten |
| **2. Overal vrij** (gekozen) | alles: `report` | alles: `report`, ook root |
| **3. Overal een tik voor root** | als 1, maar root: `approve` | als 1 |

Het voorstel was 1: op de ontwikkelmachine staat niets dat niet weg mag, op de andere twee staan
productie en de onvervangbare gegevens. Het verschil tussen 1 en 2: bij 2 is wie de verbinding van de
directeur overneemt root op productie, zoals nu; bij 1 heeft die nog de tik van de beheerder nodig.
De beheerder koos 2 en wist dit. Wat er bij 2 overblijft: `report` meldt de beheerder elke
root-sessie en elke actie, "Alles stoppen" beëindigt ze, en het beleid op een machine kan `root`
weglaten. Andere rollen krijgen niets tot de beheerder het toekent.

## Waar dit niet tegen beschermt

- **MVD zelf overgenomen.** Wie de MVD-server beheerst, kan opdrachten tekenen en op elke machine
  doen wat het beleid daar toestaat, bij alle drie de keuzes. Dat is niet slechter dan de sleutel van
  nu, maar ook niet beter. Wat het begrenst: het beleid op de machine (`root` daar weglaten), dat MVD
  alleen op het privénetwerk bereikbaar is, en de kopie van de audit buiten MVD. Een tweede bewijs dat
  de machine zelf controleert zonder MVD te vertrouwen (bijvoorbeeld een eenmalige code waarvan alleen
  de machine en de telefoon van de beheerder het geheim kennen) kan later aan het beleid worden
  toegevoegd, in een eigen ADR. Een passkey doet dat niet: die tekent wat de pagina van MVD voorlegt.
- **Een rol met `root`** kan de uitvoerder, het beleid en de logs van die machine wijzigen, en dingen
  starten die de sessie overleven. Wat MVD eerder vastlegde blijft staan.
- **Het recht `ssh` reikt verder dan bestanden.** Het account van de rol kan praten met diensten op de
  machine die geen aanmelding vragen (bijvoorbeeld een lokale beheerpoort) en als die machine met het
  privénetwerk. Zulke diensten worden per machine nagelopen en afgeschermd voor de overstap.
- **Een misleide assistent** kan alles doen wat de rol mag in modus `free` of `report`.
- **Agents die onder het eigen account van een persoon draaien** op de ontwikkelmachine vallen buiten
  deze ADR en houden de toegang van die persoon.

## Overwogen alternatieven

- **De tunnel en SSH houden, met kortlevende SSH-certificaten van MVD.** Bekende middelen en een echte
  terminal. Maar elke entiteit heeft dan een SSH-client en een tunnelprogramma nodig, wat gehoste
  assistenten niet hebben; de entiteit houdt zelf de toegang vast, tegen ADR 0003 besluit 11 in; en
  commando's worden alleen op de machine vastgelegd, waar root ze kan wijzigen.
- **MVD logt in via SSH met sleutels uit de kluis.** De entiteit krijgt geen sleutel, maar elke machine
  heeft een open SSH-poort voor MVD nodig en kan minder fijn begrenzen wat de sleutel doet.
- **SSH van het product van het privénetwerk zelf.** Weinig te bouwen, maar een tweede plek die bepaalt
  wie wat mag, zonder rollen, modi of goedkeuringen.
- **Sudo-regels per niveau.** Regels op vrije commando's zijn makkelijk te omzeilen via argumenten, en
  ze overleven het recht als een synchronisatie mislukt. De actielijst komt ervoor in de plaats.

## Gevolgen

- MVD bewaart één sleutel extra, voor opdrachten, in een privébestand buiten de database en de
  back-ups daarvan. Lekt die, dan moet op elke machine met de hand een nieuwe publieke helft komen; tot
  dan staan de uitvoerders stil.
- Ligt MVD plat, dan heeft geen enkele rol machinetoegang. De eigen SSH-toegang en console van de
  beheerder blijven de weg naar binnen en worden nooit door MVD beheerd.
- De uitvoerder is de gevoeligste code van het project: klein, getest, bij elke wijziging onafhankelijk
  beoordeeld, met de hand geïnstalleerd uit een release.
- `mvd-agent` gebruikt alleen de standaardbibliotheek; de uitvoerder heeft één bibliotheek nodig om
  handtekeningen te controleren (`cryptography`, net als MVD), vastgezet in een extra die alleen
  een machine met een uitvoerder installeert.

## Bouwvolgorde

Elke stap is een eigen kleine pull request met een onafhankelijke beveiligingsreview. Geen ervan
verandert de toegang die er nu is.

1. Kern van de uitvoerder: vorm van een opdracht, handtekening, nummers, beleid, acties. Nog op geen
   enkele machine.
2. De kant van MVD: rechten, opdrachten, opeisen, audit, sessielog, alles stoppen; de tweede lus van de
   agent.
3. MCP-tools en de machinepagina (beleid, acties, sessies, log).
4. Sessies, `ssh` en `root`.
5. Proef op de ontwikkelmachine, naast de toegang van nu.
6. Overstap, machine voor machine, elk op het akkoord van de beheerder: twee weken naast elkaar, daarna
   verdwijnen de oude sleutel, de accountrechten en de tunnel van die machine. Productie als laatste.

**Terug:** tot stap 6 hangt er niets van af: stop en verwijder de uitvoerder. Na de overstap van een
machine: de eigen toegang van de beheerder, waarmee de oude tunnel terug kan, met een nieuwe sleutel.
