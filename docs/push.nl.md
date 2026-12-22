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

Zonder apparaat, of als na drie pogingen geen apparaat het bericht aannam, gaat het per mail
naar je bevestigde adres. Een mail die mislukt wordt later opnieuw geprobeerd, tot vijf keer.

## Voor een agent of persoon die stuurt

- MCP-hulpmiddel `notify_person` met `to` (de naam van een persoon), `title`, `text`,
  optioneel `link` (binnen MVD: `#/...` of `/...`) en `urgent`.
- `POST /api/core/push/send` met dezelfde velden.
- Vraagt `core.push.send` op `principal:<id>` (of zonder scope); `urgent` vraagt ook
  `core.push.urgent`. Het Concierge-rolsjabloon heeft `core.push.send`.
- Hoogstens 10 berichten per afzender per persoon per uur; daarna één bericht "er wacht meer",
  de rest vervalt. Berichten gaan alleen naar mensen.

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
