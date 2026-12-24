# Back-ups

[English](backup.md)

## Een consistente kopie maken

Kopieer nooit het bestand van een draaiende MVD: er kunnen nog wijzigingen in het bestand
ernaast staan (`-wal`). Gebruik de back-up van SQLite; die geeft één toestand in één bestand:

```bash
umask 077
sqlite3 DATA/mvd.db ".backup 'KOPIE/mvd.db'"
sqlite3 KLUIS/store.sqlite3 ".backup 'KOPIE/store.sqlite3'"
```

Draai dit als de gebruiker waaronder MVD draait, naar een privémap, elke keer met een nieuwe
bestandsnaam.

**Zet ze samen terug.** Rechten en oude adressen in de database horen bij plekken in de kluis. Gebruik dus
kopieën van dezelfde keer, en verplaats geen geheimen in de kluis terwijl een back-up loopt.

**Bewaar de kluissleutel apart.** Het kluisbestand is versleuteld, de sleutel staat er niet
in. Bewaar de sleutel ergens anders dan de back-up: wie allebei heeft, heeft elk geheim, en
zonder de sleutel is de kopie niets waard.

## Een kopie controleren

```bash
mvd backup verify --database KOPIE/mvd.db --vault KOPIE/store.sqlite3 --key-file SLEUTEL
```

Geef de database, de kluis met zijn sleutel, of allebei. Dit opent een kopie alleen om te
lezen, start geen server en schrijft niets. De afsluitcode is 0 als alles goed is en 1 bij elke
fout, zodat een timer het kan melden. Het toont alleen aantallen, nooit een naam of waarde.

- **Database:** het hele bestand, het schema van elk onderdeel van MVD en de auditketen.
- **Kluis:** het hele bestand, of de sleutel past, en of elke mapnaam, itemnaam, waarde en
  tokenregel te ontsleutelen is en door de controle komt, in het geheugen.

Het sleutelbestand moet een privébestand (0400 of 0600) zijn van de gebruiker die de controle
draait, of een systemd-credential. Gebruik de sleutel zoals je die hebt weggelegd, niet die van
de server: dan laat de controle zien dat de bewaarde sleutel de juiste is.

Een bestand met wijzigingen ernaast (een database in gebruik, of een gewone kopie daarvan met
het bestand ernaast) wordt geweigerd, net als een bestand dat tijdens het lezen verandert en een
lege kopie. Het is niet te zien dat een gewone kopie van alleen het hoofdbestand de nieuwste
wijzigingen mist: zo'n kopie gaat open, maar is ouder dan je denkt. Daarom moet de kopie van de
back-up van SQLite komen. Een kopie van
een oudere versie is goed: er staat dan bij hoeveel onderdelen de eerste start zou bijwerken.
Een kopie van een nieuwere versie wordt geweigerd.

In de eigen database van MVD bewaart SQLite geen controlegetal van de inhoud, dus een
veranderde byte in een tekst kan buiten de auditketen onopgemerkt blijven. Bewaar de SHA-256
bij de kopie als je dat ook wilt zien.

Vergelijk de auditketen met een eerder controlepunt met
`mvd audit verify KOPIE/mvd.db --checkpoint BESTAND`.

## Bestanden

Bestanden bij berichten en taken ([files.nl.md](files.nl.md)) staan niet in de database maar in
`files/` in de datamap. Kopieer **eerst de database, dan `files/`**: de inhoud wordt geschreven
vóór de regel die ernaar verwijst en blijft na verwijderen nog een week staan, dus elke regel in
de kopie heeft zijn bestand.

```bash
mvd files check --data DATA --decrypt 20
```

Dit vergelijkt de bestanden op schijf met de database en leest er 20 helemaal, willekeurig
gekozen; het wijzigt niets en toont alleen aantallen. Zonder `--decrypt` is geen sleutel nodig.
Het werkt ook op een teruggezette kopie: een map met `mvd.db` en `files/` naast elkaar. Bestanden
op schijf die de database niet kent, zijn daar normaal (ze kwamen na de kopie van de database) en
worden alleen geteld. De afsluitcode is 1 als een bestand ontbreekt of niet opengaat.

De sleutel `files-master` hoort bij de kluissleutel, niet in deze back-up.

## Kopieën van repositories

`repository-copies/` in de datamap bevat de kopieën die MVD maakt voordat het een repository bij
GitHub verwijdert ([domains/security.md](domains/security.md#big-steps-at-github)). Het zijn
gewone bestanden met privécode: neem ze versleuteld mee, zoals de rest. MVD heeft ze niet nodig om
te starten. MVD verwijdert een kopie na 90 dagen; in een back-up blijft die zo lang als de back-up zelf.

## Terugzetten

1. Stop MVD. Zet `mvd.db` en `files/` uit dezelfde back-up in een lege privémap (0700, bestanden
   0600, van de gebruiker waaronder MVD draait).
2. Controleer allebei: `mvd backup verify --database NIEUW/mvd.db` en
   `mvd files check --data NIEUW --decrypt 20`, met de sleutel zoals MVD die krijgt.
3. Geef een kopie in `repository-copies/` die ouder is dan 90 dagen en die je wilt houden een andere
   naam, anders verwijdert MVD die binnen het uur.
4. Zet de map op zijn plaats, start MVD en kijk bij Instellingen > Bestanden.

Na een echt herstel is een apparaat dat ná de back-up is uitgelogd weer ingelogd: gebruik
**Alle andere apparaten uitloggen** onder Account.

## Elke maand een hersteltest

1. Haal de kopie van vannacht uit de back-up, op een andere machine of in een nieuwe privémap.
2. Draai `mvd backup verify`, en `mvd files check --decrypt 20` als bestanden aanstaan, met de MVD-versie die in productie draait.
   Haal de kluissleutel, en die van de bestanden, van de plek waar ze apart liggen.
3. Vergelijk de aantallen met die van vorige maand: een kopie die ineens veel kleiner is, klopt
   niet, ook als die opengaat.
4. Verwijder de teruggezette kopie en de sleutel.
