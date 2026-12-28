# De nooddeur van een dienst

[English](emergency-door.md)

MVD is een ingang van de diensten die eraan gekoppeld zijn ([één aanmelding](sso.md)). Een dienst
met een eigen aanmelding houdt die ([connect-app.md](connect-app.md), Engels): ligt MVD plat, dan
gebruik je die en heb je deze pagina niet nodig. Een dienst waarvan MVD de enige ingang is, houdt
één nooddeur voor de beheerder ([ADR 0005](adr/0005-single-sign-on.nl.md) besluit 9): **standaard dicht, alleen
te openen op de machine zelf, en zichtbaar in een logboek**. Deze pagina zegt hoe je hem maakt,
gebruikt en sluit.

## Probeer eerst MVD zelf

De nooddeur is voor als MVD niet snel te herstellen is. Kijk eerst hiernaar:

| Wat je ziet | Wat je doet |
| --- | --- |
| Je kunt je niet aanmelden, maar MVD werkt | Op de machine: `mvd link --data MAP --origin https://mvd.example.test NAAM` geeft een link die één keer werkt, 15 minuten lang ([manieren om weer binnen te komen](sign-in.md)). Een dienst die alleen een passkey accepteert, weigert deze aanmelding; voeg dan eerst een passkey toe |
| Je kunt je thuis zonder internet niet aanmelden | Op de machine: `mvd password --data MAP NAAM` zet een nieuw wachtwoord ([manieren om weer binnen te komen](sign-in.md)) |
| MVD antwoordt niet | `systemctl status mvd` en `journalctl -u mvd -n 50`, en herstart hem daarna |
| MVD is stuk na een update | Ga terug naar de vorige versie **met de kopie van de database van vóór de update** |
| Alleen één dienst weigert je | Op de pagina Diensten: staat hij aan, en heb je er `core.service.use` voor? |

Wat nog werkt terwijl MVD plat ligt:

- **Een dienst met een eigen OpenID Connect-aanmelding** houdt de sessies die er zijn, hooguit tot
  ze aflopen. Nieuwe aanmeldingen mislukken.
- **Een dienst achter de aanmelding via de proxy** (forward sign-in) stopt voor iedereen bij het
  volgende verzoek, want de proxy vraagt het elke keer aan MVD.

## Welke deur past

### Een dienst achter de aanmelding via de proxy: een tunnel

De dienst luistert op een loopback-adres en de proxy stelt de vraag aan MVD. Wie zich met SSH op
de machine mag aanmelden, bereikt hem buiten de proxy om. Je hoeft dus niets voor te bereiden of
te wijzigen:

```bash
ssh -N -L 8080:127.0.0.1:8080 server-a
```

Open daarna `http://localhost:8080` op je eigen computer. Stop je het commando, dan is de deur
dicht.

- De dienst krijgt geen `X-MVD-*`-headers en weet dus niet wie je bent. Een dienst die zonder naam
  niets toont, heeft een eigen schakelaar nodig, zoals hieronder. Zet geen site in de proxy die de
  headers invult: iedereen die die site bereikt, is dan die persoon.
- Het SSH-logboek van de machine toont dat iemand zich aanmeldde, niet wat die in de dienst deed.
- Haal **nooit** `forward_auth` uit de site van de proxy om binnen te komen. Daarmee staat de
  dienst open voor iedereen die het adres kan bereiken.

### Een dienst met een eigen OpenID Connect-aanmelding: een lokale schakelaar

De dienst houdt één lokale aanmelding voor de beheerder. Die voldoet aan dit alles:

1. Standaard uit; de aanmeldpagina biedt hem niet aan zolang hij uit staat.
2. Alleen aan te zetten op de machine: met een commando, of een instelling in een bestand dat
   alleen de gebruiker van de dienst en root kunnen schrijven. Nooit via het web of de API.
3. Een eigen wachtwoord, lang en willekeurig, op een plek die je **zonder MVD** kunt bereiken. De
   kluis van MVD is zo'n plek niet.
4. Hij gaat vanzelf uit na een uur, of bij de volgende herstart. Kan de dienst dat niet, zet dan
   een wekker als je hem opent.
5. Openen, elke aanmelding, elke mislukte poging en sluiten staan in het logboek van de dienst.

Kan een dienst dit niet, dan gaat zijn oude login pas uit als er een andere deur is, bijvoorbeeld
de tunnel naar een adres waarop hij geen aanmelding vraagt.

## Openen, gebruiken, sluiten

1. **Schrijf op** hoe laat het is en waarom.
2. **Open** de deur op de machine.
3. **Doe alleen wat nodig is.** MVD herstellen gaat voor.
4. **Sluit** hem, en controleer vanaf een andere computer dat hij dicht is.
5. **Vernieuw het wachtwoord** van de deur, als hij er een heeft.
6. **Werkt MVD weer**, meld je dan op de gewone manier aan bij de dienst, lees het logboek van de
   dienst over de tijd dat de deur open was, en noteer het in het besluitenlog.

## De kaart per dienst

Vul deze in voor elke dienst voordat zijn oude login uitgaat. Bewaar hem bij de privénotities van
de omgeving, en ook op papier of op een apparaat dat zonder MVD werkt. Zet hem niet in deze
repository, en schrijf er nooit het wachtwoord op.

```text
Dienst:                  svc
Draait op:               server-a, gebruiker svc
Soort deur:              tunnel | lokale schakelaar
Openen:                  het exacte commando
Adres dan:               http://localhost:8080
Wachtwoord ligt in:      de naam van de plek, niet het wachtwoord
Sluit vanzelf:           na 1 uur | bij herstart | nee, zet een wekker
Sluiten:                 het exacte commando
Controle dat hij dicht is: het exacte commando, en wat het hoort te antwoorden
Logboek:                 waar openen en aanmelden te zien zijn
Laatst geprobeerd:       dd-mm-jjjj, door wie
```

## Probeer hem voordat je hem nodig hebt

Voordat de oude login van een dienst uitgaat, en daarna één keer per jaar:

1. Kies een rustig moment en vertel het de mensen die de dienst gebruiken.
2. Stop MVD: `systemctl stop mvd`. Elke dienst achter de aanmelding via de proxy weigert nu
   iedereen.
3. Volg de kaart, woord voor woord. Wat ontbreekt of niet klopt, zet je meteen op de kaart.
4. Sluit de deur en controleer dat hij dicht is.
5. Start MVD, meld je op de gewone manier aan bij de dienst, en vul "Laatst geprobeerd" in.

Een deur die nooit is geprobeerd, telt niet als deur.
