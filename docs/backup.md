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

## Test a restore every month

1. Take last night's copy out of the backup, on another machine or in a new private directory.
2. Run `mvd backup verify` with the MVD version that runs in production.
   Bring the vault key from where it is stored apart.
3. Compare the counts with those of last month: a copy that is suddenly much smaller is wrong,
   even when it opens.
4. Remove the restored copy and the key.
