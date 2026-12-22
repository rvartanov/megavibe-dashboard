# Migratieplan: Argos naar het monitoring-domein

[English](argos.md)

Status: voorstel. Dit is het plan dat de
[migratiepoort van ADR 0001](../adr/0001-mvd-monorepo.nl.md) vraagt voordat Argos uit mag. De
vertaaltabel en de verschillen staan in
[Bewaking](../domains/monitoring.md#how-argos-maps-to-mvd). Het is een werkwijze; het zegt niets
over welke stappen een bepaalde machine al heeft gehad. Voorbeelden gebruiken alleen verzonnen
namen en paden. De Engelse versie is leidend bij verschil.

De omschakeling gebeurt op de [productie-installatie](production.nl.md): bewaking mag niet vanaf
een thuislijn meten. Tot dan blijft Argos meten en mailen.

## Wat er verhuist

- Het **register**: hetzelfde TOML-formaat zonder de tabel `[notify]`.
- De **database**, één keer, met `mvd monitoring import`: metingen, dagtellingen (de
  uptimebalken lopen door), de toestand per controle (reeksen en het laatste meldmoment, zodat
  niets dubbel wordt gemeld) en incidenten met hun id's. Controles die niet in het register staan
  worden genoemd en overgeslagen.
- De **mail**, de **timer** en de scripts die melden met `argos record`.

`DIR` is de datamap van MVD, `REGISTRY` het register voor MVD.

**De import draait één keer, in lege monitoringtabellen.** Elke ronde, elke melding en elke "Nu
controleren" op `DIR` vult ze, en dan weigert de import. Geen enkele opdracht maakt ze weer leeg.
Niets meet dus op `DIR` vóór de import: de proefronde gebruikt een kladmap, en `mvd serve` krijgt
zijn register pas na de import.

## De migratiepoort, punt voor punt

1. **Inloggegevens en bevoegdheid.** Argos heeft geen gebruikers en geen tokens voor bronnen; de
   pagina is alleen te lezen, op een privénetwerk. Wie hem leest krijgt de rol
   `monitoring-watcher`, of `monitoring-operator` om controles te draaien en incidenten te
   sluiten. Het proxytoken van de pagina, als dat er is, gaat niet mee. Een script dat
   `argos record` draait wordt een agent met één recht, `monitoring.observation.record` met scope
   `check:<id>`, en een token dat tot hetzelfde beperkt is; of het draait
   `mvd monitoring record` op de machine. Niemand krijgt iets in andere domeinen erbij.
2. **Passkeys.** Niet van toepassing: Argos heeft er geen.
3. **Wachtwoorden en sessies.** Niet van toepassing: Argos heeft ze niet. Waar een proxy MVD
   vraagt om mensen in te loggen voor de Argos-pagina, is dat al de eigen sessie van MVD.
4. **OAuth.** Niet van toepassing: Argos heeft het niet.
5. **Oude interfaces.** De Argos-pagina (`argos serve`) en de momentopname in JSON
   (`argos.snapshot/1`) worden **niet** door MVD geserveerd. Mensen gaan naar de pagina Bewaking.
   Een script dat de momentopname leest gaat naar `GET /api/monitoring/status` met een eigen
   token en de rol `monitoring-watcher`; de velden zijn anders, dus het wordt vóór de omschakeling
   aangepast en getest.
6. **Afleveringen.** De enige aflevering is mail. **Eén kant mailt tegelijk**: Argos tot zijn
   timer stopt, MVD vanaf de eerste ronde op `DIR`. Het mailwachtwoord gaat naar de
   mailinstellingen van MVD, nooit in het register. Meldingen die in Argos wachten op het einde
   van de stille uren gaan niet verloren: het open incident en het laatste meldmoment gaan mee,
   dus MVD meldt het.
7. **Gegevens en terugdraaien.** Een consistente kopie tijdens een korte schrijfstop, een
   vergelijking, en een terugdraaivenster van 14 dagen. Wat MVD na de omschakeling mat gaat
   **niet** terug in Argos; het wordt als verslag bewaard. Zie "Terugdraaien".

## Vóór de omschakeling

1. **Register.** Kopieer het Argos-register, haal `[notify]` weg en draai
   `mvd monitoring validate --registry REGISTRY`. Argos houdt zijn eigen bestand. Vanaf nu tot het
   einde van het terugdraaivenster gaat elke wijziging in beide.
2. **Mail.** Stel mail in MVD in ([Notices](../domains/monitoring.md#notices)), kies wie
   meldingen krijgt en stuur de testmail. Doe dit vóór de omschakeling: zonder mailinstellingen
   laat MVD zijn meldingen vallen, hij bewaart ze niet.
3. **Algemene instellingen.** De tijdzone en stille uren zijn die van Argos (23:00 tot 08:00,
   Europe/Amsterdam, tenzij je ze bewust wijzigt).
4. **Wie bewaakt de bewaker.** Een controle vanaf een andere machine, niet door MVD gedraaid,
   vraagt `/health` van MVD. Dat toont dat MVD antwoordt, niet dat er controles draaien: het
   kijkt niet naar de timer. Dezelfde controle leest dus ook `runner_stopped` uit
   `GET /api/monitoring/status`, met een token met `monitoring-watcher`, en waarschuwt als dat
   `true` is.
5. **Bronnen en lezers.** Maak de agents en tokens van punt 1 en zet de aangepaste scripts klaar,
   maar laat ze nog niet naar `DIR` schrijven.
6. **Oefen** de omschakeling en het terugdraaien één keer op de testmachine met verzonnen
   gegevens.

## De proefronde naast Argos: kladmap, geen mail

Argos blijft al die tijd ongewijzigd draaien en mailen. MVD meet er een paar dagen naast en mailt
niemand.

Er is geen schakelaar om meldingen te dempen, dus de proefronde heeft **helemaal geen
mailinstellingen**. Gebruik een nieuwe, lege datamap, nooit een kopie van `DIR`: een kopie neemt
de mailinstellingen en de mensen mee en zou elk probleem een tweede keer mailen.

1. Neem een kopie van de Argos-database met de backup-API van SQLite (Argos mag blijven draaien),
   geen bestandskopie.
2. `mvd init --data SCRATCH --admin NAAM`, daarna
   `mvd monitoring import --data SCRATCH --registry REGISTRY --argos-db COPY` (een proefdraai die
   aantallen toont), daarna hetzelfde met `--apply`.
3. Draai elke minuut `mvd monitoring run --data SCRATCH --registry REGISTRY` vanuit een eigen
   timer, op de machine waar MVD gaat meten. De unit zet geen `MVD_MAIL_*` en geen
   mailvariabele van `MVD_MONITORING_*` en laadt geen mailwachtwoord. De meldingen vervallen dan.
   Draai de unit eerst één keer met de hand en controleer dat er geen mail komt.
4. **Pushcontroles** melden maar op één plek. Laat de bron ook aan de kladmap melden
   (`mvd monitoring record --data SCRATCH ...`), of laat pushcontroles buiten de vergelijking:
   zonder melding worden ze daar `unknown` en openen ze een incident.
5. **Vergelijk** elke dag: `argos status` met `mvd monitoring status --data SCRATCH`, en de velden
   `events` en `notify` in de uitvoer van beide rondes, die tonen wat elk zou hebben gemeld. Beide
   meten op hun eigen moment, dus één ronde verschil is normaal. Verklaar elk ander verschil
   voordat je verdergaat.
6. Stop de timer van de proefronde en verwijder `SCRATCH` en de kopie. Er gaat niets van mee.

## Omschakelen

Buiten de stille uren, liefst zonder open incident.

1. **Schrijfstop.** Stop de Argos-timer, zet hem uit en wacht tot een lopende ronde klaar is. Houd
   de scripts tegen die met `argos record` melden. Vanaf hier tot stap 5 bewaakt niemand; stop
   niet halverwege.
2. **Kopie.** Neem een verse kopie van de Argos-database met de backup-API van SQLite.
3. **Import.** `mvd monitoring import --data DIR --registry REGISTRY --argos-db COPY`: lees de
   aantallen en de lijst met overgeslagen controles (daar horen alleen controles in die bewust weg
   zijn). Daarna hetzelfde met `--apply`.
4. **Vergelijk** voordat er iets meet: `argos --registry FILE --db COPY status` en
   `mvd monitoring status --data DIR --registry REGISTRY`, direct na elkaar, tonen dezelfde
   toestand per systeem en dezelfde open incidenten, en de aantallen zijn die van de proefdraai.
5. **Wissel.** Start de MVD-timer ([Commands](../domains/monitoring.md#commands)). Vanaf de eerste
   ronde is de mail van MVD. Zet het register voor `mvd serve` en herstart die. Laat de bronnen aan
   MVD melden en de lezers daar lezen.
6. **Controleer** na een paar minuten: "Laatst gecontroleerd" loopt op de pagina Bewaking, de kaart
   "Waarschuwingen van bewaking" bij Instellingen toont geen probleem en de controle van buiten uit "wie bewaakt de
   bewaker" is tevreden. Laat bewust één onschuldige controle mislukken en zie dat er één mail
   komt, van MVD.
7. Stop de Argos-pagina. Zonder de timer toont die alleen oude metingen.

Gaat stap 3 of 4 mis, dan is er niets verloren: start de Argos-timer weer. Na een mislukte
`--apply` is er niets geschreven. Na een gelukte met een verkeerde uitkomst neemt `DIR` geen tweede
import aan; zie "Een tweede omschakeling".

**Een schone start** mag ook, als de geschiedenis het bewaren niet waard is: sla stap 2 tot en met
4 over. De uptimebalken beginnen dan leeg en een probleem dat nog loopt wordt opnieuw gemeld. Zet
dat in het verslag van de omschakeling.

## Terugdraaien

Het venster is **14 dagen** vanaf stap 5. Zolang blijft Argos geïnstalleerd, met de timer uit en de
database, het register en het mailwachtwoord onaangeraakt.

1. Stop de MVD-timer, zet hem uit en haal het register weg bij `mvd serve`, zodat niemand daar een
   controle kan draaien. MVD stuurt nu geen meldingen meer.
2. Bewaar wat MVD vastlegde als bestand: `GET /api/monitoring/incidents?state=all&limit=500`, en
   bewaar de nachtelijke backup van MVD van die dag.
3. Laat de bronnen en lezers weer naar Argos wijzen en start de Argos-pagina.
4. Start de Argos-timer. De mail is weer van Argos.

**Wat Argos dan niet weet:** alles tussen de omschakeling en het terugdraaien. Een incident dat bij
de omschakeling open was en voorbij is, sluit na twee goede rondes, met één mail; een dat nog open
is wordt meteen opnieuw gemeld; een nieuw probleem opent na twee slechte rondes. De uptimebalken
hebben een gat. Dit is de vastgelegde uitzondering op het terugspelen van gegevens (poortpunt 7):
het verslag van stap 2 is om te lezen, niet om te importeren.

**Een tweede omschakeling** heeft lege monitoringtabellen nodig, en `DIR` heeft gegevens. Daar komt
eerst een eigen klein plan voor: ga niet terug naar een oudere kopie van `DIR`, want dan gaat ook al
het andere dat MVD daar bewaart terug.

Na 14 dagen zonder terugdraaien, op het woord van de beheerder: verwijder de units, het programma
en het mailwachtwoord van Argos, bewaar een laatste kopie van de database zolang de geschiedenis
telt, en archiveer de repository met een verwijzing naar MVD.
