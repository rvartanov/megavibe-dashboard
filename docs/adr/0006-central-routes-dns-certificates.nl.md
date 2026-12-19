# ADR 0006: Routes, DNS en certificaten centraal beheerd, uitgevoerd door de machine-agent

- Status: aangenomen, 19-12-2026 (akkoord van de beheerder; gebouwd in de volgorde hieronder)
- Bouwt op: [ADR 0001](0001-mvd-monorepo.nl.md) besluit 10 (mvd-agent),
  [ADR 0003](0003-roles-and-entities.nl.md) (rollen, rechten, risicovolle acties),
  het [systeemdomein](../domains/system.md) (de herschrijving van Laddy)
- Verandert: het model van het systeemdomein "MVD draait een eigen Caddy op de eigen machine"
- English: [0006-central-routes-dns-certificates.md](0006-central-routes-dns-certificates.md)

## Aanleiding

Het ontwerp van de beheerder (19-12-2026): Laddy in MVD is het beheer van DNS, routes en
certificaten voor de hele estate. De lokale Caddy op elke machine blijft. De mvd-agent op elke
machine vertelt MVD wat die Caddy serveert, en MVD wijzigt de lokale configuratie via de agent:
MVD → agent → lokale Caddy.

Het systeemdomein zoals het nu gebouwd is beheert alleen een eigen Caddy, op de machine waar MVD
draait, en raakt een systeem-Caddy nooit aan. De productie-installatie draait MVD achter de
eigen proxy van de server, en de andere machines (de thuisserver, de ontwikkeldesktop) hebben elk
een eigen proxy. Het huidige model bereikt dus geen van de routes die ertoe doen.

## Besluit

1. **MVD houdt de gewenste stand bij; de machine voert hem uit.** Het systeemdomein houdt per
   machine de routes bij die het beheert (host, pad, poort van de dienst, transport,
   toegangstype, Tailscale-poort), met de revisie, het terugzetpunt, de intenties en de pauze die
   er nu zijn. Elke machine draait `mvd-agent`, die de gewenste stand toepast op de lokale Caddy
   en terugmeldt wat er echt geserveerd wordt. MVD logt nooit in op een machine en voert daar
   nooit een commando uit.
2. **De agent haalt op; op de machine luistert niets.** De agent maakt verbinding met MVD over
   HTTPS op het privénetwerk met een eigen token (een principal per machine, rol
   `machine-agent`, beperkt tot `machine:<naam>`). Hij wacht met long-polling op een nieuwe
   revisie, zodat een wijziging binnen seconden aankomt. Het token bereikt alleen de gewenste
   stand en meldingen van de eigen machine; het kan andere machines, de kluis of andere domeinen
   niet lezen. Aanmelden: de beheerder maakt de machine aan in MVD, krijgt een eenmalige
   aanmeldcode en draait `mvd-agent enrol` op de machine, die het token opslaat in een bestand
   dat alleen de agent-gebruiker kan lezen.
3. **De lokale Caddy blijft, en maar één deel ervan is van MVD.** De eigen Caddyfile van de
   machine importeert één bestand dat van de agent is (bijvoorbeeld `import mvd.d/*.caddy`); al
   het andere blijft met de hand geschreven en wordt door de agent nooit gewijzigd. Een wijziging
   gaat zo: kandidaatbestand → `caddy validate` op de hele configuratie → atomair vervangen, met
   het vorige bestand bewaard → herladen → een verzoek per gewijzigde route → melding. Mislukt de
   controle, het herladen of het verzoek, dan zet de agent het vorige bestand terug, herlaadt
   opnieuw en meldt de wijziging als mislukt; MVD pauzeert dan wijzigingen voor die machine,
   zoals nu.
4. **De agent kan een vaste lijst dingen, verder niets.** De Caddy-configuratie lezen
   (`caddy adapt`), de luisterende poorten en de certificaten in de opslag van Caddy; zijn eigen
   importbestand schrijven; controleren; de Caddy-dienst herladen; de Tailscale Serve- en
   Funnel-items op de poorten van MVD zetten of weghalen. Geen vrije commando's. Hij draait als
   eigen systeemgebruiker met schrijfrecht op alleen zijn importmap en één recht om de
   Caddy-dienst te herladen.
5. **Bestaande handgeschreven routes worden getoond en daarna bewust overgenomen.** De agent
   meldt elke site in de lokale configuratie. MVD toont de sites die het niet beheert als "niet
   beheerd", alleen lezen. Overnemen is een bewuste wijziging: MVD zet de site in de gewenste
   stand, de agent schrijft hem in zijn bestand, en de beheerder haalt de handgeschreven kopie
   weg in dezelfde bekeken stap. Tot dan laat MVD hem met rust.
6. **DNS beheert MVD zelf.** DNS is een API bij de provider, geen machine, dus het systeemdomein
   praat er zelf mee, met de providersleutel in de kluis (beveiligingsdomein), bereikt via een
   koppeling (ADR 0002). MVD leest de hele zone, toont elk record en wijzigt alleen records die
   het beheert; andere records worden getoond en met rust gelaten. Een wijziging wordt als verschil
   getoond, toegepast, teruggelezen en gelogd. Een record toevoegen, wijzigen of weghalen dat voor
   iedereen oplost is een risicovolle actie (`system.dns.publish`, exact recht); records op het
   privénetwerk vragen `system.dns.manage`. Een route kan zijn DNS-record in dezelfde wijziging
   voorstellen.
7. **Certificaten blijven bij de machine; MVD houdt ze in de gaten.** Elke lokale Caddy haalt en
   vernieuwt zijn eigen certificaten (ACME, of Tailscale voor namen op het privénetwerk). De agent
   meldt per host de uitgever en vervaldatum; MVD toont ze per machine en de bewaking waarschuwt
   voor het verlopen. MVD geeft geen certificaten uit en houdt geen privésleutels.
8. **Wijzigingen houden de huidige regels.** Voorbeeld voor toepassen, revisiecontrole,
   terugzetten naar de vorige stand, `system.route.publish` voor alles wat een route publiek
   maakt, logregels zonder hostnamen, pauze bij een conflict. Dat geldt nu per machine.
9. **De machine waarop MVD draait is gewoon een van de machines.** Op de productieserver beheert
   de agent de eigen proxy van die server zoals op elke andere machine. De ingebouwde "eigen
   Caddy" blijft alleen voor een installatie op één machine zonder systeemproxy (het
   productgeval); deze estate gebruikt die niet.
10. **Ook buiten MVD vastgelegd.** Eens per dag exporteert het systeemdomein de gewenste stand
    per machine en de beheerde DNS-records (zonder geheimen) naar de operations-repository, zodat
    een herbouw nooit alleen van MVD afhangt. MVD is de plek om te wijzigen; de export is het
    verslag. Dit vervangt de regel dat productieroutes alleen in Git worden bewerkt.
11. **Laddy gaat hierin op.** De routes van Laddy gaan naar de gewenste stand van de machine
    waarop hij draait, en de agent van die machine past ze toe op de lokale Caddy; de eigen Caddy
    en de pagina van Laddy stoppen na de terugdraaitermijn van het migratieplan.

## Wat dit ADR nog niet besluit

- Welke DNS-providers naast de huidige; de eerste is de provider die de estate nu gebruikt.
- Een publieke ingang voor MVD zelf (apart besluit); hier is er geen nodig, want agents maken
  verbinding over het privénetwerk.
- Machinecontroles voor de bewaking via de agent: dezelfde agent en hetzelfde token dragen ze,
  onder eigen acties, in een latere stap van [#54](https://github.com/rvartanov/megavibe-dashboard/issues/54).

## Gevolgen

- De agent schuift naar voren in de volgorde: hij is nodig voordat Laddy kan stoppen.
- Het systeemdomein krijgt een machine-dimensie: routes, status, pauze en logboek per machine.
- Een gestolen agent-token kan alleen het importbestand van die machine en de Tailscale-poorten
  van MVD daar wijzigen, en elke wijziging staat in het logboek van MVD en in de dagelijkse
  export.
- De huidige eigen-Caddy-code en de Tailscale-controles worden in de agent hergebruikt, niet
  weggegooid.

## Bouwvolgorde

1. Agentprotocol en aanmelden: machine-principal, token, long-polling, meldpunt.
2. Alleen lezen: de agent meldt sites, luisterpoorten, certificaten en Tailscale-items; MVD toont
   ze per machine (alles "niet beheerd").
3. Beheerd importbestand: voorbeeld, toepassen, terugzetten, pauze per machine; overnemen van
   een handgeschreven site.
4. DNS alleen lezen, daarna DNS-wijzigingen met voorbeeld, teruglezen en logboek.
5. Dagelijkse export naar de operations-repository.
6. Migratieplan en overstap van Laddy; Laddy uit na de termijn.
