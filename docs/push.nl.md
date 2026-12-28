# MVD als app, en pushmeldingen

ADR: [0014](adr/0014-app-and-push.nl.md). Mail aan een persoon:
[mail.nl.md](mail.nl.md). English: [push.md](push.md).

## Voor een persoon

1. Open MVD op het https-adres. Op een iPhone of iPad: Deel, Zet op beginscherm, en open MVD
   daarna vanaf het beginscherm (iOS biedt push alleen aan een geïnstalleerde webapp).
2. Ga naar **Meldingen** (bovenbalk) en kies **Zet meldingen aan op dit apparaat**.
3. **Stuur een test** om te zien dat hij aankomt. Elk apparaat dat je aanzette staat in de
   lijst; haal er daar een weg.
4. **Stille uren** (standaard 23:00 tot 08:00, in de tijdzone van het eerste apparaat dat je
   aanzette): een bericht wacht tot ze voorbij zijn, tenzij het dringend is.

5. **Wat je krijgt, en hoe**: kies per soort (goedkeuringen, vermeldingen en privéberichten,
   taken, zaken, bewaking, berichten van agents) push, mail, beide of niets. Goedkeuringen en
   bewaking beginnen op beide, de rest op push. Een wijziging in hoe je inlogt krijg je altijd,
   net als een storing van ernst 1.

Bij push zonder apparaat, of als na drie pogingen geen apparaat het bericht aannam, gaat het per
mail naar je bevestigde adres. Een mail die mislukt wordt later opnieuw geprobeerd, tot vijf keer.

## Voor een agent of persoon die stuurt

- MCP-hulpmiddel `notify_person` met `to` (de naam van een persoon), `title`, `text`,
  optioneel `link` (binnen MVD: `#/...` of `/...`) en `urgent`.
- `POST /api/core/push/send` met dezelfde velden.
- Vraagt `core.push.send` op `principal:<id>` (of zonder scope); `urgent` vraagt ook
  `core.push.urgent`. Het Concierge-rolsjabloon heeft `core.push.send`.
- Hoogstens 10 berichten per afzender per persoon per uur; daarna één bericht "er wacht meer",
  de rest vervalt. Berichten gaan alleen naar mensen.

De persoon kan voor berichten van agents mail of niets hebben gekozen; de uitkomst is dan
`queued` of `off`.

## Meldingen die MVD zelf stuurt

- Een domein roept `core.push.event(persoon, soort, titelsleutel, link, onderwerp)` aan in de
  transactie van wat er gebeurde. De melding heeft een vaste titel in NL en EN, een naam (wie of
  wat) en een link; er staat nooit tekst in die iemand schreef.
- Gebeurtenissen wachten 30 seconden op andere en gaan dan als één bericht; gebeurtenissen in de
  stille uren gaan samen als die voorbij zijn. Bij meer soorten in één bericht staat het aantal
  per soort.
- Hoogstens 10 van deze berichten per persoon per uur. Wat daarna komt wacht op het volgende,
  dus er gaat niets verloren. Een dringende gebeurtenis gaat meteen en apart, en telt niet mee.
- Met een `ref` hoort iemand maar één keer over dezelfde gebeurtenis, ook na een nieuwe poging.

Wie krijgt wat:

- **Vermeldingen, privéberichten, taken in een gesprek**: de persoon voor wie het is, ook als het
  via de `/v0`-API van de hub is geplaatst; nooit de schrijver. Een taak die ook de naam van de
  uitvoerder noemt, is één melding.
- **Zaken**: als een zaak opent, de mensen in de Concierge-rol of in een rol met
  `concierge.case.watch`; vult geen mens zo'n rol, dan de beheerder. Een storing uit de bewaking
  geeft niet nog een melding via zijn zaak. Met [de agents eerst](domains/concierge.md) alleen als
  niemand hem op tijd oppakt of als jij iets moet doen, en dan ook hoe het afliep; wat je moet doen
  en hoe het is opgelost komt ook per mail, behalve als je voor niets koos.
- **Bewaking**: de mensen op Instellingen › Meldingen (standaard de beheerder): een storing, dat
  die er nog is, en het herstel. Hij opent de pagina van die storing, waar je hem aan iemand kunt
  geven. De mail met de details gaat naar wie mail of beide koos, of geen
  apparaat heeft. Ernst 1 gaat meteen, per push en per mail, ook in stille uren en naar wie alleen
  push of niets koos. Een adres dat
  op de server staat (`MVD_MONITORING_*`) blijft elke mail krijgen. Met
  [de agents eerst](domains/monitoring.md#the-concierge-and-the-agents-first) hoor je pas van een
  storing als niemand hem op tijd oppakt of als jij iets moet doen. Hoe hij afliep hoor je
  alleen na zo'n bericht, en altijd bij ernst 1; hoe hij is opgelost komt alleen per mail, of per
  push als er geen mail is ingesteld.

## Hoe het werkt

- Web Push (RFC 8030) met de versleuteling van RFC 8291 en het VAPID-afzenderbewijs van RFC
  8292, in `mvd/core/webpush.py`. De serversleutel is afgeleid van de wrapping-sleutel van MVD:
  nooit opgeslagen, en gelijk na een herstart.
- Een apparaatadres moet een pushdienst van een platform zijn (Apple, Google, Mozilla,
  Microsoft); MVD post nergens anders heen. Een apparaat dat de dienst weg meldt (404, 410)
  wordt verwijderd.
- Het bericht is Declarative Web Push (`{"web_push": 8030, "notification": {...}}`), getoond
  door het systeem zelf of door de service worker `/sw.js`, die alleen berichten toont en hun
  link binnen MVD opent.
- De lus van de server stuurt elke 20 seconden wat aan de beurt is.
