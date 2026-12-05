#!/usr/bin/env python3
"""Publish and OpenTimestamp the HandyCapperz +EV record documents.

    anchor.py run        stamp every pending document, commit and push the files, mark them published in the database,
                         then upgrade every proof still waiting for Bitcoin
    anchor.py upgrade    only the upgrade (no database access)

The database is reached as the role ev_record_anchor, whose whole authority is three functions:
fn_ev_record_anchor_pending(), fn_ev_record_anchor_read(kind, key) and fn_ev_record_mark_published(...).
Connection: PGHOST, PGPORT, PGUSER, PGDATABASE, PGSSLMODE (and PGSSLROOTCERT) from the environment; the password
only from RECORD_DB_PASSWORD, written to a mode-0600 PGPASSFILE that is deleted on exit. Nothing secret is put on a
command line or in a file of the repository.

Fail closed: a document whose bytes do not hash to the stored sha256, a proof that does not fold to the anchored
stamp, a broken link to the document before, an existing file with other bytes, or a Bitcoin attestation the block
explorers do not confirm stops the run with an error, and nothing is marked published.
"""
import argparse
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import verify_proof  # noqa: E402

REPO_URL = "https://github.com/venkatsurepa/handycapperz-record"
BLOB = REPO_URL + "/blob/main/"
DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
HOUR_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:00:00Z$")
HEX64 = re.compile(r"^[0-9a-f]{64}$")
PENDING_ALERT_HOURS = 72
DEFAULT_EXPLORERS = ("https://mempool.space/api", "https://blockstream.info/api")


class AnchorError(Exception):
    pass


def log(msg: str) -> None:
    print(msg, flush=True)


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def rel_dir(kind: str, key: str) -> str:
    if kind == "daily" and DAY_RE.match(key):
        return "days/%s/%s/%s" % (key[0:4], key[5:7], key[8:10])
    if kind == "hourly" and HOUR_RE.match(key):
        return "hours/%s/%s/%s/%s" % (key[0:4], key[5:7], key[8:10], key[11:13])
    raise AnchorError("bad kind/key %r %r" % (kind, key))


# ── database ─────────────────────────────────────────────────────────────────────────────────────────────
class Db:
    """psql with host/port/user/database from the environment and the password from a 0600 PGPASSFILE."""

    def __init__(self):
        missing = [v for v in ("PGHOST", "PGUSER", "PGDATABASE", "RECORD_DB_PASSWORD") if not os.environ.get(v)]
        if missing:
            raise AnchorError("missing environment: %s (fail closed)" % ", ".join(missing))
        self.dir = tempfile.mkdtemp(prefix="anchor-pg-")
        self.passfile = os.path.join(self.dir, "pgpass")
        esc = lambda s: s.replace("\\", "\\\\").replace(":", "\\:")  # noqa: E731
        fd = os.open(self.passfile, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write("%s:%s:%s:%s:%s\n" % (esc(os.environ["PGHOST"]), os.environ.get("PGPORT", "5432"),
                                          esc(os.environ["PGDATABASE"]), esc(os.environ["PGUSER"]),
                                          esc(os.environ["RECORD_DB_PASSWORD"])))
        self.env = {k: v for k, v in os.environ.items() if k != "RECORD_DB_PASSWORD" and k != "PGPASSWORD"}
        self.env["PGPASSFILE"] = self.passfile
        self.env["PGCONNECT_TIMEOUT"] = self.env.get("PGCONNECT_TIMEOUT", "20")
        self.env["PGAPPNAME"] = "handycapperz-record-anchor"
        self.psql = os.environ.get("PSQL", "psql")

    def close(self) -> None:
        shutil.rmtree(self.dir, ignore_errors=True)

    def run(self, sql: str, variables: dict) -> list:
        """Run a script; every output line is one JSON value. Variables are psql :'name' literals."""
        cmd = [self.psql, "-X", "-q", "-A", "-t", "-v", "ON_ERROR_STOP=1"]
        for k, v in variables.items():
            cmd += ["-v", "%s=%s" % (k, v)]
        cmd += ["-f", "-"]
        r = subprocess.run(cmd, input=sql, capture_output=True, text=True, encoding="utf-8", env=self.env, timeout=300)
        if r.returncode != 0:
            raise AnchorError("database call failed: %s" % r.stderr.strip()[:2000])
        return [json.loads(line) for line in r.stdout.splitlines() if line.strip()]

    def pending(self) -> list:
        rows = self.run("BEGIN READ ONLY;\n"
                        "SELECT row_to_json(p)::text FROM public.fn_ev_record_anchor_pending() p;\n"
                        "COMMIT;\n", {})
        for r in rows:
            rel_dir(r["kind"], r["key"])
            if not HEX64.match(r["document_sha256"] or ""):
                raise AnchorError("pending row with a bad sha256: %r" % r)
        return rows

    def read(self, kind: str, key: str) -> dict:
        rel_dir(kind, key)
        rows = self.run("BEGIN READ ONLY;\n"
                        "SELECT row_to_json(r)::text FROM public.fn_ev_record_anchor_read(:'kind', :'key') r;\n"
                        "COMMIT;\n", {"kind": kind, "key": key})
        if len(rows) != 1:
            raise AnchorError("read %s %s returned %d rows" % (kind, key, len(rows)))
        return rows[0]

    def mark(self, kind: str, key: str, sha: str) -> list:
        d = rel_dir(kind, key)
        if not HEX64.match(sha):
            raise AnchorError("bad sha256 %r" % sha)
        rows = self.run(
            "BEGIN;\n"
            "SELECT to_json(public.fn_ev_record_mark_published(:'kind', :'key', :'sha', 'public_repo', :'doc'))::text;\n"
            "SELECT to_json(public.fn_ev_record_mark_published(:'kind', :'key', :'sha', 'opentimestamps', :'ots'))::text;\n"
            "COMMIT;\n",
            {"kind": kind, "key": key, "sha": sha, "doc": BLOB + d + "/document.json", "ots": BLOB + d + "/document.json.ots"})
        return rows


# ── OpenTimestamps ───────────────────────────────────────────────────────────────────────────────────────
def ots_cmd() -> list:
    return os.environ.get("OTS_CMD", "ots").split()


def load_ots(path: Path):
    from opentimestamps.core.serialize import BytesDeserializationContext
    from opentimestamps.core.timestamp import DetachedTimestampFile
    return DetachedTimestampFile.deserialize(BytesDeserializationContext(path.read_bytes()))


def check_ots_digest(path: Path, sha: str) -> None:
    from opentimestamps.core.op import OpSHA256
    dtf = load_ots(path)
    if not isinstance(dtf.file_hash_op, OpSHA256) or dtf.file_digest.hex() != sha:
        raise AnchorError("%s is not a sha256 timestamp of %s" % (path, sha))


def bitcoin_attestations(path: Path, sha: str) -> list:
    """(height, merkle root as block explorers show it) of every Bitcoin attestation in the proof."""
    from opentimestamps.core.notary import BitcoinBlockHeaderAttestation
    check_ots_digest(path, sha)
    out = []
    for msg, att in load_ots(path).timestamp.all_attestations():
        if isinstance(att, BitcoinBlockHeaderAttestation):
            if len(msg) != 32:
                raise AnchorError("%s: a Bitcoin attestation on a %d-byte message" % (path, len(msg)))
            out.append((att.height, msg[::-1].hex()))
    return sorted(set(out))


def http_get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "handycapperz-record-anchor"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read()


def explorer_merkle_root(base: str, height: int, fetch=http_get) -> str:
    block_hash = fetch("%s/block-height/%d" % (base, height)).decode("ascii").strip()
    if not HEX64.match(block_hash):
        raise ValueError("block %d hash %r" % (height, block_hash[:80]))
    block = json.loads(fetch("%s/block/%s" % (base, block_hash)).decode("utf-8"))
    if block.get("height") != height or block.get("id") != block_hash:
        raise ValueError("block %d answered as %r" % (height, {k: block.get(k) for k in ("id", "height")}))
    root = block.get("merkle_root")
    if not isinstance(root, str) or not HEX64.match(root):
        raise ValueError("block %d without a merkle root" % height)
    return root


def confirm_in_bitcoin(path: Path, sha: str, explorers=None, fetch=None):
    """The lowest attested block height, if every explorer shows that block's merkle root; None if not attested yet.
    Raises if an explorer shows another merkle root (the proof would be false)."""
    fetch = fetch or http_get
    explorers = explorers or tuple(e for e in os.environ.get("RECORD_EXPLORERS", "").split(",") if e) or DEFAULT_EXPLORERS
    attestations = bitcoin_attestations(path, sha)
    if not attestations:
        return None
    height, root = attestations[0]
    for base in explorers:
        try:
            shown = explorer_merkle_root(base, height, fetch)
        except (OSError, ValueError) as e:
            log("warn: %s unreachable for block %d (%s); %s stays pending this run" % (base, height, e, path))
            return None
        if shown != root:
            raise AnchorError("%s: block %d merkle root %s, the proof %s says %s" % (base, height, shown, path, root))
    return height


# ── the repository ───────────────────────────────────────────────────────────────────────────────────────
class Repo:
    def __init__(self, root: Path):
        self.root = root
        self.index_path = root / "index.json"
        if self.index_path.exists():
            self.index = json.loads(self.index_path.read_text(encoding="utf-8"))
        else:
            self.index = {"v": 1, "repo": REPO_URL, "days": [], "hours": []}
        self.changed = []

    def save_index(self) -> None:
        self.index["days"].sort(key=lambda e: e["day"])
        self.index["hours"].sort(key=lambda e: e["hour"])
        self.index_path.write_bytes((json.dumps(self.index, indent=1, sort_keys=True) + "\n").encode("utf-8"))

    def entries(self, kind: str) -> list:
        return self.index["days" if kind == "daily" else "hours"]

    def entry(self, kind: str, key: str):
        field = "day" if kind == "daily" else "hour"
        return next((e for e in self.entries(kind) if e[field] == key), None)

    def previous_sha(self, kind: str, key: str):
        field = "day" if kind == "daily" else "hour"
        earlier = [e for e in self.entries(kind) if e[field] < key]
        return max(earlier, key=lambda e: e[field])["document_sha256"] if earlier else None

    def git(self, *args: str) -> str:
        r = subprocess.run(["git", *args], cwd=self.root, capture_output=True, text=True)
        if r.returncode != 0:
            raise AnchorError("git %s failed: %s" % (" ".join(args), r.stderr.strip()[:1000]))
        return r.stdout

    def commit_and_push(self, message: str, push: bool) -> bool:
        self.git("add", "--", "index.json", *[p for p in ("days", "hours") if (self.root / p).exists()])
        if not self.git("status", "--porcelain", "--", "index.json", "days", "hours").strip():
            return False
        self.git("commit", "-q", "-m", message)
        if push:
            try:
                self.git("push", "-q", "origin", "HEAD:main")
            except AnchorError:
                self.git("pull", "-q", "--rebase", "origin", "main")
                self.git("push", "-q", "origin", "HEAD:main")
        return True


# ── stamping ─────────────────────────────────────────────────────────────────────────────────────────────
def check_document(kind: str, key: str, row: dict, repo: Repo) -> dict:
    document = row["document"]
    sha = row["document_sha256"]
    if hashlib.sha256(document.encode("utf-8")).hexdigest() != sha:
        raise AnchorError("%s %s: the document does not hash to its stored sha256" % (kind, key))
    if "\r" in document or document.endswith("\n"):
        raise AnchorError("%s %s: the document is not one LF-free line" % (kind, key))
    doc = json.loads(document)
    expected_scheme = "handycapperz +EV record anchor v1" if kind == "daily" else "handycapperz +EV record anchor hourly v1"
    if doc.get("v") != 1 or doc.get("scheme") != expected_scheme or doc.get("day" if kind == "daily" else "hour") != key:
        raise AnchorError("%s %s: the document names another scheme or key" % (kind, key))
    link = doc.get("previous_document_sha256" if kind == "daily" else "previous_hourly_sha256")
    before = repo.previous_sha(kind, key)
    if link != before:
        raise AnchorError("%s %s: the document names %s as the one before, the record holds %s" % (kind, key, link, before))
    proofs = row.get("proofs") or []
    if kind == "hourly" and proofs:
        raise AnchorError("hourly %s came with proofs" % key)
    for p in proofs:
        problems = verify_proof.fold(p, doc)
        if problems:
            raise AnchorError("%s %s: proof %s %s does not fold: %s" % (kind, key, p.get("chain"), p.get("seq"), problems))
        if p.get("chain") == "pick" and p.get("pick_id") is None:
            raise AnchorError("%s %s: a pick proof without a pick_id" % (kind, key))
    return doc


def write_new(path: Path, data: bytes) -> None:
    if path.exists():
        if path.read_bytes() != data:
            raise AnchorError("%s exists with other bytes; refusing to replace it" % path)
        return
    path.write_bytes(data)


def stamp_one(kind: str, key: str, row: dict, repo: Repo) -> None:
    doc = check_document(kind, key, row, repo)
    sha = row["document_sha256"]
    d = repo.root / rel_dir(kind, key)
    d.mkdir(parents=True, exist_ok=True)
    document_path = d / "document.json"
    write_new(document_path, row["document"].encode("utf-8"))
    write_new(d / "document.json.sha256", ("%s  document.json\n" % sha).encode("ascii"))
    files = {"document": rel_dir(kind, key) + "/document.json", "sha256": rel_dir(kind, key) + "/document.json.sha256",
             "ots": rel_dir(kind, key) + "/document.json.ots", "pending_ots": rel_dir(kind, key) + "/document.json.pending.ots"}
    if kind == "daily":
        write_new(d / "proofs.json", (json.dumps(row.get("proofs") or [], indent=1, ensure_ascii=False) + "\n").encode("utf-8"))
        files["proofs"] = rel_dir(kind, key) + "/proofs.json"
    ots_path = d / "document.json.ots"
    if not ots_path.exists():
        r = subprocess.run(ots_cmd() + ["stamp", "-m", "2", "--timeout", "30", str(document_path)],
                           capture_output=True, text=True)
        if r.returncode != 0 or not ots_path.exists():
            raise AnchorError("ots stamp %s failed: %s" % (document_path, (r.stderr or r.stdout).strip()[:1000]))
    check_ots_digest(ots_path, sha)
    pending_path = d / "document.json.pending.ots"
    if not pending_path.exists():
        shutil.copyfile(ots_path, pending_path)
    check_ots_digest(pending_path, sha)
    entry = repo.entry(kind, key)
    if entry is None:
        entry = {"day" if kind == "daily" else "hour": key, "document_sha256": sha, "ots_status": "pending",
                 "block_height": None, "stamped_at": utc_now(), "files": files}
        if kind == "daily":
            entry.update({"picks": doc["pick_chain"]["picks"], "published_picks": doc["pick_chain"]["published_picks"],
                          "events": doc["config_chain"]["events"], "config_changes": doc["config_chain"]["config_changes"]})
        repo.entries(kind).append(entry)
    elif entry["document_sha256"] != sha:
        raise AnchorError("%s %s: the record holds sha256 %s, the database %s" % (kind, key, entry["document_sha256"], sha))
    repo.changed.append((kind, key, sha))


# ── upgrade ──────────────────────────────────────────────────────────────────────────────────────────────
def upgrade_all(repo: Repo, now: dt.datetime) -> list:
    """Upgrade every pending proof; returns the entries still pending after PENDING_ALERT_HOURS."""
    stale = []
    for kind in ("daily", "hourly"):
        for e in repo.entries(kind):
            if e["ots_status"] != "pending":
                continue
            key = e["day" if kind == "daily" else "hour"]
            ots_path = repo.root / e["files"]["ots"]
            backup = Path(str(ots_path) + ".bak")
            if backup.exists():
                backup.unlink()
            subprocess.run(ots_cmd() + ["upgrade", str(ots_path)], capture_output=True, text=True)
            if backup.exists():
                backup.unlink()
            height = confirm_in_bitcoin(ots_path, e["document_sha256"])
            if height is not None:
                e["ots_status"] = "bitcoin"
                e["block_height"] = height
                e["confirmed_at"] = utc_now()
                log("%s %s: in Bitcoin block %d" % (kind, key, height))
            else:
                stamped = dt.datetime.strptime(e["stamped_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)
                if now - stamped > dt.timedelta(hours=PENDING_ALERT_HOURS):
                    stale.append("%s %s (stamped %s)" % (kind, key, e["stamped_at"]))
    return stale


def report_stale(stale: list) -> None:
    if not stale:
        return
    log("warn: %d proof(s) pending for more than %d hours: %s" % (len(stale), PENDING_ALERT_HOURS, ", ".join(stale)))
    if not os.environ.get("GH_TOKEN"):
        return
    title = "OpenTimestamps proofs pending for more than %d hours" % PENDING_ALERT_HOURS
    existing = subprocess.run(["gh", "issue", "list", "--state", "open", "--search", title + " in:title", "--json", "number"],
                              capture_output=True, text=True)
    if existing.returncode == 0 and json.loads(existing.stdout or "[]"):
        return
    body = "Still waiting for a Bitcoin attestation:\n\n" + "\n".join("- " + s for s in stale)
    subprocess.run(["gh", "issue", "create", "--title", title, "--body", body], capture_output=True, text=True)


# ── main ─────────────────────────────────────────────────────────────────────────────────────────────────
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("mode", choices=("run", "upgrade"))
    ap.add_argument("--repo-dir", default=str(Path(__file__).resolve().parent.parent))
    ap.add_argument("--no-push", action="store_true", help="commit locally only (tests)")
    args = ap.parse_args(argv)
    repo = Repo(Path(args.repo_dir))
    push = not args.no_push

    if args.mode == "run":
        db = Db()
        try:
            pending = db.pending()
            log("%d document(s) pending" % len(pending))
            for p in pending:
                row = db.read(p["kind"], p["key"])
                if row["document_sha256"] != p["document_sha256"]:
                    raise AnchorError("%s %s: read and pending disagree on the sha256" % (p["kind"], p["key"]))
                stamp_one(p["kind"], p["key"], row, repo)
                repo.save_index()
                log("stamped %s %s %s" % (p["kind"], p["key"], p["document_sha256"]))
            if repo.changed:
                repo.commit_and_push("record: %d document(s) stamped" % len(repo.changed), push)
                for kind, key, sha in repo.changed:
                    db.mark(kind, key, sha)
                    log("marked %s %s published" % (kind, key))
        finally:
            db.close()

    stale = upgrade_all(repo, dt.datetime.now(dt.timezone.utc))
    repo.save_index()
    if repo.commit_and_push("record: proofs upgraded", push):
        log("upgraded proofs committed")
    report_stale(stale)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except AnchorError as e:
        print("ERROR: %s" % e, file=sys.stderr)
        sys.exit(1)
