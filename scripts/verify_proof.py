#!/usr/bin/env python3
"""Check that one entry of the HandyCapperz +EV record is in the anchored document, unchanged.

Standard library only. Usage, from a day's folder (days/YYYY/MM/DD):

    python3 verify_proof.py proofs.json <pick_id or event id> [document.json]

For each proof of that pick or event it checks, using only sha256:
  1. entry_hash = sha256(salt + hashed_text), with the text as UTF-8 bytes;
  2. row_hash = sha256(prev_hash + entry_hash);
  3. folding the path, h = sha256(h + next entry_hash) for each, ends at the stamp's row_hash;
  4. that stamp (id, seq, row_hash) is the one in document.json, the file that was OpenTimestamped.
It prints the hashed text (the pick's price, line, book and times, or the switch event) and exits 0 only if
every check passes.
"""
import hashlib
import json
import sys
from pathlib import Path


def sha256(data: bytes) -> bytes:
    return hashlib.sha256(data).digest()


def fold(proof: dict, document: dict) -> list:
    """Return the list of failed checks for one proof against the anchored document (empty = it holds)."""
    problems = []
    chain = proof.get("chain")
    if chain not in ("pick", "config"):
        return ["unknown chain %r" % chain]
    salt = bytes.fromhex(proof["salt"])
    entry = bytes.fromhex(proof["entry_hash"])
    prev = bytes.fromhex(proof["prev_hash"])
    row = bytes.fromhex(proof["row_hash"])
    if sha256(salt + proof["hashed_text"].encode("utf-8")) != entry:
        problems.append("entry_hash is not sha256(salt + hashed_text)")
    if sha256(prev + entry) != row:
        problems.append("row_hash is not sha256(prev_hash + entry_hash)")
    h = row
    for step in proof["path"]:
        h = sha256(h + bytes.fromhex(step))
    stamp = proof["stamp"]
    if h.hex() != stamp["row_hash"]:
        problems.append("the path does not end at the stamp's row_hash")
    anchored = document.get(chain + "_chain") or {}
    for key in ("stamp_id", "seq", "row_hash"):
        mine = stamp["id"] if key == "stamp_id" else stamp[key]
        if anchored.get(key) != mine:
            problems.append("the stamp's %s is not the one in the anchored document" % key)
    return problems


def main(argv: list) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")  # the hashed text may hold non-ASCII names (Windows consoles)
    if len(argv) not in (3, 4):
        print(__doc__.strip())
        return 2
    proofs_path = Path(argv[1])
    wanted = argv[2]
    document_path = Path(argv[3]) if len(argv) == 4 else proofs_path.with_name("document.json")
    proofs = json.loads(proofs_path.read_text(encoding="utf-8"))
    document = json.loads(document_path.read_bytes().decode("utf-8"))
    print("document.json sha256: %s (compare with document.json.sha256 and the page)"
          % hashlib.sha256(document_path.read_bytes()).hexdigest())
    matches = [p for p in proofs if str(p.get("pick_id")) == wanted or str(p.get("event_id")) == wanted]
    if not matches:
        print("no entry for %s in %s" % (wanted, proofs_path))
        return 1
    bad = 0
    for p in matches:
        problems = fold(p, document)
        label = "%s entry %s (%s)" % (p["chain"], p["seq"], p["kind"])
        if problems:
            bad += 1
            print("FAIL %s: %s" % (label, "; ".join(problems)))
        else:
            print("ok   %s folds to %s_chain.row_hash %s of the anchored document"
                  % (label, p["chain"], p["stamp"]["row_hash"]))
        print("     hashed text:\n       " + p["hashed_text"].replace("\n", "\n       "))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
