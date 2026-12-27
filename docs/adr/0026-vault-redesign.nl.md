# ADR 0026: Een kluis die prettig werkt

- Status: aangenomen, 27-12-2026, met bij elke keuze de eerste mogelijkheid (#329). Het wordt gebouwd in de stappen onderaan
- Bouwt op: [ADR 0012](0012-vault-by-role.nl.md) (kluis per rol), [security](../domains/security.md)
- English: [0026-vault-redesign.md](0026-vault-redesign.md)

## Aanleiding

De kluis bewaart geheimen veilig en geeft ze onder de juiste toegang aan programma's. Voor mensen is het een lijst namen
met elk een waarde erachter. Waar een geheim voor is, wie het gebruikt, hoe oud het is en wat het hiervoor was, is niet
te zien. Vervangen en opruimen is daardoor gokken.

Wachtwoordbeheerders voor mensen hebben het meeste hiervan opgelost. [1Password](https://support.1password.com/1password-com-items/)
toont eerdere versies van een item, zet ze terug en bewaart verwijderde items
[30 dagen](https://support.1password.com/archive-delete-items/).
[Bitwarden](https://bitwarden.com/en-gb/help/getting-started-webvault/) bewaart de laatste vijf wachtwoorden van een login
en heeft overzichten van dubbele en zwakke. Wat zij niet weten en MVD wel: welk programma een geheim las, wanneer en via welke rol.

## De zes taken

| Taak | Nu | Voorstel |
| --- | --- | --- |
| Vinden | per map of op een deel van de naam | één zoekveld bovenaan; vindt ook de dienst, de gebruikersnaam en "waarvoor" |
| Toevoegen | naam en waarde | kies een soort en vul de velden in; MVD kan een sterk wachtwoord maken; de map van de rol wordt voorgesteld |
| Gebruiken | Toon, Kopieer | hetzelfde, en kopiëren zonder tonen |
| Vervangen | overschrijven | stap voor stap (keuze 4), en terug naar een eerdere versie |
| Delen | bij de rol, of door te verplaatsen | "Wie erbij kan" op het item, met Rol toevoegen |
| Opruimen | verwijderen, met een prullenbak (#328) | een lijst "Kijk hiernaar": ongebruikt, oud, verlopen, dubbel |

Op een telefoon is een item één pagina: naam en soort bovenaan, dan de velden met Kopieer erachter, dan "Gebruikt door", "Eerdere versies" en
"Wie erbij kan" als dichte blokken.

```
 <- roles / web
 Mailaccount                      Login
 Gebruikersnaam  person-a      [Kopieer]
 Wachtwoord      ******** [Toon][Kopieer]
 Adres           https://mail.example.test
 Waarvoor        Verstuurt de facturen
 Gewijzigd       12-03-2026 · oud: 9 maanden
 > Gebruikt door (2)  > Eerdere versies (3)
 > Wie erbij kan
 [Vervang]  [Wijzig]  [Meer]
```

## Keuzes

De eerste mogelijkheid is het advies.

**1. Waarvoor is de kluis?**
- **A. Voor diensten, agents en gedeelde accounts.** Iemands eigen logins blijven in de eigen wachtwoordbeheerder, die ze op elke
  site en telefoon invult.
- B. Ook voor persoonlijke logins. Dat vraagt een browserextensie en invullen op telefoons: veel werk, en een groot doelwit.

**2. Wat zit er in een item?**
- **A. Een soort met vaste velden**: login, sleutel of token, bestand (een sleutelbestand of certificaat), notitie. Alle hebben "waarvoor", adres, einddatum en
  notities; een login heeft een gebruikersnaam. De waarde die een programma krijgt blijft hetzelfde ene veld, dus voor programma's verandert er niets.
- B. Ook vrije velden met een eigen naam. Meer vrijheid, maar MVD kan er niets mee controleren en programma's gaan erop leunen.

**3. Hoe lang blijven eerdere versies?**
- **A. De laatste vijf, elk hooguit 90 dagen nadat hij is vervangen.** Genoeg om een vergissing te herstellen; een gelekt oud wachtwoord blijft niet eeuwig liggen.
- B. De laatste vijf, zonder einde.
- C. Geen, zoals nu.

Alleen een mens ziet een eerdere versie of zet die terug, met een passkey; een programma krijgt altijd de huidige.

**4. Hoe ver gaat het vervangen van een wachtwoord?**
- **A. Een lijst die je erdoorheen helpt.** MVD toont wie het geheim de laatste 30 dagen gebruikte en waar het met de hand is ingevuld, en neemt je mee:
  maak een nieuw, zet het bij de dienst, sla het op, vink elke gebruiker af. De oude versie blijft bij de hand tot iedereen de nieuwe las.
- B. MVD wijzigt het ook zelf bij de dienst, waar die een API heeft. Een latere stap, dienst voor dienst, elk met een eigen recht.

**5. Import en export?**
- **A. Import uit een bestand van een wachtwoordbeheerder** (CSV), met een voorbeeld vooraf en per item een map; het bestand wordt niet bewaard. **Export alleen als versleuteld
  bestand**, door een mens met een passkey, met een eigen recht.
- B. Alleen import. De [back-up](../backup.md) is dan de enige weg naar buiten.
- C. Ook export als leesbare tekst. Makkelijk om mee te nemen, en de makkelijkste manier om alles tegelijk te lekken.

**6. Hoe gaan de oude mappen naar de indeling van ADR 0012?**
- **A. Een hulp per groep.** MVD stelt een plek voor op grond van wie elk geheim de laatste 30 dagen las. Je bevestigt per rol, ongeveer tien items tegelijk.
  Oude adressen blijven werken en niemand krijgt meer toegang. Je kunt stoppen en een andere dag verdergaan.
- B. Alles in één keer uit één tabel. Sneller, en één fout raakt alles.

## Hoe het veilig blijft

- **Details zijn ook geheim.** Gebruikersnaam, adres en notities worden versleuteld zoals de waarde en vragen het recht om de naam van het item te zien;
  notities vragen het recht om de waarde te lezen, omdat mensen er codes in zetten.
- **Dubbele zonder waarden.** MVD vergelijkt hashes met een sleutel, in het geheugen gemaakt uit de kluissleutel en nooit bewaard. Het zegt alleen
  "hetzelfde als …" tegen wie beide items mag lezen; anders zou het verraden wat een onzichtbaar geheim is.
- **Leeftijd en gebruik** komen uit wat al wordt bijgehouden (wie welk item las, 30 dagen). "Ongebruikt" zegt dat ook zo: niet gelezen *door een
  programma in 30 dagen*; iemand die het ooit kopieerde is niet te zien.
- **Programma's merken niets.** Bestaande adressen, tokens en de oude API geven dezelfde waarde als voorheen.
- **De opslag verandert.** Details en versies krijgen eigen tabellen in het kluisbestand, naast de items, dus bestaande items worden niet
  omgezet. Het bestand verandert als de eerste gegevens worden opgeslagen of een mens voor het eerst een waarde vervangt, niet bij de update; vanaf dan weigeren een
  oudere MVD en de Secrets Service het. Vooraf wordt een back-up gemaakt en als proef teruggezet.

## Volgorde van bouwen

Elke stap is een eigen pull request die op zichzelf nut heeft; de stappen met een sterretje krijgen een onafhankelijke controle.

1. Itempagina en velden*, zoeken daarin.
2. Eerdere versies*.
3. "Kijk hiernaar": oud, ongebruikt, verlopen, dubbel*.
4. Stap voor stap vervangen.
5. Hulp naar de indeling van ADR 0012*.
6. Import, en versleutelde export*.
