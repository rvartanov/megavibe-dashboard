# ADR 0012: De kluis ingedeeld per rol

- Status: aangenomen, 21-12-2026 (de beheerder vroeg erom: in de kluis staat alles door
  elkaar; deel hem in per rol, met lees- en schrijftoegang per map, groep mappen of item,
  passend bij de rolindeling)
- Bouwt op: [ADR 0003](0003-roles-and-entities.nl.md) (rollen, rechten met een stand,
  toewijzingen), [ADR 0011](0011-one-product.nl.md) (pagina's Rollen en Kluis),
  `docs/domains/security.md`
- English: [0012-vault-by-role.md](0012-vault-by-role.md)

## Aanleiding

De kluis kwam over uit de Secrets Service zoals hij was: mappen die per tool en per moment
gegroeid zijn, en toegang die aan losse tokens hangt (elk geïmporteerd token werd een eigen
agent met eigen rechten). Niemand ziet in één keer welke rol welk geheim nodig heeft, en een
rol intrekken beëindigt zijn toegang tot geheimen niet duidelijk. Toegang kan per map (een map
dekt zijn submappen), niet per item.

## Besluiten

1. **Indeling.** De mappen bovenaan volgen wie een geheim gebruikt:
   - `roles/<rol>/` voor de geheimen waar één rol mee werkt (bijvoorbeeld `roles/concierge/`);
   - `shared/<onderwerp>/` voor geheimen die meerdere rollen gebruiken, met een onderwerpnaam,
     geen toolnaam;
   - `people/<naam>/` voor de eigen geheimen van een persoon, alleen door die persoon te lezen;
   - `mvd/` gereserveerd voor de geheime instellingen van MVD zelf (ADR 0011 besluit 8).
   Een geheim staat op één plek. Daarbinnen zijn submappen vrij.
2. **Toegang hoort bij rollen.** Kluisrechten zijn rechten op een rol, niet op een token of
   agent; een entiteit komt alleen bij een geheim door een rol te vervullen. Eindigt de
   toewijzing, dan eindigt de toegang. De geïmporteerde rechten per token gaan naar rollen in
   één transactie per credential: de toewijzing wordt gemaakt en de bestaande credential
   eraan gekoppeld (zelfde digest, vervaldatum en intrekking, dus de client verandert niets)
   voordat zijn directe rechten verdwijnen.
3. **Twee niveaus, drie reikwijdtes.** *Lezen* is `security.folder.read` plus
   `security.secret.read`; *schrijven* voegt `security.secret.write` en
   `security.folder.create` toe. Elk kan gegeven worden op een map (dekt zijn submappen; zo
   geef je ook een groep mappen: een gezamenlijke bovenmap, bijvoorbeeld `shared/`), of op
   één item. Een item krijgt een eigen scope binnen de scope van zijn map, zo geschreven dat
   die nooit voor een submap kan worden aangezien; een recht op de map dekt het item dus nog
   steeds, en uitzonderingen werken als voorheen. De rechtencontrole van de kern verandert
   niet.
4. **Op de rollenpagina.** De detailpagina van een rol krijgt een kaart Kluis: regels met
   plek (kiezer over mappen en items), niveau (lezen of schrijven) en stand (vrij, melden,
   goedkeuren), opgeslagen via de gewone routes voor rechten. De kluispagina toont per map en
   item welke rollen erbij kunnen.
5. **Verhuizen zonder iets te breken, en zonder verder te reiken.** Waarden zijn versleuteld
   gebonden aan hun plek, dus verhuizen ontsleutelt en versleutelt opnieuw binnen één
   transactie (`security.secret.move`, riskant, in het logboek met oude en nieuwe plek, nooit
   de waarde). De verhuizing houdt de *werkelijke* toegang tot het item precies gelijk:
   - Vooraf berekent MVD wie het item nu bereikt (per principal en per credential, lezen en
     schrijven, met uitzonderingen en tokenbeperkingen) en wie het op de nieuwe plek zou
     bereiken. Wie de nieuwe plek erbij zou geven (een breder recht, een uitzondering die
     wegvalt) staat in het voorstel, en de verhuizing gaat niet door tot de beheerder dat
     aanvaardt of een uitzondering hem buiten houdt.
   - Wie het nu bereikt, blijft het bereiken: zijn recht krijgt dezelfde reikwijdte op de
     nieuwe plek (een itemscope, nooit de hele doelmap), en een credential die beperkt is tot
     de oude map krijgt de nieuwe itemscope erbij in zijn beperking, niets breder.
   - Elk verhuisd item houdt zijn oude adres als alias: de API en de compatibele Secrets
     Service-API vertalen de oude map en naam naar de nieuwe plek en controleren daar de
     toegang.
   - Het logboek telt het gebruik van aliassen per aanroeper. Een alias verdwijnt alleen als
     de beheerder dat bevestigt, op basis van een overzicht met het laatste gebruik per
     aanroeper; nooit op een timer, want een client die eens per maand leest lijkt stil
     zonder dat hij verhuisd is.
6. **Volgorde.** (a) Een inventaris van map- en itemnamen (nooit waarden) en van welke
   aanroepers wat lazen in de laatste 30 dagen, buiten de repository; (b) een voorsteltabel
   "item → nieuwe plek → rollen" voor de beheerder; (c) het bouwen (itemscope, verhuizen met
   alias, kaart Kluis); (d) een generale repetitie op een kopie van de kluis; (e) de
   verhuizing, dan de rechten naar rollen, dan de aliassen opruimen op het woord van de beheerder.

## Zoals gebouwd (22-12-2026)

- De itemscope is `vault:<map>/%2F<merk>`, met het merk (een hash met sleutel) van het item in plaats van
  zijn naam. Rechten en logboek bevatten dus geen itemnamen.
- "Alleen leesbaar voor die persoon" bij `people/<naam>/` is het begin: de persoon mag een rol toegang geven.
- `security.secret.move` is op beide plekken nodig. Alleen een mens die namens zichzelf handelt aanvaardt
  dat anderen toegang krijgen, en alleen wat die ook met een recht zou mogen geven; een agent kan hen alleen buiten houden. Een oud adres laten vervallen is een
  eigen actie (`security.alias.remove`) waarover een mens beslist.
- Nog niet gebouwd: de kluispagina stelt voor een nieuw geheim nog geen map van een rol voor, en een
  geïmporteerde credential aan een rol koppelen (besluit 2) hoort bij de verhuizing zelf (stap e).

## Gevolgen

- Het bouwen raakt geheimen en toegang: elke stap krijgt een onafhankelijke review voor de
  merge.
- Namen van echte mappen, items, rollen en diensten blijven buiten de repository; de
  voorsteltabel staat in de privédocumenten van de beheerder.
- Nieuwe geheimen komen meteen in de nieuwe indeling; de kluispagina stelt de map voor van de
  rol waarvoor de persoon werkt.
