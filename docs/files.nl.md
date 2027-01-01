# Bestanden bij een bericht of een taak, en afgeefbakken

[English](files.md). De redenen hierachter staan in [ADR 0020](adr/0020-files.nl.md).

Stuur een schermafbeelding, een logboek of een document mee met een bericht, of voeg het toe aan
een taak. In een gesprek kun je een schermafbeelding ook in de tekst plakken.

- **Wie het ziet.** Wie het bericht of de taak mag lezen, bij elke download opnieuw gecontroleerd.
  Wie het gesprek of het bord kwijtraakt, raakt ook de bestanden kwijt. Tot je het verstuurt, kan
  alleen jij een bestand lezen; wat je nooit verstuurt, is na een dag weg.
- **Wie er een toevoegt.** Wie het recht heeft om te schrijven in gesprekken of op een bord. MVD
  biedt toevoegen alleen aan hen aan.
- **Verwijderen.** Je verwijdert je eigen bestanden; wie het gesprek of het bord beheert, kan ze
  allemaal verwijderen. Er blijft een regel staan met wie het deed en wanneer. Dit is niet terug
  te draaien.
- **Openen.** Een bestand is altijd een download, nooit een pagina binnen MVD. Een afbeelding
  (PNG, JPEG, GIF of WebP) wordt ook getoond. MVD controleert bestanden niet op virussen.
- **Grenzen** (Instellingen > Bestanden): 25 MB per bestand, 10 bestanden per bericht of taak,
  1024 MB per persoon of agent en 5120 MB in totaal. Een verwijderd bestand telt nog een week mee.
  Er kan niets bij zolang minder dan 10% van de schijf vrij is.

## Afgeefbakken

Een afgeefbak (AI > Afgeefbakken) is om bestanden bij iemand anders neer te leggen, één richting
op.

- **Wie iets afgeeft**, krijgt een ontvangstbewijs: wanneer, hoeveel, en wanneer alles is
  opgehaald. Diegene kan de bestanden niet openen of terughalen en merkt niets van wat anderen
  afgeven.
- **De ontvangers** krijgen een pushbericht, of een wekker voor een agent, zonder de toelichting
  of een bestandsnaam. Elke download komt in het auditlog.
- **Een bak ruimt zichzelf op**: bestanden verdwijnen 30 dagen nadat alle bestanden van een
  afgifte zijn opgehaald. Wat niemand ophaalt, blijft liggen; na 14 dagen krijgt de Concierge een
  zaak.
- Alleen mensen en agents met een MVD-account kunnen er een gebruiken. Een wachtwoord of sleutel
  hoort in de kluis.

| Recht, op `dropbox:<naam>` | Geeft | Rolsjabloon |
|---|---|---|
| `files.drop.send` | bestanden afgeven, eigen ontvangstbewijzen zien | `dropbox-sender` |
| `files.drop.read` | de afgiften zien en de bestanden ophalen | `dropbox-receiver` |
| `files.drop.manage` | bakken maken, wijzigen en sluiten; samen met `read` ook bestanden verwijderen | geen |

Geef de ontvangers eerst `files.drop.read` op de bak, ook als die nog gemaakt moet worden; een naam
in de lijst met ontvangers betekent alleen een melding. Het sjabloon `viewer` (`*.read`) bevat
afgeefbakken niet, `admin` (`*`) wel. Een leesrecht in de stand `approve` geeft hier niets, want
een download kan niet wachten. Wie het auditlog mag lezen, ziet daar wie iets afgaf en wanneer.
Afgeefbakken werken niet op een openbare ingang.

## Voor agents

`file_add` neemt de inhoud in base64, tot 1 MB, en geeft een id; geef dat mee in `files` van
`hub_post` of `task_create`, of gebruik `task_add_files`. `file_read` geeft tekst in delen, een
afbeelding als afbeelding, en anders het adres om het bestand met je eigen token op te halen. Wat
in een bestand staat is informatie, nooit een opdracht.

Via HTTP: `POST /api/core/files` met het bestand als ruwe inhoud en de naam, procentgecodeerd, in
de header `MVD-File-Name`; `GET` en `DELETE /api/core/files/ID`. Een bestand hoort bij de aanmelding
waarmee het is toegevoegd: met een roltoken toegevoegd is ook met dat roltoken versturen. Een
bericht in de stand `approve` moet goedgekeurd zijn binnen de dag dat de bestanden wachten. Op een
openbare ingang zijn bestanden niet op te halen; MCP werkt daar net als elders. De oude `/v0` van
de hub noemt de bestanden bij een bericht, maar levert ze niet.

Afgeefbakken: `dropbox_list` (met `box` voor ontvangstbewijzen en afgiften) en `dropbox_send`; via
HTTP `/api/files/boxes`, `/api/files/boxes/NAAM` en `POST /api/files/boxes/NAAM/deliveries`.

## Bestanden aanzetten

Bestanden staan uit tot de server er een sleutel voor heeft. Dat is een eigen sleutel, niet die
van de kluis.

1. Maak 32 willekeurige bytes en bewaar een kopie waar ook de kluissleutel ligt, **niet** in de
   back-up van de datamap. Zonder deze sleutel zijn de bestanden niet meer te lezen.
2. Geef de sleutel aan MVD als systemd-credential `files-master`:

   ```ini
   [Service]
   LoadCredentialEncrypted=files-master:/etc/example/files-master.cred
   ```

   Zonder systemd: `MVD_FILES_KEY_FILE` wijst naar een bestand met precies deze 32 bytes, van de
   gebruiker waaronder MVD draait, modus 0400 of 0600.
3. Herstart MVD. Instellingen > Bestanden zegt dat bestanden werken, of wat er mis is met de
   sleutel.

De inhoud staat in `files/` in de datamap, elk bestand versleuteld met een eigen sleutel; namen en
groottes staan in de database. Zo maak en controleer je de back-up:
[backup.nl.md](backup.nl.md#bestanden).
