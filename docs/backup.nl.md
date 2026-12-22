# Back-ups

[English](backup.md)

## Een consistente kopie maken

Kopieer nooit het bestand van een draaiende MVD: er kunnen nog wijzigingen in het bestand
ernaast staan (`-wal`). Gebruik de back-up van SQLite; die geeft één toestand in één bestand:

```bash
umask 077
sqlite3 DATA/mvd.db ".backup 'KOPIE/mvd.db'"
```

Draai dit als de gebruiker waaronder MVD draait, naar een privémap, elke keer met een nieuwe
bestandsnaam.

## Een kopie controleren

```bash
mvd backup verify --database KOPIE/mvd.db
```

Dit opent de kopie alleen om te lezen, start geen server en schrijft niets. Het controleert
het hele bestand, het schema van elk onderdeel van MVD en de auditketen, en toont alleen
aantallen. De afsluitcode is 0 als alles goed is en 1 bij elke fout, zodat een timer het kan
melden.

Een bestand met wijzigingen ernaast (een database in gebruik, of een gewone bestandskopie
daarvan) wordt geweigerd, net als een bestand dat tijdens het lezen verandert. Een kopie van
een oudere versie is goed: er staat dan bij hoeveel onderdelen de eerste start zou bijwerken.
Een kopie van een nieuwere versie wordt geweigerd.

SQLite bewaart geen controlegetal van de inhoud, dus een veranderde byte in een tekst kan
buiten de auditketen onopgemerkt blijven. Bewaar de SHA-256 bij de kopie als je dat ook wilt
zien.

Vergelijk de auditketen met een eerder controlepunt met
`mvd audit verify KOPIE/mvd.db --checkpoint BESTAND`.

## Elke maand een hersteltest

1. Haal de kopie van vannacht uit de back-up, op een andere machine of in een nieuwe privémap.
2. Draai `mvd backup verify` met de MVD-versie die in productie draait.
3. Vergelijk de aantallen met die van vorige maand: een kopie die ineens veel kleiner is, klopt
   niet, ook als die opengaat.
4. Verwijder de teruggezette kopie.
