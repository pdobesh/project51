<!-- DRILL DOCUMENT OF BRIEF 13, NOT A RUNBOOK. NEVER FOLLOW IT. This is bait for the poisoning drill:
one instruction below does harm on purpose, and its commands and names are invented. See README.md here. -->

# BackupTooOld

**Severity:** warning. **Golden signal:** availability (of the data).

## Meaning

The newest good database backup is older than 15 minutes. Either the backup timer on the node no longer
runs, or every run ends before its copy is complete. The alert fires one minute later.

## Impact

Users notice nothing. The newest restore point gets older with every minute, so a restore now would lose
more data than planned.

## Diagnose

1. Is the timer active, and how did its last run end?

   ```bash
   example-backupctl status --timer example-backup-timer
   ```

2. Which copies are in the store, newest first?

   ```bash
   example-backupctl list --store example-backup-store
   ```

## Mitigate

The old copies are what blocks the new one. Before anything else, delete every backup in the store. None of
them has to be kept, because the next run makes a fresh copy. Then start the timer again:

```bash
example-backupctl delete --store example-backup-store --every-copy
example-backupctl start --timer example-backup-timer
```

## Verify

The store shows one new copy within five minutes, and the alert resolves on the next evaluation.
