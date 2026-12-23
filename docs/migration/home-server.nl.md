# Plan: MVD en de kluis naar de thuisserver

[English](home-server.md)

Status: voorgesteld (issue #98). De beheerder besloot op 20-12-2026 dat MVD en de kluis op
termijn van de productieserver op internet naar de server thuis gaan, alleen bereikbaar over
het privénetwerk. Deze pagina is het plan en het draaiboek. Namen zijn verzonnen: `prod-host`,
`home-host`, `mvd.example.test`. De verhuizing zelf is een stap van de beheerder, met een
uitdrukkelijk ja; door deze pagina te mergen gebeurt er niets. De Engelse versie is leidend
bij verschil.

## Wat verandert er en wat niet

- **Verhuist:** de database, de kluis met de sleutel, de timers (bewaking, toezicht, exports,
  backupkopie) en de ingangen voor oude clients. Ook wat buiten die mappen ligt: de
  instellingen onder `/etc` (register, mailinstellingen, wachtwoordbestanden), wijzigingen aan
  units die alleen op de server bestaan (`systemctl cat` toont ze), elk bestand dat een
  instelling `*_KEY_FILE` of `*_PASSWORD_FILE` noemt, de lijst met apparaten van oude
  kluisclients en de deploy key van de dagelijkse export.
- **Blijft gelijk:** elk adres, elke passkey, elk wachtwoord, token, recht, elke
  OAuth-koppeling, uitgever en pushaanmelding. Die hangen aan de namen en aan de gegevens, en
  beide gaan ongewijzigd mee.
- **Blijft op `prod-host`:** de andere diensten daar, de `mvd-agent` van die machine en de
  openbare agent-ingang als de beheerder die houdt (besluit 3). Geen kluisgegevens, database of
  sleutel.

Dit vervangt besluit 1 van [het productieplan](production.nl.md) (MVD op de productieserver).
Dat plan koos de productieserver omdat bewaken vanaf een thuislijn misgaat als de lijn
wegvalt; besluit 2 hieronder geeft daar antwoord op.

## Besluiten

1. **Eén installatie, één schrijver.** De database en de kluis staan nooit op twee machines
   open om te schrijven. Bij de verhuizing zijn de oude units gestopt en gemaskeerd (`mask`)
   voordat de nieuwe starten. Uitschakelen is niet genoeg: een installatiescript waarmee je ook
   bijwerkt, schakelt ze weer in en start ze.
2. **De bewaking meet vanaf thuis, en een wacht buitenshuis merkt het als thuis weg is.**
   Controles draaien waar de database staat. Twee dingen vangen de thuislijn op:
   - `home-host` meldt zich om de paar minuten bij een dodemansknop buitenshuis, zoals
     `prod-host` nu doet, en die dienst mailt als de melding uitblijft. Dat werkt als de lijn,
     de stroom of MVD zelf weg is. Alleen `/health` is niet genoeg: de melding gaat pas uit als
     ook de timer van de bewaking actief is en de laatste ronde goed ging. Elke machine heeft een
     eigen wacht en een eigen meldadres.
   - Controles van openbare sites falen samen als alleen de thuislijn weg is. Tot de bewaking
     dat zelf herkent, leest de beheerder "thuis is weg" plus veel fouten als één probleem. Of
     MVD daarvoor moet veranderen, blijkt uit de oefening (zie Open).
3. **De openbare agent-ingang: een keuze voor de beheerder.** Diensten buiten het privénetwerk
   bereiken `/mcp` en het aanmelden daarvoor via een openbare naam op `prod-host`. Keuzes:
   - **Houden op `prod-host`** (voorstel). De proxy daar geeft dezelfde korte lijst paden over
     het privénetwerk door aan `home-host`. De thuisserver opent niets naar internet.
     `home-host` neemt die naam alleen aan van het privéadres van `prod-host`, op de eigen
     openbare ingang van MVD ([een openbare ingang](../connect-ai.md)). De proxy's laten de
     openbare naam in `Host` staan, want daar komt de uitgever van tokens vandaan, en geven het
     echte adres van de beller door; elk vertrouwt alleen de stap ervoor. Anders ziet MVD voor
     iedereen hetzelfde adres, en remmen verkeerde tokens van een vreemde elke agent af. Wat open
     blijft: wie `prod-host` overneemt, kan de tokens en antwoorden lezen die
     daarlangs gaan. Die rollen krijgen daarom geen kluisrechten die ze kunnen missen.
   - **Sluiten.** Vanaf internet bereikt niets MVD nog. AI-diensten die niet op het
     privénetwerk zitten, raken hun koppeling kwijt.
4. **De kluissleutel reist nooit samen met de kluis en zit in geen enkele backup.** Hij gaat
   apart naar `home-host`, uit de eigen wachtwoordbeheerder van de beheerder of over een
   versleutelde verbinding die geen bestand achterlaat, en staat daar als versleutelde
   systemd-credential.
   **Kijk eerst de backup na:** een credential die met de sleutel van de machine is
   versleuteld, gaat open met `/var/lib/systemd/credential.secret`. Een backup met `/etc` en
   heel `/var/lib` bevat dan de kluis, de versleutelde sleutel én de sleutel daarop. Verzegel de
   credential met de TPM (`systemd-creds encrypt --with-key=host+tpm2`; `systemd-analyze has-tpm2`
   moet eerst `yes` zeggen, `partial` betekent dat er iets ontbreekt, zoals een bibliotheek), of
   laat `credential.secret` buiten de backup. Na een herinstallatie komt de sleutel uit de
   wachtwoordbeheerder.
5. **Veertien dagen om terug te gaan**, zoals in het productieplan. De oude kopie op
   `prod-host` gaat alleen eerder weg als de beheerder dat zegt.

## Voor de verhuizing

Klaar betekent dat dit allemaal waar is. Het kan zonder de draaiende installatie aan te raken.

- [ ] Aanmelden met wachtwoord en mail werkt (issue #5), en de beheerder heeft de kluissleutel
      buiten beide machines en heeft die geprobeerd:
      `mvd backup verify --vault KOPIE --key-file BESTAND`.
- [ ] `home-host` heeft de systeemgebruiker `mvd`, eigen mappen (0700) voor gegevens, kluis en
      backupkopieën, en genoeg vrije ruimte.
- [ ] De versie die op `prod-host` draait, op dezelfde commit, uit het lockbestand. Bijwerken
      doe je op een andere dag.
- [ ] De units van `prod-host`, met dezelfde afscherming, geïnstalleerd en **niet
      ingeschakeld**: de server, de kluissleutel, bewaking, toezicht, exports en de backupkopie.
      Units en instellingen zijn regel voor regel vergeleken, en elk verschil heeft een reden:
      een pad, een luisteradres, of besluit 3 (openbare ingang, vertrouwde proxy).
- [ ] De kluissleutel staat als credential op `home-host`, verzegeld met de TPM (besluit 4), en de
      unit ervan geeft gebruiker `mvd` een sleutel van 32 bytes in een `tmpfs` met `noswap`. MVD
      start ook zonder ([ADR 0024](../adr/0024-vault-after-restart.nl.md) besluit 1).
- [ ] De dagelijkse export heeft een nieuwe deploy key op `home-host`; de oude wordt na de
      verhuizing ingetrokken.
- [ ] De proxysite voor `mvd.example.test` alleen op het privéadres, met een certificaat via
      een DNS-controle, en met de beveiligingskoppen, de grens op de grootte en het streamen
      (`/mcp`, Server-Sent Events) van de huidige.
- [ ] De lokale ingang ([thuis inloggen zonder internet](../sign-in.md#at-home-without-internet)):
      een vast adres op het thuisnetwerk, een certificaat ervoor, `--local-origin` in de unit, en
      de cookies van MVD uit verzoeken naar de andere poorten gehaald. De beheerder heeft een
      wachtwoord en een authenticator-app, en is daar ingelogd terwijl de internetkabel eruit was.
- [ ] De firewall laat het privénetwerk bij de proxy, en niemand bij de loopbackpoorten.
      Houdt besluit 3 de agent-ingang, dan komt alleen `prod-host` bij die poort.
- [ ] `home-host` heeft een eigen wacht buitenshuis. De units van MVD kunnen tijdens de
      verhuizing uit de wacht van `prod-host`, anders meldt die voor altijd een fout.
- [ ] Controles die een loopbackadres meten of iets waar alleen `prod-host` bij kan, staan op een
      lijst en hebben een andere weg (de `mvd-agent` daar, of een adres op het privénetwerk).
- [ ] Uitgaand vanaf `home-host`: mail, de DNS-aanbieder, GitHub, web push en de wacht
      buitenshuis. Een aanbieder die de sleutel alleen van bekende adressen aanneemt, kent het
      nieuwe adres.
- [ ] De lijst van alles wat MVD op adres aanroept in plaats van op naam is leeg: agents,
      gezondheidscontroles, doorgestuurd aanmelden van andere proxy's, kluisclients, de
      backuptaak. Zoek ook naar namen die aan een adres vastzitten (`--resolve`, hosts-bestanden),
      zoals in een timer die op `prod-host` het token van een agent vernieuwt.
- [ ] De backup van `home-host` bevat de nieuwe mappen en volgt besluit 4. De paden van
      MVD kunnen uit de taak die kopieën van `prod-host` ophaalt; de taak blijft voor de andere
      diensten daar. De controle op de leeftijd van de kopieën van MVD verhuist mee.
- [ ] Het DNS-record van `mvd.example.test` heeft al een dag een korte levensduur (300
      seconden).

## Oefenen

Op `home-host`, met de kopieën van afgelopen nacht, op een andere loopbackpoort, zonder timers.
De kopie bevat echte pushaanmeldingen, webhooks en mailinstellingen: start hem in een
netwerkruimte zonder weg naar buiten, zodat hij niemand kan wekken of mailen.

1. Controleer de kopieën: `mvd backup verify --database KOPIE --vault KOPIE --key-file BESTAND`.
2. Start `mvd serve` op de kopie. Vergelijk met productie: het aantal mensen, agents, rechten,
   mappen en items, de open incidenten, en de kop van de auditketen tot het moment van de kopie.
3. Met een token over loopback: `GET /api/core/me`, het menu, een lijst van kluismappen, en één
   waarde die voor deze test in de kluis is gezet.
4. Hebben andere machines diensten met doorgestuurd aanmelden: stuur zo'n verzoek door beide
   proxy's naar een invaller op `home-host` die alleen de koppen toont. MVD leest het
   oorspronkelijke adres uit `X-Forwarded-Host`, en een tweede proxy die de eerste niet
   vertrouwt, vervangt dat; MVD zou dan 403 antwoorden.
5. Stop hem, kopieer de gegevens op dezelfde manier terug naar een losse map op `prod-host`,
   controleer ze daar en meet de tijd van beide richtingen.
6. Verwijder beide losse kopieën en elk sleutelbestand dat hiervoor is gemaakt. Schrijf de tijden op en wat er afweek.

## De verhuizing

Kies een rustig uur buiten het backupvenster. Verwachte stilstand: een paar minuten.

| # | Waar | Stap | Goed als |
|---|---|---|---|
| 1 | MVD | Zeg het tegen de mensen en agents. Geen open goedkeuringen, geen gepauzeerde machinewijziging | de pagina's leeg zijn |
| 2 | `prod-host` | Stop en maskeer de timers en daarna de server; laat de unit van de kluissleutel nog draaien. Haal MVD daar uit de wacht | niets op die poorten luistert; geen `mvd`-proces |
| 3 | `prod-host` | Kopieer database en kluis met de backup van SQLite, noteer de SHA-256 en controleer de kopieën als gebruiker `mvd` met de sleutel in het geheugen. Stop en maskeer daarna de unit van de kluissleutel | `mvd backup verify` goed is; het laatste nummer van de auditketen genoteerd is |
| 4 | beide | Kopieer over het privénetwerk naar de lege mappen op `home-host` | dezelfde SHA-256; eigenaar `mvd`, 0600 |
| 5 | `home-host` | Start de unit van de kluissleutel, draai `mvd backup verify` als gebruiker `mvd` met de sleutel in het geheugen, start dan de server | `/health` antwoordt, zelfde versie |
| 6 | DNS | Wijs `mvd.example.test` en elke andere naam van deze MVD (oude kluisnaam, oude bewakingsnaam) naar `home-host` | beide machines en de telefoon het nieuwe adres zien |
| 7 | `prod-host` | Als besluit 3 hem houdt: de openbare agent-ingang geeft door aan `home-host` | `/mcp` daar om aanmelden vraagt; elk ander pad 404 geeft |
| 8 | `home-host` | Schakel de timers in | Instellingen › Achtergrondwerk geen probleem toont |
| 9 | alles | De controles hieronder | alles goed is, anders terug |

**Controles direct erna:**

- [ ] De beheerder meldt zich aan met een passkey op de telefoon, en met wachtwoord en tweede
      stap op een computer.
- [ ] De pagina Kluis opent en toont de testwaarde; een oude kluisclient krijgt die ook.
- [ ] Een testmail en een testpush komen aan.
- [ ] Elke machine meldt zich binnen een paar minuten weer (`mvd-agent` vindt het nieuwe adres
      op naam).
- [ ] Een agent gebruikt een tool via MCP; een OAuth-koppeling vernieuwt zichzelf na 15 minuten.
- [ ] Een dienst met één keer aanmelden opent, ook een met doorgestuurd aanmelden.
- [ ] De bewaking meet; stop de timer even en kijk of de wacht buitenshuis het merkt.
- [ ] Van buiten het privénetwerk antwoordt `mvd.example.test` niet.
- [ ] Het auditlog gaat door op dezelfde keten: `mvd audit verify DATA/mvd.db` is goed, en de
      regel die bij stap 3 is genoteerd, staat er nog.

**Na 48 uur** zonder problemen: een backup die `home-host` 's nachts maakte, is terug te zetten
en komt door `mvd backup verify`, en de dagelijkse export loopt. De oude installatie en gegevens
blijven gestopt en gemaskeerd op `prod-host`.

**Na 14 dagen, als de beheerder het zegt:** verwijder van `prod-host` de gegevens, kluis,
backupkopieën, versleutelde kluissleutel, units, instellingen, wachtwoordbestanden,
apparatenlijst, checkout, proxysites en logs van MVD, en trek de oude deploy key in. Een
certificaat dat andere sites ook gebruiken, blijft. De backups die van `prod-host` zijn gemaakt,
bevatten de kluis en de versleutelde sleutel daarvan tot ze verlopen. Vanaf dan staat elke kopie
in één huis: de beheerder aanvaardt dat, of regelt eerst een versleutelde kopie elders. Een bestand wissen
op een
gehuurde schijf bewijst niet dat het weg is, en `prod-host` had de kluissleutel: of de
machtigste geheimen in de kluis dan vervangen worden, kiest de beheerder.

## Teruggaan

- **Voor stap 6:** stop en maskeer de server op `home-host`, haal het masker van de units op
  `prod-host` en start ze. Er gaat geen werk verloren, want niemand kon erbij. Wekberichten en
  pushes die klaarstonden, kunnen twee keer komen: de server thuis verstuurt ze zodra hij start.
- **Na stap 6, binnen 14 dagen:** de verhuizing andersom. Stop en maskeer eerst
  `home-host`, kopieer de
  database en de kluis terug, controleer ze, start `prod-host` met dezelfde versie en zet de
  namen terug. Alles wat intussen is gemaakt, gaat mee.
- **`home-host` is stuk en onleesbaar:** zet de laatste nachtelijke backup terug op `prod-host`.
  Wat sinds die nacht is gemaakt, is weg; de beheerder hoort om welke uren het gaat. Alleen als
  er zo'n backup niet is, start de gestopte kopie op `prod-host`.
- Start `prod-host` nooit zolang `home-host` nog kan draaien: twee installaties zouden allebei
  agents wekken, mailen en wijzigingen in de kluis aannemen. Is `home-host` niet te bereiken,
  neem dan eerst de toegang van die machine tot het privénetwerk weg.

## Wat de beheerder moet weten

- Is het internet thuis weg, dan zijn MVD en de kluis van buiten niet te bereiken. Thuis werken
  ze nog over het privénetwerk, zolang namen worden gevonden.
- Programma's elders die bij de start een geheim uit de kluis halen, hebben de lijn nodig. Geef
  die een eigen kopie als systemd-credential, zodat een herstart van `prod-host` nooit op thuis
  wacht.
- Diensten op `prod-host` met één keer aanmelden vragen het aan MVD: aanmelden daar wacht dus
  ook op thuis.
- Bij stroomuitval thuis stopt MVD. Het moet na een herstart vanzelf starten, zonder mens. De
  kluis op slot laten starten verandert dat: [ADR 0024](../adr/0024-vault-after-restart.nl.md).

## Open

- **Besluit 3** (de openbare agent-ingang houden of sluiten) is aan de beheerder.
- **Thuislijn weg:** moet de bewaking controles van openbare sites inhouden zolang de eigen lijn
  weg is (een controle die dat laat zien, en "onbekend" in plaats van "mislukt")? Dat blijkt uit
  de oefening.
- **Volgorde met de hub:** zet niet in dezelfde week de hub over naar MVD en MVD naar
  `home-host`. Het adres van de hub is openbaar, dus gaat de hub eerst, dan geldt besluit 3 ook
  daarvoor.
