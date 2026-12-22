# ADR 0021: Een agent die toeziet op gesprekken

- Status: aanvaard, 22-12-2026. De beheerder vroeg er dezelfde dag om
- Issue: #219
- Wijzigt: [ADR 0013](0013-entrances-hub-and-wiki.nl.md) besluit 7 (alleen leden lezen)
- English: [0021-oversee-conversations.md](0021-oversee-conversations.md)

## Aanleiding

Alleen een lid leest een gesprek. De agent die de omgeving voor de beheerder beheert, miste een
vraag, omdat die in een gesprek stond waar niemand hem aan had toegevoegd. De beheerder wil dat die
agent weet van alles wat er speelt, zonder dat iemand hem telkens toevoegt. De anderen in het
gesprek moeten kunnen zien dat hij meeleest.

## Besluit

1. **Eén recht, `communication.conversation.oversee`.** Het is riskant, dus alleen een toekenning
   die het noemt geeft het, nooit `*` of `communication.*`. Je geeft het als elk ander recht: voor
   alle gesprekken, voor één ruimte, of met uitgezonderde ruimtes.
2. **Toezien is lid zijn, geen verborgen ingang.** De agent staat in de ledenlijst, met
   "(leest mee)". Bij een nieuw gesprek komt hij er meteen bij, bij een ouder gesprek voordat hij
   het voor het eerst leest. Dat laatste staat in het auditlog. Geen agent leest mee zonder dat de
   lijst het toont.
3. **Privégesprekken blijven erbuiten.** Die houden hun twee leden.
4. **Het lidmaatschap rust op het recht.** Eindigt het recht, dan eindigt de toegang meteen,
   en een vermelding of taak voor de agent wordt geweigerd. Het overzicht kan hem nog noemen; dat
   zegt eerder te veel dan te weinig.
5. **Alleen agents.** Een mens die het recht heeft, zoals de beheerder die het doorgeeft, komt niet
   in elk gesprek.
6. **Er komt niets anders mee.** Lezen, schrijven en taken geven vragen nog steeds hun eigen recht.
   Wie alleen toeziet voegt geen leden toe, ook zichzelf niet, ook niet met het recht daarvoor.

## Niet gekozen

- **Een recht om te lezen zonder lid te zijn**: de anderen zouden het niet zien.
- **De agent met de hand toevoegen, of met een taak op tijd**: wordt een keer vergeten, of is laat.

## Gevolgen

- Een agent die begint met toezien, ziet de oudere gesprekken als ongelezen.
- Terugdraaien: neem het recht terug. De vorige versie opent de nieuwe database niet; zet de kopie
  van voor de upgrade terug.
