# ADR 0030: Sleutels uit de kluis en meldingen voor een module

- Status: aangenomen, 02-01-2027, met bij alle vijf keuzes het advies. Aan de kant van MVD is geen code nodig; het werk staat onderaan
- Bouwt voort op: [ADR 0027](0027-modules.nl.md) deel D en E, [ADR 0012](0012-vault-by-role.nl.md),
  [ADR 0028](0028-who-roles-connections.nl.md), [bewaking](../domains/monitoring.md), [push](../push.nl.md)
- Wijzigt: ADR 0027 keuze 5 en besluit 22 en 23 (hieronder)
- English: [0030-module-keys-and-notices.md](0030-module-keys-and-notices.md)

## Aanleiding

De eerste module is een gateway naar AI-diensten. Die wil sleutels uit de kluis van MVD gebruiken, en mensen via MVD
laten weten dat er iets mis is. ADR 0027 ontwierp het eerste en liet het tweede open.
Het meeste van beide zit al in MVD. Dit ontwerp voegt daarom regels toe, en geen nieuw recht, tabel of pagina.

## De keuzes

| | Vraag | Advies | Andere mogelijkheid |
| --- | --- | --- | --- |
| 1 | Hoe komt een module aan een sleutel uit de kluis? | **Hij leest dat ene item met een eigen rol.** Een mens zegt ja per sleutel | Hij houdt eigen sleutels, buiten MVD, zoals nu |
| 2 | MVD is weg terwijl de module herstart | **Verbindingen met een sleutel uit de kluis wachten**, de rest werkt. Voorlopig geen kopie op schijf | Een verzegelde kopie van hooguit 7 dagen: altijd aan, maar een geheim buiten de kluis en een wijziging op zich |
| 3 | MVD accepteert de eigen sleutel van de module niet meer | **Hij houdt zijn sleutels 24 uur en waarschuwt**, daarna vergeet hij ze | Tot hij herstart (ADR 0027), of meteen: dan legt een verlopen sleutel alles stil |
| 4 | Hoe bereiken storingen van een module mensen? | **Via de bewaking**: één controle op zijn gezondheid | De module stuurt zelf berichten, met een recht om te sturen |
| 5 | En wat geen storing is? | **Blijft bij de module**: beveiliging, en eigen sleutels die bijna aflopen | Ook via MVD |

## Een sleutel uit de kluis

1. **Het recht is het bestaande**: `security.secret.read`, op het bereik van één item
   (`vault:<map>/%2F<merk>`), nooit op een map. Het is riskant, dus een jokerteken geeft het niet. Alleen de
   beheerder geeft het, sleutel voor sleutel. De module ziet de namen van andere items niet.
2. **Een eigen rol en een eigen token.** De rol heeft alleen die rechten, en het zien van de naam van die items, en wordt genoemd bij het goedkeuren van de
   module, zodat uitzetten van de module hem stopt. Een agent vervult de rol; zijn token staat in een bestand dat alleen de
   gebruiker van de module kan lezen. MVD opent een week voor het einde van het token een zaak.
3. **De module vraagt met wat er is**: `POST /api/security/secrets/read`. Een mens kiest in de module
   welk item bij welke verbinding hoort, na een verse aanmelding. Wat in het item staat bepaalt nooit
   naar welk adres het gaat.
4. **Wanneer**: bij de start en elk uur, gespreid, en alleen wat in gebruik is. Hooguit 20 sleutels: een
   nieuwe lezer die in 24 uur boven 500 lezingen komt, laat het alarm van de kluis afgaan.
5. **De waarde staat nooit op schijf, in een log of in een back-up van de module.** Komt er een andere waarde terug, dan
   behandelt de module die als een nieuwe sleutel, die van een ander account kan zijn. Hij vergelijkt zelf; MVD heeft daar geen versienummer voor nodig.
6. **In het logboek van MVD**: elke lezing en elke weigering, met de rol, de tijd, de map en het merk van het
   item. Nooit de waarde of de naam. De kluis laat zien wie een item het laatst las.
7. **Wat de module doet met een antwoord**:

   | Antwoord | Betekenis | De module |
   | --- | --- | --- |
   | 200 | de waarde | gebruikt hem |
   | 403, 404 | het recht of het item is weg | vergeet die waarde meteen |
   | 401 | zijn token is afgelopen of ingetrokken, of de module is uitgezet | waarschuwt; vergeet alle waarden als dit 24 uur duurt |
   | 429, 5xx, geen antwoord | MVD is weg, de kluis is dicht, of te veel lezingen | houdt wat hij heeft en waarschuwt |

   Een module die herstart zonder antwoord wacht alleen voor die verbindingen, en zegt dat in zijn gezondheid.
8. **Uitzetten van een module wist zijn geheugen niet meteen**, want hij krijgt dezelfde 401 als bij een verlopen token.
   Bij haast: beëindig het recht op de sleutel (403), of vervang de sleutel bij de aanbieder. Alleen dat laatste helpt
   tegen een programma dat zich niet aan de regels houdt.

Alleen lezen. Een aanmelding waarvan de sleutel bij gebruik verandert, en de aanmelding van een abonnement, blijven in de module.

## Een melding via MVD

9. **Een storing is een controle, geen bericht.** De module antwoordt op `GET /health` in de
   [vorm van onze eigen apps](../domains/monitoring.md#the-health-answer-of-our-own-apps): `pass`, `warn` of `fail`, met een paar
   onderdelen met vaste namen. MVD leest dat met een `http`-controle (`health = true`, ernst 2). Geen token en geen recht.
   Iedereen kan het antwoord lezen, dus er staan alleen vaste woorden in: geen namen, accounts, adressen of foutteksten.
10. **Weinig mails horen daarbij.** Twee slechte metingen openen een probleem en twee goede sluiten het; de stille uren gelden; met
    "Eerst de Concierge en de agents" horen mensen het alleen als niemand het op tijd oppakte of als zij iets moeten
    doen, en een probleem dat daarvoor al over is, geeft geen mail.
11. **Een bekend probleem blijft stil**, met diezelfde instelling aan, zolang iemand ermee bezig is: een notitie die dat zegt, of een taak die wacht met een datum, hooguit 14
    dagen. Anders komt er één herinnering per dag.
12. **Eén probleem tegelijk.** Een tweede onderdeel dat alleen waarschuwt komt bij het probleem, zonder nieuwe melding. Wordt het
    erger, van `warn` naar `fail`, dan komt er wel een. Blijkt dat te grof, dan kan een module per onderdeel rapporteren aan een `push`-controle met
    `monitoring.observation.record` op `check:<id>`; dat vraagt een recht, dus het wacht tot het nodig is.
13. **Niet dubbel.** Wie MVD kiest voor storingen, zet die soort in de module uit. Dat doet een mens, het gebeurt niet vanzelf.
14. **Beveiliging blijft bij de module**: een gewijzigde passkey, wachtwoord of koppeling met MVD. Die meldingen moeten ook aankomen als MVD
    weg is of als juist die koppeling veranderde. Een sleutel die binnen twee weken afloopt blijft daar ook: als controle was het
    twee weken lang een probleem en verborg het een echte storing.

## Wat er in ADR 0027 verandert

- Besluit 22: na een 401 houdt de module zijn sleutels 24 uur en niet tot hij herstart.
- Keuze 5 en besluit 23: de verzegelde kopie, daar aangeraden voor een gateway, wacht tot een herstart zonder MVD echt een probleem blijkt.

## Werk

- **MVD**: geen code. Een pagina voor bouwers met de tabel van besluit 7 en de stappen voor de rol; een test die één sleutel volgt van
  het ja tot het einde van het recht.
- **De module**: een keuze van de bron per verbinding, lezen en vergeten, en het gezondheidsantwoord. Elk met een tweede nakijkronde.
- **De beheerder**: geeft de rol elke sleutel, en voegt de controle toe.

## Niet gekozen

- **Een nieuw recht voor modules** of een eigen adres voor sleutels: dezelfde regel op twee plekken.
- **Het verkeer naar de aanbieder door MVD laten lopen**, zodat de module de sleutel nooit ziet: dan stopt alles met MVD (ADR 0027 besluit 16).
- **Een recht om mensen berichten te sturen** (`core.push.send`): een module kan er dan tien per uur sturen, zonder de agents eerst.
