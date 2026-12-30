# Mail aan een persoon via MVD

English: [mail.md](mail.md). Korte berichten op een telefoon: [push.nl.md](push.nl.md).

Een agent of een persoon kan iemand met een MVD-account mailen zonder het adres te kennen.

## Versturen

- MCP-hulpmiddel `mail_person` met `to` (de naam van een persoon), `subject` (één regel,
  hoogstens 150 tekens), `text` (platte tekst, hoogstens 5000), optioneel `link` (één
  `https://`-link) en `urgent`.
- `POST /api/core/mail/send` met dezelfde velden.
- Vraagt `core.mail.send` op `principal:<id>` (of zonder scope); `urgent` vraagt ook
  `core.push.urgent` voor die persoon. In modus `approve` ziet degene die beslist de hele
  mail. Geen rolsjabloon heeft het: geef het bij naam.
- Hoogstens 10 mails per afzender per persoon per uur; daarna een weigering met `429`.
- Geweigerd met `422`: iemand die geen actieve persoon is, een persoon zonder bevestigd
  mailadres, of een server zonder mail (Instellingen › Mail). Het antwoord noemt nooit een
  adres.

## Wat de persoon krijgt

- De mail gaat alleen naar het adres dat de persoon in MVD bevestigde; bij het versturen
  wordt dat opnieuw opgezocht.
- Het onderwerp begint met wie hem stuurde (`agent:agent-a via MVD: ...`). De mail opent met
  een vaste regel in het Nederlands en Engels die de afzender noemt; alles onder de streep is
  van de afzender.
- Is de afzender geblokkeerd of het recht kwijt voordat de mail weg is, dan vervalt hij.
- Tijdens de stille uren van **Meldingen** wacht een mail tot ze voorbij zijn, tenzij hij
  dringend is.

## Hoe het werkt

- De lus van de server verstuurt elke 20 seconden wat wacht. Een mail die mislukt wordt tot
  acht keer geprobeerd, met steeds langere pauzes (hoogstens een uur), en vervalt daarna.
- Is een mail verstuurd of vervallen, dan worden onderwerp, tekst en link in de wachtrij
  gewist. De auditlog heeft alleen ids en de lengte. Een goedkeuringsverzoek bewaart de tekst
  waarover beslist is.
- Een mail die de mailserver heeft aangenomen, telt als verstuurd, ook als het sluiten van de
  verbinding mislukt.
- Stopt de server precies tussen versturen en vastleggen, dan gaat de mail na tien minuten
  nog een keer.
