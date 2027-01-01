# ADR 0023: De Concierge draait in MVD zelf

- Status: voorgesteld, 22-12-2026. Alle vier de stappen zijn gebouwd en staan standaard uit ([concierge](../domains/concierge.md))
- Bouwt op: [ADR 0003](0003-roles-and-entities.nl.md) besluit 18, [ADR 0004](0004-concierge.nl.md),
  [ADR 0009](0009-concierge-watches.nl.md), [ADR 0011](0011-one-product.nl.md) besluiten 7 en 8
- Wijzigt: ADR 0004 besluit 1 ("MVD draait zelf geen model") en besluit 8 (wat hij ziet); vanaf
  stap 3 ook ADR 0009 besluit 3 (welke wijzigingen op een goedkeuring wachten)
- English: [0023-concierge-inside.md](0023-concierge-inside.md)

## Aanleiding

De beheerder wil dat de Concierge een AI in MVD zelf is, met volledige toegang tot wat MVD kan. Tot
nu toe wacht de rol `concierge` op een agent van buiten: MVD wekt die, hij meldt zich over MCP,
leest de wachtrij en antwoordt. Dat duurt minuten, hangt af van een sessie in een ander product, en
de kosten en de noodstop liggen buiten MVD.

Een AI met veel rechten die ook teksten van anderen leest, is een doelwit: een logregel, een pagina
of een mail kan woorden bevatten die op een opdracht lijken. De grenzen hieronder zitten daarom in
code. De instructies aan het model maken het alleen nuttig; geen beveiliging rust erop.

## Besluit

1. **MVD voert het gesprek met het model.** Een lus in de server pakt een bericht, vraagt het
   model, voert de gevraagde tools uit langs dezelfde weg als elke andere aanroeper (`run_tool`,
   `Core.perform`) en zet het antwoord in het gesprek. Een agent van buiten of een persoon kan de
   rol nog steeds vervullen. Alles werkt ook zonder.
2. **Een eigen agent, die bij MVD hoort.** Hij werkt als één agent (`concierge`) die de rol
   `concierge` vervult. MVD maakt beide zelf, met hun rechten, dus een AI kiezen en de sleutel geven
   is alles; werkt er iemand anders in de rol, dan geeft MVD die niet vanzelf rechten. De agent heeft
   geen sleutel, want die heeft hij niet nodig. Wie sleutels mag
   uitgeven en alle rechten van de rol heeft, kan er wel een maken, zoals bij elke agent; dat staat
   in het logboek. Eindigt de toewijzing, dan stopt zijn werk meteen. Hij werkt alleen als die rol,
   wat de agent verder ook mag.
3. **Wiens rechten.** Voor wat een persoon vraagt gebruikt hij de rechten die die persoon nu heeft
   (`Core.on_behalf`), binnen die van de rol: elke controle vraagt beide, op hetzelfde
   object. Zo hoort niemand van de Concierge wat die niet mag zien, en bepaalt de beheerder per recht wat de AI überhaupt ziet. Voor wat hij
   zelf begint (stap 3) gebruikt hij de rechten van de rol.
4. **Wie er vraagt.** Alleen het nieuwste bericht van een persoon in het eigen open gesprek, hooguit
   een dag oud en geschreven in de eigen browsersessie. Voor opzoeken volstaat een onthouden
   apparaat, want die sessie mag hetzelfde lezen; een wijziging vraagt de sterke aanmelding van ADR
   0004 besluit 6. Een bericht met een token krijgt een vaste tekst. Een bericht van een andere
   agent wacht op wie de rol van buiten vervult.
5. **Wat hij zonder vragen mag** (stap 2 en 3):

   | Soort | Een persoon vroeg erom | Hij begint er zelf mee |
   | --- | --- | --- |
   | Lezen, notities, taken, doorgeven | doet het | doet het |
   | Een wijziging in MVD die terug te draaien is | doet het | doet het en meldt het |
   | Wat naar buiten werkt (DNS, routes, publiceren, mail namens iemand) | doet het | vraagt eerst |
   | Een actie uit de eigen lijst van een machine | vraagt, met de exacte actie | vraagt eerst |
   | Een vrije opdracht op een server | vraagt, met de exacte opdracht | vraagt eerst |
   | Definitief wissen, toegang en rechten, geld | vraagt | vraagt |

   "Vraagt" is de bestaande goedkeuring: een persoon bevestigt de exacte aanroep met een sterke
   aanmelding. MVD bewaart die aanroep, voert hem na de goedkeuring één keer uit zonder het model
   opnieuw te vragen, en vertelt het resultaat. Riskante acties vragen altijd, ook in de rijen
   hierboven: een publiek DNS-record is er een. Hoeveel hij zelf mag
   beginnen is een instelling, standaard uit: niets, alleen taken (elke andere wijziging vraagt), of
   deze tabel. Uit zichzelf stuurt hij nog geen mail of melding.
6. **Wat nooit bij het model komt.** De waarde van een geheim (hij mag er een beheren en gebruiken
   zonder hem te zien), gesprekken tussen anderen en privéberichten, bestanden en hun namen,
   goedkeuringen, en de ruwe uitvoer van opdrachten op machines. Hij kan de eigen aanmeldmiddelen van een persoon niet gebruiken en
   geen goedkeuring geven. Een leestool krijgt hij alleen als de code die noemt, en een test faalt
   bij een nieuwe waar niemand over besloot.
   MVD zelf mag een bericht dat niet op tijd is gelezen doorgeven, als taak voor wie erin werd
   genoemd, in een gesprek waar een persoon dat heeft aangezet. Daar komt geen model aan te pas: het
   kijkt wie is genoemd en wat is gelezen, en een vast patroon zoekt naar een sleutel. In de taak staat niets uit het
   bericht, en wat in het bericht staat wordt niet uitgevoerd.
7. **Wat wel bij de aanbieder komt.** Het gesprek van de persoon met de Concierge, de naam van die
   persoon, en wat de tools teruggeven: pagina's en voorstellen daarvoor, registers, vaste waarden,
   taken, zaken, controles, incidenten, routes, certificaten, bezoekers als totalen, diensten, rollen, wie
   een account heeft, instellingen (van een geheim alleen of het er is), namen en adressen van machines, DNS-records ook van binnen,
   namen in de kluis, het besluitenlogboek en het logboek. Ook welke pagina's van MVD de persoon kan
   openen. De
   aanbieder bewaart het 30 dagen. Instellingen zegt dat op de plek waar je hem aanzet.
8. **Noodstop.** Eén schakelaar op de pagina Concierge en op de opdrachtregel van de server. Die
   houdt vast wat wacht en beëindigt wat loopt, ook een antwoord dat binnenkomt. Wie mag stoppen,
   kan altijd stoppen; hem weer laten werken is een riskante actie die een persoon beslist.
9. **Een kostenlimiet die klopt.** MVD zet vóór een verzoek opzij wat het hoogstens kan kosten, en
   doet het verzoek niet als de maand dan over de limiet gaat. Daarna komen de echte kosten ervoor
   in de plaats. Weet niemand die, dan blijft het hele bedrag meetellen. Er is ook een aantal
   antwoorden per uur en verzoeken per antwoord.
10. **Alles in het logboek.** Begin en eind van elk antwoord met het model, het aantal verzoeken en
    de kosten, en elke tool met het bericht dat de aanleiding was. Nooit een tekst.
11. **Aanbieder en model.** Anthropic via de eigen SDK, naar een adres dat vastligt in de code, met
    een eigen sleutel in de kluis. Weigert de veiligheidscontrole daar een verzoek, dan mag
    Anthropic het op een ander eigen model doen. Model en limiet zijn instellingen; het voorstel is
    Claude Opus 5.6 en 100 dollar per maand. De aanbieder zit achter één kleine module, zodat er
    een andere bij kan.
12. **Niets dubbel.** Een bericht wordt één keer opgepakt. Na een crash krijgt de persoon een tekst
    en vraagt het opnieuw; MVD herhaalt het werk nooit uit zichzelf.
    Een zaak of taak pakt hij wel opnieuw op; wat hij al wijzigde staat vast.

## Stappen

Elke stap staat uit tot de beheerder hem aanzet.

1. **Praten.** Hij antwoordt in het paneel en op de pagina, en leest alleen. Instellingen, limiet,
   noodstop, logboek.
2. **Doen wat een persoon vraagt**, volgens de tabel hierboven. Opdrachten op machines komen in stap 4.
3. **Zelf zaken, taken en verzoeken oppakken**, en doorgeven wat bij een andere rol hoort. De andere
   rollen volgen dan niet meer dezelfde zaken. Hij wordt niet gewekt voor een zaak die door zijn
   eigen werk is afgehandeld, en kijkt hooguit drie keer per dag naar hetzelfde onderwerp, dus hij
   kan zichzelf niet bezig houden. Wat hij vindt is een notitie bij de zaak voor iedereen die zaken
   mag lezen, dus hij leest minder dan voor een persoon. Met zijn eigen taken gaat het net zo: een
   reactie, en MVD sluit de taak of zet hem op wachten. Voor een
   taak doet hij alleen wat iedereen die erop schreef zelf ook mag.
4. **Een tool voor elke functie** die er nog geen heeft. Eerst de acties uit de eigen lijst van een
   machine. Een machine neemt opdrachten aan van een rol (ADR 0016), dus hier vraagt de rol, binnen
   de rechten van de persoon of van iedereen die op de taak schreef, en het eigen beleid van de
   machine moet de rol noemen. Een persoon keurt elke opdracht goed. Het model krijgt de status en
   de exitcode. Vrije opdrachten blijven erbuiten: zonder hun uitvoer, die besluit 6 bij het model
   weghoudt, heeft het er niets aan. Hij kan zaken sluiten (die weer open
   kunnen) en incidenten. Wat de andere pagina's doen krijgt een tool uit de route van de pagina
   zelf, zodat er één stel controles is. Wat toegang geeft blijft bij een persoon: bij rechten
   en sleutels kan hij niet, en rollen, mensen, diensten en instellingen kan hij lezen, niet wijzigen.

## Alternatieven

- **Een agent van buiten, zoals nu.** Geen sleutel en geen kosten in MVD, maar traag, en noodstop en
  limiet zijn niet van MVD. Het blijft mogelijk.
- **Een agentdienst bij de aanbieder.** Minder code, maar dan staan de lus, de geschiedenis en de
  antwoorden van de tools daar, en moet MVD van daaruit bereikbaar zijn.
- **Inloggen met een abonnement in plaats van een sleutel.** Bedoeld voor de eigen apps van de
  aanbieder.

## Gevolgen

- MVD krijgt een afhankelijkheid (de SDK van de aanbieder) en, eenmaal aangezet, één adres waar het
  verbinding mee maakt.
- Wat de tools teruggeven gaat het domein uit. Wie dat niet wil, laat hem uit of geeft de rol minder
  rechten.
- Terug: zet de aanbieder uit bij Instellingen. De tabellen blijven staan en doen geen kwaad.
