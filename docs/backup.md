# Backups

[Nederlands](backup.nl.md)

## Make a consistent copy

Never copy the file of a running MVD: writes may still be in the file next to it (`-wal`).
Use SQLite's backup, which gives one state in one file:

```bash
umask 077
sqlite3 DATA/mvd.db ".backup 'COPY/mvd.db'"
```

Run it as the user MVD runs as, into a private directory, with a new file name each time.

## Check a copy

```bash
mvd backup verify --database COPY/mvd.db
```

It opens the copy read only, starts no server and writes nothing. It checks the whole file,
the schema of every part of MVD and the audit chain, and prints counts only. The exit code is
0 when all is well and 1 on any failure, so a timer can report it.

It refuses a file with writes next to it (a live database, or a plain file copy of one) and a
file that changes while it is read. A copy from an older version is fine: it says how many
parts the first start would upgrade. A copy from a newer version is refused.

SQLite keeps no checksum of the contents, so a changed byte inside a text can go unnoticed
outside the audit chain. Keep the SHA-256 of a copy with the copy if you want to see that too.

To compare the audit chain with an earlier checkpoint, use
`mvd audit verify COPY/mvd.db --checkpoint FILE`.

## Test a restore every month

1. Take last night's copy out of the backup, on another machine or in a new private directory.
2. Run `mvd backup verify` with the MVD version that runs in production.
3. Compare the counts with those of last month: a copy that is suddenly much smaller is wrong,
   even when it opens.
4. Remove the restored copy.
