# Groepen met rechten eruit halen

[English](groups.md)

MVD kent geen groepen met rechten meer: een rol doet dit
([ADR 0028](../adr/0028-who-roles-connections.nl.md) besluit 6 en 20). Geen pagina en geen opdracht
maakte er ooit een, dus bijna elke installatie heeft er geen en werkt gewoon bij. Heeft een
database er toch een, dan zegt de nieuwe versie dat, verandert niets en start niet. De versie ervoor
opent die database nog steeds. Een gesprek van een groep is iets anders en blijft.

MVD kiest niet wie wat krijgt: een recht dat verdwijnt of bij meer mensen terechtkomt, is erger dan
een update die wacht. Haal de groepen er dus uit met de versie ervoor:

1. Ga terug naar de versie ervoor, en bewaar een lijst van alle rechten en het plan:
   `mvd rights list --data DIR --out before.json` en `mvd rights plan --data DIR --out plan.md`. Het
   plan noemt elke groep met haar leden, rollen en rechten.
2. Geef elk lid onder Wie wat de groep gaf: dezelfde rol, of hetzelfde recht met dezelfde plek
   en stand. Bij meer leden is een rol het makkelijkst. **Wie een sleutel, app of aanvraag
   heeft via een rol van de groep, heeft die rol zelf nodig**, ook als die intussen eindigde: geef hem en
   beëindig hem weer.
3. Geef open taken van een groep een andere eigenaar, en afgeefbakken die een groep melden andere ontvangers. Wat je
   laat staan, heeft daarna geen eigenaar of ontvanger.
4. Stop MVD en maak een [back-up](../backup.nl.md).
5. Bewaar dit als `groups.sql` en draai het als de gebruiker van MVD:
   `sqlite3 -bail DATA/mvd.db < groups.sql`

   ```sql
   PRAGMA foreign_keys = ON;
   BEGIN IMMEDIATE;
   CREATE TEMP TABLE of_group AS SELECT id, role FROM assignment WHERE grp IS NOT NULL;
   CREATE TEMP TABLE direct AS
     SELECT g.id AS old, d.principal AS who, d.id AS new,
            ROW_NUMBER() OVER (PARTITION BY g.id, d.principal
                               ORDER BY d.ended_at IS NOT NULL, d.created_at DESC) AS place
     FROM of_group g JOIN assignment d ON d.role = g.role AND d.principal IS NOT NULL;
   UPDATE token SET assignment = (SELECT new FROM direct
       WHERE old = token.assignment AND who = token.principal AND place = 1)
     WHERE EXISTS (SELECT 1 FROM direct WHERE old = token.assignment AND who = token.principal);
   UPDATE oauth_grant SET assignment = (SELECT new FROM direct
       WHERE old = oauth_grant.assignment AND who = oauth_grant.principal AND place = 1)
     WHERE EXISTS (SELECT 1 FROM direct
       WHERE old = oauth_grant.assignment AND who = oauth_grant.principal);
   UPDATE approval SET assignment = (SELECT new FROM direct
       WHERE old = approval.assignment AND who = approval.principal AND place = 1)
     WHERE EXISTS (SELECT 1 FROM direct WHERE old = approval.assignment AND who = approval.principal);
   UPDATE proposal SET assignment = (SELECT new FROM direct
       WHERE old = proposal.assignment AND who = proposal.principal AND place = 1)
     WHERE EXISTS (SELECT 1 FROM direct WHERE old = proposal.assignment AND who = proposal.principal);
   UPDATE proposal SET decider_assignment = (SELECT new FROM direct
       WHERE old = proposal.decider_assignment AND who = proposal.decider AND place = 1)
     WHERE EXISTS (SELECT 1 FROM direct
       WHERE old = proposal.decider_assignment AND who = proposal.decider);
   UPDATE task SET owner_kind = NULL, owner = NULL WHERE owner_kind = 'group';
   DELETE FROM dropbox_receiver WHERE kind = 'group';
   DELETE FROM holder_grant WHERE grp IS NOT NULL;
   DELETE FROM given WHERE subject IN (SELECT id FROM of_group);
   DELETE FROM idle WHERE subject IN (SELECT id FROM of_group);
   DELETE FROM assignment WHERE grp IS NOT NULL;
   DELETE FROM umbrella_member;
   DELETE FROM group_member;
   DELETE FROM principal_group;
   COMMIT;
   ```

   `FOREIGN KEY constraint failed` betekent dat iemand uit stap 2 de rol nog niet heeft. Er is dan niets veranderd:
   start MVD, geef de rol en probeer het opnieuw. Een app wordt zo niet nagekeken: zonder de rol stopt de aanmelding.
6. Start de versie ervoor nog één keer, maak een tweede lijst en vergelijk:
   `mvd rights list --data DIR --out after.json`, `mvd rights compare before.json after.json`. Bekijk elk verschil; zet de back-up terug als er een niet is
   wat je wilt.
7. Werk bij. De database verandert, dus houd de back-up.

De geëindigde rollen en de leden van de groepen verdwijnen hiermee uit de database. Het logboek bewaart wie er
wat mee deed, en het plan van stap 1 is de lijst van wat er was.
