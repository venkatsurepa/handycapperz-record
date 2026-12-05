# HandyCapperz +EV record

This repository is the public, Bitcoin-anchored record of HandyCapperz +EV picks and of every change to their
publication switches. Each day, a short summary of two hash chains kept in the HandyCapperz database is stamped with
[OpenTimestamps](https://opentimestamps.org), and the stamp is confirmed in a Bitcoin block a few hours later. After that
point nothing in the record can be changed, not even by HandyCapperz, without the change showing.

The page <https://www.handycapperz.com/record> lists the same files.

## What the record proves, and what it does not

- **It proves** that every published pick, its result, any correction to it, and every switch change were recorded
  before the Bitcoin block that holds that day's stamp, and have not been changed since.
- **It does not prove** that a pick was made before kickoff. The daily stamp is made just after midnight UTC (7 pm US
  Eastern), and a Bitcoin confirmation takes hours. Hourly stamps narrow the gap, but they still take hours to reach a block.
- **It does not show unpublished picks.** Their count for each day is fixed inside the stamped document (`picks` and
  `published_picks`), so it cannot be changed later. Their contents stay private.

## The files

```
index.json                       every day and hour, with its hash and its Bitcoin status
days/YYYY/MM/DD/
  document.json                  the exact bytes that were stamped
  document.json.sha256           their sha256
  document.json.pending.ots      the proof as the calendars first returned it (kept as it was)
  document.json.ots              the proof; once confirmed, it holds the Bitcoin attestation
  proofs.json                    every entry of that day (published picks, results, corrections, switch events), each
                                 with what is needed to fold it to the stamped document
hours/YYYY/MM/DD/HH/             the same for each hour, without proofs.json
scripts/verify_proof.py          checks one entry of proofs.json (Python standard library only)
scripts/anchor.py                what the hourly job runs
.github/workflows/anchor.yml     the hourly job: anyone can read exactly what runs
```

## Check it yourself

**A. The document existed at a time.** You need only `document.json` and `document.json.ots`.

1. Easiest: open <https://opentimestamps.org>, drop `document.json.ots`, then `document.json`. It shows
   "Success! Bitcoin block N attests existence as of DATE".
2. Or on a computer: `pip install opentimestamps-client`, then `ots verify document.json.ots`. This needs a Bitcoin node
   it can reach; a pruned Bitcoin Core node is enough. Without a node, `ots --no-bitcoin verify document.json.ots`
   prints the block height and the merkle root to look up. Compare them with the block on any two block explorers.
3. Check the hash: `sha256sum document.json` (macOS: `shasum -a 256 document.json`; Windows:
   `certutil -hashfile document.json SHA256`) must equal `document.json.sha256` and the hash on the page.

**B. The days form one unbroken line.** Each `document.json` names the sha256 of the day before
(`previous_document_sha256`; hours: `previous_hourly_sha256`). Hash the earlier file; it must match. A missing or
replaced day breaks every later link.

**C. A pick you saw is in the record, unchanged.** In the folder of the day it was published:

```
python3 ../../../../scripts/verify_proof.py proofs.json <pick_id>
```

It checks, using only sha256, that `entry_hash = sha256(salt + hashed_text)`, that
`row_hash = sha256(prev_hash + entry_hash)`, and that folding the path (`h = sha256(h + next)` for each entry) ends at the
row hash of the pick chain inside the stamped `document.json`. It prints the hashed text: the book, price, line, edge and
the time the pick was published. If you saw the pick in the app, it should match what you saw, with a `published_at`
no later than when you saw it. Its result (a later day) and any correction are checked the same way.

**D. A switch change happened when the record says.** Same command with the event's id: the switch event folds to the
config chain's row hash in the stamped document.

What a reader cannot check alone: that the database clock was honest within a day (the stamp bounds a pick from
above, not from below); and anything about entries whose proofs are not published.

## How it runs

`anchor.yml` runs hourly at :23 UTC, and by hand. It connects to the database as `ev_record_anchor`, a role that can
run exactly three functions:

- `fn_ev_record_anchor_pending()`: the documents not yet stamped;
- `fn_ev_record_anchor_read(kind, key)`: one document, its sha256 and (daily) its proofs. The proofs never include
  an unpublished pick: the database refuses;
- `fn_ev_record_mark_published(kind, key, sha256, target, reference)`: records where the document was published. It
  refuses a wrong hash and any reference except this repository's own path for that document.

For each pending document it checks that the bytes hash to the stored sha256, that every proof folds, and that the
document names the one before. Then it runs `ots stamp` (at least two calendars must answer), commits and pushes the
files, and only then marks the document published. Each run also upgrades every proof still waiting for Bitcoin. A
proof is shown as confirmed only when two block explorers (mempool.space and blockstream.info) both show the attested
merkle root at that height. If they show another root, the run stops. A proof still pending after 72 hours opens an
issue.

## Owner setup (once)

1. **The role's login** (done out of band; the password is never in git, a packet or a log). Generate a SCRAM
   verifier locally and run `ALTER ROLE ev_record_anchor LOGIN PASSWORD '<SCRAM-SHA-256$...>'` in the Supabase SQL
   editor.
2. **Environment** `record-anchor` (Settings → Environments). Restrict it to the `main` branch.
   - Secret `RECORD_DB_PASSWORD`: the plain password.
   - Variable `RECORD_DB_HOST`: the session pooler host (`aws-0-<region>.pooler.supabase.com`). GitHub's runners have
     no IPv6, and the direct `db.<ref>.supabase.co` host is IPv6 only.
   - Variable `RECORD_DB_USER`: `ev_record_anchor.<project ref>` (the pooler's form).
   - Variable `RECORD_DB_PORT`: `5432` (session mode). Variable `RECORD_DB_NAME`: `postgres`.
   - Variable `RECORD_DB_CA_PEM`: the Supabase CA certificate (Database settings → SSL configuration → download), so
     the connection is `verify-full`.
   The job fails closed if any of these is missing.
3. **Settings → Actions → General:** Workflow permissions "Read repository contents" (the job asks for
   `contents: write` itself). Do not allow Actions to approve pull requests.
4. **Branch protection on `main`:** only the owner and GitHub Actions may push; no force push, no deletion.
5. **First run:** Actions → anchor → Run workflow. Then check that the day appears in `index.json` and on the page.
