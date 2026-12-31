# Taking out groups that hold rights

[Nederlands](groups.nl.md)

MVD has no groups that hold rights any more: a role does this
([ADR 0028](../adr/0028-who-roles-connections.md) decisions 6 and 20). No page and no command ever
made one, so nearly every installation has none and updates by itself. When a database does have
one, the new version says so, changes nothing and does not start. The version before still
opens that database. A conversation of a group is something else and stays.

MVD does not choose who gets what: a right that disappeared or was given to more people would be
worse than an update that waits. So take the groups out with the version before:

1. Go back to the version before, and keep a list of all rights and the plan:
   `mvd rights list --data DIR --out before.json` and `mvd rights plan --data DIR --out plan.md`. The
   plan names every group with its members, its roles and its rights.
2. Give each member under Who what the group gave: the same role, or the same right with the same place
   and mode. For more than one member a role is easiest. **Whoever has a key, an app or a request
   through a role of the group needs that role directly**, also when it has ended since: give it and
   end it again.
3. Give open tasks of a group another owner, and drop boxes that tell a group other receivers. What you
   leave is without an owner or receiver afterwards.
4. Stop MVD and make a [backup](../backup.md).
5. Save this as `groups.sql` and run it as the user MVD runs as:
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

   `FOREIGN KEY constraint failed` means that somebody of step 2 does not have the role yet. Nothing was changed
   then: start MVD, give the role and try again. An app is not checked this way: without the role its sign-in stops.
6. Start the version before once more, make a second list and compare them:
   `mvd rights list --data DIR --out after.json`, `mvd rights compare before.json after.json`. Look at every difference; put the backup back when one is not
   what you want.
7. Update. The database changes, so keep the backup.

The ended roles and the members of the groups leave the database with this. The audit log keeps who did
what with them, and the plan of step 1 is the list of what there was.
