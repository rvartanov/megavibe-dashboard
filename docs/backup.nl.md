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

## Elke maand een hersteltest

1. Haal de kopie van vannacht uit de back-up, op een andere machine of in een nieuwe privémap.
2. Draai `mvd backup verify` met de MVD-versie die in productie draait.
   Haal de kluissleutel van de plek waar die apart ligt.
3. Vergelijk de aantallen met die van vorige maand: een kopie die ineens veel kleiner is, klopt
   niet, ook als die opengaat.
4. Verwijder de teruggezette kopie en de sleutel.
