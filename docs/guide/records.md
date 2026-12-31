# Manage records: integrity, retention, holds and exports

The **Records** page is where you prove the audit log is intact, decide how
long records are kept, keep single records from being purged, and download a
signed archive for a period.

Records is part of every edition: Preloop, Preloop Cloud and Preloop
Enterprise.

## Open Records

1. In the console sidebar, open **Audit**.
2. Click **Records**.

![Audit > Records with the audit integrity summary](../assets/screenshots/guide/records.png)

The page opens at `/console/settings/records`. It has five sections:
**Audit integrity**, **Signing keys**, **Retention**, **Legal holds** and
**Period exports**. Links at the top jump to each one.

What you see depends on your permissions:

| Section | View | Change |
| --- | --- | --- |
| Audit integrity, Signing keys, Period exports | View Audit Logs | Rotating a key needs Manage Policies |
| Retention, Legal holds | View Policies | Saving retention and placing or releasing holds need Manage Policies |

## Check audit integrity

The **Audit integrity** section shows the state of the hash chain:
**Enabled**, **Sealed rows**, **Unsealed rows**, **Last sealed**, **Pruned
below**, **Checkpoint interval** and **Latest checkpoint**.

Sealing runs in the background, so a few recent rows can be unsealed for a
short time. **Pruned below** is the point where retention removed old rows. It
is not a sign of tampering.

To verify the chain:

1. Choose a **Range**: **Last 10,000 rows**, **Whole chain** or **Custom
   sequence range**.
2. For a custom range, enter a **Start sequence** and an **End sequence**.
3. Click **Verify chain**.

A passing check shows that rows were not reordered, removed or edited after
they were sealed. It does not show that they were true when written.

### Verify offline

Under **Verify offline** the page prints the CLI command for the range you
picked. For example:

```bash
preloop audit verify --start-seq 1 --end-seq 10000
```

The CLI recomputes every hash on your machine. Click **Download public key**
and keep the key somewhere this deployment cannot write to.

The **Checkpoints** table lists signed checkpoints with their row count, time,
key id and signature.

## Rotate the signing key

The **Signing keys** section lists each key with its id, algorithm, creation
date and status. Click **Download .pub** to save a public key.

To rotate, click **Rotate key** and confirm. The old key is retired but stays
published, so signatures it already made stay valid. New signatures use the
new key.

## Set retention

The **Retention** section lists each record class and how many days it is
kept. The note above the table shows the floor, the default and the maximum.
Values below the floor are raised when you save.

1. Change the days for one or more record classes.
2. Click **Save retention**.

Under **Purge status** you can see whether purging is on, whether it runs as a
dry run, its UTC window and how long evidence payloads are kept. These are
set by the deployment. This page cannot start a purge. Click **Preview purge**
to see, per class, the cutoff date and how many records a purge would remove.

## Keep a record with a legal hold

A legal hold tells the purge to leave one record alone. It is a Preloop
control. It is not WORM storage or object lock: someone with database access
can still delete the row.

To place a hold:

1. In **Legal holds**, click **Place hold**.
2. Choose a **Resource type**: **Flow execution**, **Approval request**,
   **Evidence pack** or **Runtime session**.
3. Pick from **Recent records**, or paste the **Resource id**.
4. Enter a **Reason** of at least 8 characters.
5. Click **Place hold**.

To release a hold, click **Release** on its row, enter a reason and click
**Release hold**. Turn on **Show released** to see past holds.

## Export a period

**Period exports** builds a signed archive of the records for a date range.

1. Pick a **Start** date and an **End** date. The start is included and the
   end is not, so back-to-back periods do not overlap. One export covers at
   most 366 days.
2. Click **Export**.

The archive downloads and the page shows the file name, size, signing key and
signature. It also prints a command to check the file. It looks like this,
with your file name and key id filled in:

```bash
preloop evidence verify <downloaded-file> --public-key ./<key-id>.pub
```

The actor in an exported audit event uses the same label as the
[audit log](audit-events.md). For a recorded MCP client, it includes the
client and the member who signed in. The original event details and hash
remain available for verification.

Session artifacts from the period, such as transcripts, screenshots and
files, are included with a sha256 for each one.

## Related pages

- [Review audit events](audit-events.md)
- [Artifacts](artifacts.md)
- [Evidence storage](flows/evidence-storage.md)
- [Security and privacy](../security/security-privacy.md)
