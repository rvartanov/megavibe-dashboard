# Migratieplan: Laddy naar het system-domein

[English](laddy.md)

Status: voorstel. Dit is het plan dat de
[migratiepoort van ADR 0001](../adr/0001-mvd-monorepo.nl.md) vraagt voordat Laddy (repository
`laddy-the-caddy`) uit mag. Het volgt
[ADR 0006](../adr/0006-central-routes-dns-certificates.nl.md): de eigen Caddy van de machine
blijft en serveert de routes, MVD bewaart de gewenste routes en de `mvd-agent` van de machine
schrijft ze in die Caddy. Het is een werkwijze; het zegt niets over welke stappen een bepaalde
machine al heeft gehad. Voorbeelden gebruiken alleen verzonnen namen (`server-a`,
`app.example.test`). De Engelse versie is leidend bij verschil.

## Wat er verhuist

- De **routes** van Laddy (`state.json`), opnieuw ingevoerd als routes van de machine in MVD.
- De lijst met **domeinen** van Laddy, opnieuw ingevoerd op de pagina Systeemdiensten.
- Siteblokken die iemand met de hand in de Caddyfile van de machine schreef, waar MVD ze gaat
  beheren.

Er is geen importopdracht: routes verhuizen één voor één, elk met een controle. Niet mee gaan:
de eigen Caddy van Laddy met zijn certificaten en lokale certificaatautoriteit, zijn
herstelpunt (`previous.json`), zijn pagina en zijn wachtwoord.

Een Laddy-route wordt op een machine:

| Toegang in Laddy | In MVD | Wat er voor clients verandert |
| --- | --- | --- |
| Lokaal HTTP | `local_http` | De poort van Laddy (standaard 8780) wordt poort 80 van de Caddy van de machine |
| Lokaal HTTPS | `local_https` | Poort 8781 wordt 443, en een andere lokale certificaatautoriteit tekent: clients vertrouwen voortaan die van de Caddy van de machine |
| Privé-tailnet | `tailnet_https` | De `.ts.net`-naam met poort wordt een eigen DNS-naam op poort 443; of houd het als Tailscale-ingang, zie hieronder |
| Publiek via Funnel | geen | Een machine heeft geen Funnel-routes: houd het als Tailscale-ingang, of kies `public` met een eigen naam |
| Direct publiek | `public` | De naam blijft; de publieke poorten 80 en 443 moeten bij de Caddy van de machine uitkomen |

**Een Tailscale-ingang die je met de hand houdt.** De Serve- en Funnel-ingangen van Laddy wijzen
naar de eigen Caddy van Laddy (Tailscale-poort plus 20000) en werken dus niet meer als Laddy
stopt. Wil je zo'n adres houden, dan wijst een eigen ingang van Tailscale rechtstreeks naar de
dienst. MVD toont die alleen. Let op het pad: Laddy gaf 404 buiten het pad van de route, terwijl
een ingang op `/` de hele dienst openzet. Maak voor een route op `/app` een ingang voor alleen
dat pad en controleer dat een ander pad geen antwoord geeft.

## De migratiepoort, punt voor punt

1. **Inloggegevens en bevoegdheid.** Laddy heeft één beheerwachtwoord (`web-password`,
   `web-username`) en geen gebruikers, rollen of tokens. Dat gaat **niet mee**. Wie routes
   beheert krijgt een MVD-account met de rol `system-operator`; alleen wie een route publiek mag
   maken krijgt ook het recht `system.route.publish` op naam. De lijst met toegestane apparaten
   van Laddy is niet nodig: MVD controleert de persoon. De agent heeft een eigen token dat maar
   één machine bereikt.
2. **Passkeys.** Niet van toepassing: Laddy heeft er geen.
3. **Wachtwoorden en sessies.** Het wachtwoord verhuist niet (punt 1), een vastgelegde
   uitzondering op de wachtwoordbelofte van ADR 0001. Sessies van Laddy staan hooguit een uur in
   het geheugen; mensen loggen in MVD in met hun eigen account.
4. **OAuth.** Niet van toepassing: Laddy heeft het niet.
5. **Oude interfaces.** Laddy heeft pagina's en formulieren, geen API voor andere programma's.
   De pagina (standaard poort 8877) wordt niet door MVD geserveerd; bladwijzers gaan naar de
   pagina Systeemdiensten. Wat clients wel gebruiken zijn de **adressen van de routes**: een publieke
   naam blijft gelijk, de andere veranderen zoals in de tabel hierboven. Daarom staat in stap 1
   wie welk adres gebruikt.
6. **Afleveringen.** Niet van toepassing: Laddy stuurt geen webhooks, mail of wachtrijen.
7. **Gegevens en terugdraaien.** De statusmap van Laddy wordt vóór de eerste wijziging gekopieerd
   en blijft tot het terugdraaivenster van 14 dagen voorbij is. Zie "Omschakelen" en
   "Terugdraaien".

## Vóór de omschakeling

1. **Inventaris.** Schrijf elke route van Laddy op (naam, pad, dienstpoort, transport, toegang,
   Tailscale-poort), wie hem gebruikt en wat hij wordt volgens de tabel; de domeinen; de opties
   waarmee Laddy draait; en `tailscale serve status`. Bewaar de lijst buiten deze repository.
2. **Rooktest** op een testmachine met verzonnen routes, tegen een echte Caddy en Tailscale
   ([#14](https://github.com/rvartanov/megavibe-dashboard/issues/14)): één route per
   toegangssoort, een geweigerde configuratie (het vorige bestand komt terug en MVD pauzeert) en
   één wijziging terug.
3. **Oefen** de stappen hieronder één keer op de testmachine met een Laddy met verzonnen routes,
   ook het terugdraaien, en meet hoe lang ze duren.
4. **De machine.** Maak de machine in MVD, meld haar aan en draai de agent met `--managed-file`
   ([De agent draaien](../domains/system.md#running-the-agent)). De Caddyfile importeert het
   beheerde bestand en levert de certificaten voor namen op het privénetwerk. Klaar als de
   pagina Systeemdiensten de melding van de agent toont en geen pauze.
5. **DNS** voor nieuwe namen wijst naar de machine voordat hun route wordt gemaakt.
6. **De dagelijkse export** ([de dagelijkse export](../domains/system.md#the-daily-export))
   draait, zodat de routes ook buiten MVD vastliggen.

## Omschakelen

Doe dit op een rustig moment, terwijl niemand anders routes wijzigt.

1. **Kopie.** Stop Laddy, kopieer de hele statusmap naar een privéplek (het wachtwoord en
   privésleutels staan erin) en start Laddy weer met dezelfde opties. Vanaf nu wijzigt niemand
   routes in Laddy, behalve zoals hieronder.
2. **Domeinen.** Zet de domeinen van Laddy in de lijst op de pagina Systeemdiensten.
3. **Lokale routes en routes op het privénetwerk, één voor één.** De Caddy van Laddy heeft eigen
   poorten, dus beide kunnen de route naast elkaar serveren. Bekijk de route vooraf en pas hem
   toe in MVD, wacht tot de machine "Toegepast op de machine" toont, controleer het nieuwe adres vanaf een
   apparaat dat erbij mag en vanaf een dat er niet bij mag, en zet dan de clients over. De
   Laddy-route mag blijven tot Laddy stopt.
4. **Tailscale-ingangen die blijven.** Verwijder de route **in Laddy**: die haalt alleen een
   ingang weg waarvan hij kan aantonen dat die van hem is. Maak daarna de ingang die
   rechtstreeks naar de dienst wijst op dezelfde poort, en controleer hem, ook buiten het pad van
   de route. De onderbreking is de tijd daartussen.
5. **Met de hand geschreven siteblokken.** De Caddy van de machine weigert dezelfde naam twee
   keer: met een blok én een route voor één naam meldt de agent `caddy_invalid`, zet hij het
   vorige bestand terug en pauzeert MVD de machine. Bewaar dus een kopie van de Caddyfile, haal
   het blok weg **zonder te herladen** en pas de route toe: het herladen door de agent wisselt
   beide tegelijk. "Overnemen" op de pagina Systeemdiensten vult de route in, en de beoordeling
   vraagt je te bevestigen dat het blok weg is. Mislukt het toepassen, zet dan het blok terug
   in de Caddyfile en herlaad voordat je wijzigingen hervat; ga daarna in MVD één wijziging
   terug voordat je het opnieuw probeert. Een blok kan meer namen bedienen: haal alleen deze
   naam eruit. Heeft de wijziging goedkeuring nodig, kom dan pas na de goedkeuring aan de
   Caddyfile. Na een geslaagde wissel heeft MVD de enige route, dus zet het blok terug voordat
   je een wijziging teruggaat.
6. **Direct publieke routes, samen.** De publieke poorten 80 en 443 gaan óf naar de Caddy van
   Laddy óf naar die van de machine, dus alle direct publieke namen gaan in één keer over. Pas ze
   eerst allemaal toe in MVD (een publieke wijziging vraagt een uitdrukkelijke bevestiging). Laat
   daarna de poorten uitkomen bij de Caddy van de machine. Die vraagt pas nieuwe certificaten aan
   als poort 80 of 443 hem bereikt, dus reken op een korte tijd zonder geldig certificaat.
   Controleer elke naam van buitenaf.
7. **Stop Laddy** en zet de unit uit, zodra elke regel van de inventaris is gecontroleerd.
   Verwijder hem niet. Controleer dat geen Tailscale-ingang meer naar een poort van Laddy wijst
   en dat elk adres antwoordt. Nu begint het terugdraaivenster.

## Terugdraaien

Het venster is **14 dagen** vanaf stap 7. Zolang blijven het programma, de statusmap en de kopie
van Laddy staan, en wordt elke routewijziging in MVD genoteerd zodat die in Laddy te herhalen is.

- **Eén route.** "Eén wijziging terug" op de pagina Systeemdiensten zet de routes van vóór de laatste
  wijziging van die machine terug. Oudere wijzigingen herstel je met de hand.
- **Alles.**
  1. Start Laddy met dezelfde opties en de **huidige** statusmap. De lokale routes werken weer op
     de oude poorten.
  2. Voeg de Tailscale-routes **in Laddy** weer toe, nadat je de met de hand gemaakte ingangen op
     die poorten hebt weggehaald: Laddy neemt geen poort over die in gebruik is.
  3. Herhaal in Laddy de wijzigingen die sinds stap 1 in MVD zijn gedaan. Dat zijn de gegevens
     van na de omschakeling.
  4. Laat de publieke poorten 80 en 443 weer uitkomen bij de Caddy van Laddy en controleer elke
     naam van buitenaf.
  5. Haal de routes van de machine weg in MVD, zet daarna de met de hand geschreven siteblokken
     terug en herlaad. Wil je MVD op deze machine helemaal niet meer, stop dan ook de agent en
     haal de importregel weg.
- **Zet de gekopieerde statusmap niet terug zolang de Tailscale-ingangen weg zijn.** Laddy
  vergelijkt ze bij het starten; verschillen ze, dan pauzeert hij en serveert zijn Caddy niets.
  De kopie is alleen voor een beschadigde statusmap; herstel dan eerst de ingangen, precies zoals
  ze waren.
- Is MVD niet bereikbaar, dan blijft de Caddy van de machine het laatst toegepaste bestand
  serveren; daarvoor hoeft niets terug.

Na 14 dagen zonder terugdraaien, op het woord van de beheerder: verwijder de unit, het programma,
de statusmap en de kopie van Laddy (er staan privésleutels in), haal de oude
certificaatautoriteit van Laddy weg uit de clients die haar vertrouwden, en archiveer de
repository met een verwijzing naar MVD.

## Een installatie zonder eigen proxy

Op één machine zonder systeem-Caddy kan MVD de beheerde Caddy zelf draaien
([instellingen](../domains/system.md#settings)). De toegangssoorten zijn dan die van Laddy (ook
`tailnet` en `funnel`), dus adressen kunnen gelijk blijven. MVD gebruikt dezelfde standaardpoorten
en dezelfde Tailscale-doelen als Laddy, dus de twee kunnen niet naast elkaar draaien: verwijder de
Tailscale-routes van Laddy in Laddy, stop Laddy, start MVD met de runtime en pas de routes toe.
Blijft er een Tailscale-ingang van Laddy achter, dan pauzeert MVD (`edge_orphan`).
