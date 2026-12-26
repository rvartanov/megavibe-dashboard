# Backups

[Nederlands](backup.nl.md)

## Make a consistent copy

Never copy the file of a running MVD: writes may still be in the file next to it (`-wal`).
Use SQLite's backup, which gives one state in one file:

```bash
umask 077
sqlite3 DATA/mvd.db ".backup 'COPY/mvd.db'"
sqlite3 VAULT/store.sqlite3 ".backup 'COPY/store.sqlite3'"
```

Run it as the user MVD runs as, into a private directory, with a new file name each time.

**Restore the two together.** Rights and old addresses in the database belong to places in the vault, so
use copies from the same run, and move, remove, restore or erase no vault items while a backup runs.

**Keep the vault key apart.** The vault file is encrypted, the key is not in it. Store the key
somewhere else than the backup: whoever has both has every secret, and without the key the
copy is worth nothing.

## Check a copy

```bash
mvd backup verify --database COPY/mvd.db --vault COPY/store.sqlite3 --key-file KEY
```

Give the database, the vault with its key, or both. It opens a copy read only, starts no
server and writes nothing. The exit code is 0 when all is well and 1 on any failure, so a
timer can report it. It prints counts only, never a name or a value.

- **Database:** the whole file, the schema of every part of MVD and the audit chain.
- **Vault:** the whole file, whether the key fits, and whether every folder name, item name,
  value and token row decrypts and passes its check, in memory.

The key file must be a private file (0400 or 0600) of the user who runs the check, or a
systemd credential. Use the key as you stored it away, not the one the server uses: then the
check shows that the stored key is the right one.

It refuses a file with writes next to it (a live database, or a plain copy of it with its side
file), a file that changes while it is read, and an empty copy. It cannot see that a plain copy
of only the main file misses the newest writes: such a copy opens, but is older than you think.
That is why the copy must come from SQLite's backup. A copy from an older version is fine: it says how many
parts the first start would upgrade. A copy from a newer version is refused.

In MVD's own database SQLite keeps no checksum of the contents, so a changed byte inside a
text can go unnoticed outside the audit chain. Keep the SHA-256 of a copy with the copy if you
want to see that too.

To compare the audit chain with an earlier checkpoint, use
`mvd audit verify COPY/mvd.db --checkpoint FILE`.

## Files

Files with messages and tasks ([files.md](files.md)) are not in the database but in `files/` in
the data directory. Copy **first the database, then `files/`**: contents are written before the
row that names them and stay a week after a removal, so every row in the copy has its file.

```bash
mvd files check --data DATA --decrypt 20
```

This compares the files on disk with the database and reads 20 of them whole, picked at random;
it changes nothing and prints counts only. Without `--decrypt` it needs no key. It works on a
restored copy too: a directory with `mvd.db` and `files/` next to each other. Files on disk that
the database does not know are normal there (they came after the copy of the database) and are
only counted. The exit code is 1 when a file is missing or does not open.

The key `files-master` belongs with the vault key, not in this backup.

## Copies of repositories

`repository-copies/` in the data directory holds the copies that MVD makes before it deletes a
repository at GitHub ([domains/security.md](domains/security.md#big-steps-at-github)). They are
plain files with private code: copy them along, encrypted like the rest. MVD does not need them to start.
MVD removes a copy after 90 days; a backup keeps it as long as the backup itself.

## Restore

1. Stop MVD. Put `mvd.db` and `files/` from the same backup in an empty private directory (0700,
   files 0600, of the user MVD runs as).
2. Check both: `mvd backup verify --database NEW/mvd.db` and
   `mvd files check --data NEW --decrypt 20`, with the key as MVD gets it.
3. Give a copy in `repository-copies/` that is older than 90 days and that you want to keep another
   name, or MVD removes it within the hour.
4. Move the directory into place, start MVD and look at Settings > Files.

After a real restore, a device that was signed out after the backup was made is signed in
again: use **Sign out all other devices** under Account.

## Test a restore every month

1. Take last night's copy out of the backup, on another machine or in a new private directory.
2. Run `mvd backup verify`, and `mvd files check --decrypt 20` when files are on, with the MVD version that runs in production.
   Bring the vault key, and the files key, from where they are stored apart.
3. Compare the counts with those of last month: a copy that is suddenly much smaller is wrong,
   even when it opens.
4. Remove the restored copy and the key.
