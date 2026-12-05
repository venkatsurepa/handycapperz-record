"""Unit tests for scripts/verify_proof.py and scripts/anchor.py. No network, no database, no secrets.

The chains are built here the way the database builds them (#353's recipe): entry_hash = sha256(salt || text),
row_hash = sha256(prev || entry_hash), the first prev being the chain's genesis. Needs the opentimestamps library
(requirements.txt) for the .ots files.
"""
import datetime as dt
import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "scripts"))
import anchor  # noqa: E402
import verify_proof  # noqa: E402

FAKE_OTS = "%s %s" % (sys.executable, HERE / "fake_ots.py")


def sha(b: bytes) -> bytes:
    return hashlib.sha256(b).digest()


def make_chain(texts, genesis_text):
    prev = sha(genesis_text.encode())
    out = []
    for i, text in enumerate(texts, start=1):
        salt = sha(b"salt %d %s" % (i, genesis_text.encode()))[:16]
        entry = sha(salt + text.encode("utf-8"))
        row = sha(prev + entry)
        out.append({"seq": i, "salt": salt, "text": text, "entry": entry, "prev": prev, "row": row})
        prev = row
    return out


def proof(chain, name, seq, stamp_seq, stamp_id, **ids):
    e = chain[seq - 1]
    return {"chain": name, "seq": seq, "kind": ids.pop("kind", "pick"), "pick_id": ids.get("pick_id"),
            "event_id": ids.get("event_id"), "salt": e["salt"].hex(), "hashed_text": e["text"],
            "prev_hash": e["prev"].hex(), "entry_hash": e["entry"].hex(), "row_hash": e["row"].hex(),
            "path": [x["entry"].hex() for x in chain[seq:stamp_seq]],
            "stamp": {"id": stamp_id, "seq": stamp_seq, "row_hash": chain[stamp_seq - 1]["row"].hex()}}


PICKS = make_chain(['{"v": 1, "kind": "pick", "pick_id": "a"}\n{"book": "dk", "price": -110}',
                    '{"v": 1, "kind": "pick", "pick_id": "b"}\n{"book": "fd", "price": 120, "team": "Montréal"}',
                    '{"v": 1, "kind": "result", "pick_id": "a"}\n{"result": "win"}'], "ev_pick_ledger_chain genesis")
CONFIG = make_chain(['{"v": 1, "kind": "config_event", "event_id": 18}\n{"action": "config_change"}'], "ev_config_chain genesis")


def daily_document(day, previous=None):
    return {"v": 1, "day": day, "scheme": "handycapperz +EV record anchor v1",
            "pick_chain": {"seq": 3, "picks": 2, "genesis": "00" * 32, "row_hash": PICKS[2]["row"].hex(), "stamp_id": 7,
                           "stamped_at": day + "T00:05:00.000000Z", "published_picks": 1},
            "config_chain": {"seq": 1, "events": 1, "genesis": "11" * 32, "row_hash": CONFIG[0]["row"].hex(), "stamp_id": 4,
                             "stamped_at": day + "T00:05:00.100000Z", "config_changes": 1},
            "previous_document_sha256": previous}


def row_for(document: dict, proofs=None):
    text = json.dumps(document)
    return {"document": text, "document_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(), "proofs": proofs or []}


def good_proofs():
    return [proof(PICKS, "pick", 2, 3, 7, pick_id="b"), proof(PICKS, "pick", 3, 3, 7, pick_id="a", kind="result"),
            proof(CONFIG, "config", 1, 1, 4, kind="config_event", event_id=18)]


class VerifyProofTest(unittest.TestCase):
    def test_good_proofs_fold(self):
        doc = daily_document("2026-12-10")
        for p in good_proofs():
            self.assertEqual(verify_proof.fold(p, doc), [], p["seq"])

    def test_each_tamper_is_found(self):
        doc = daily_document("2026-12-10")
        cases = {
            "entry_hash is not": lambda p: p.update(hashed_text=p["hashed_text"].replace("120", "125")),
            "path does not end": lambda p: p.update(path=p["path"][::-1] + ["00" * 32]),
            "stamp_id is not": lambda p: p["stamp"].update(id=8),
            "row_hash is not": lambda p: p.update(prev_hash="22" * 32),
        }
        for expected, tamper in cases.items():
            p = good_proofs()[0]
            tamper(p)
            problems = verify_proof.fold(p, doc)
            self.assertTrue(any(expected in x for x in problems), (expected, problems))

    def test_another_days_document_is_refused(self):
        doc = daily_document("2026-12-10")
        doc["pick_chain"]["row_hash"] = "33" * 32
        self.assertIn("the stamp's row_hash is not the one in the anchored document", verify_proof.fold(good_proofs()[0], doc))

    def test_command_line(self):
        with tempfile.TemporaryDirectory() as t:
            (Path(t) / "proofs.json").write_text(json.dumps(good_proofs(), ensure_ascii=False), encoding="utf-8")
            (Path(t) / "document.json").write_bytes(json.dumps(daily_document("2026-12-10")).encode())
            run = lambda *a: subprocess.run([sys.executable, str(HERE.parent / "scripts" / "verify_proof.py"), *a],  # noqa: E731
                                            cwd=t, capture_output=True, text=True, encoding="utf-8")
            ok = run("proofs.json", "b")
            self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
            self.assertIn("ok   pick entry 2", ok.stdout)
            self.assertIn("Montréal", ok.stdout)
            self.assertEqual(run("proofs.json", "18").returncode, 0)
            self.assertEqual(run("proofs.json", "zzz").returncode, 1)


class AnchorTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        os.environ["OTS_CMD"] = FAKE_OTS
        os.environ.pop("FAKE_OTS_HEIGHT", None)
        os.environ.pop("FAKE_OTS_FAIL", None)

    def tearDown(self):
        self.tmp.cleanup()

    def repo(self):
        return anchor.Repo(self.root)

    def test_paths(self):
        self.assertEqual(anchor.rel_dir("daily", "2026-12-10"), "days/2026/12/10")
        self.assertEqual(anchor.rel_dir("hourly", "2026-12-10T07:00:00Z"), "hours/2026/12/10/07")
        for kind, key in (("daily", "2026-12-10T07:00:00Z"), ("hourly", "2026-12-10"), ("daily", "../x"), ("weekly", "2026-12-10")):
            with self.assertRaises(anchor.AnchorError):
                anchor.rel_dir(kind, key)

    def test_stamp_writes_the_files_and_the_index(self):
        repo = self.repo()
        row = row_for(daily_document("2026-12-10"), good_proofs())
        anchor.stamp_one("daily", "2026-12-10", row, repo)
        d = self.root / "days/2026/12/10"
        self.assertEqual((d / "document.json").read_bytes(), row["document"].encode())
        self.assertEqual((d / "document.json.sha256").read_text(), row["document_sha256"] + "  document.json\n")
        self.assertEqual((d / "document.json.ots").read_bytes(), (d / "document.json.pending.ots").read_bytes())
        self.assertEqual(json.loads((d / "proofs.json").read_text(encoding="utf-8")), good_proofs())
        repo.save_index()
        e = json.loads((self.root / "index.json").read_text())["days"][0]
        self.assertEqual((e["day"], e["picks"], e["published_picks"], e["config_changes"], e["ots_status"], e["block_height"]),
                         ("2026-12-10", 2, 1, 1, "pending", None))
        self.assertEqual(set(e["files"]), {"document", "sha256", "ots", "pending_ots", "proofs"})
        self.assertEqual(repo.changed, [("daily", "2026-12-10", row["document_sha256"])])

    def test_a_rerun_is_idempotent_and_never_replaces_bytes(self):
        row = row_for(daily_document("2026-12-10"), good_proofs())
        anchor.stamp_one("daily", "2026-12-10", row, self.repo())
        ots = (self.root / "days/2026/12/10/document.json.ots").read_bytes()
        repo = self.repo()
        anchor.stamp_one("daily", "2026-12-10", row, repo)
        repo.save_index()
        self.assertEqual((self.root / "days/2026/12/10/document.json.ots").read_bytes(), ots)
        self.assertEqual(len(json.loads((self.root / "index.json").read_text())["days"]), 1)
        (self.root / "days/2026/12/10/document.json").write_bytes(b"{}")
        with self.assertRaisesRegex(anchor.AnchorError, "exists with other bytes"):
            anchor.stamp_one("daily", "2026-12-10", row, self.repo())

    def test_refusals(self):
        repo = self.repo()
        row = row_for(daily_document("2026-12-10"), good_proofs())
        bad_sha = dict(row, document_sha256="44" * 32)
        with self.assertRaisesRegex(anchor.AnchorError, "does not hash to its stored sha256"):
            anchor.stamp_one("daily", "2026-12-10", bad_sha, repo)
        with self.assertRaisesRegex(anchor.AnchorError, "names another scheme or key"):
            anchor.stamp_one("daily", "2026-12-11", row, repo)
        bad_proof = good_proofs()
        bad_proof[0]["hashed_text"] += " "
        with self.assertRaisesRegex(anchor.AnchorError, "does not fold"):
            anchor.stamp_one("daily", "2026-12-10", row_for(daily_document("2026-12-10"), bad_proof), repo)
        with self.assertRaisesRegex(anchor.AnchorError, "names 55+ as the one before, the record holds None"):
            anchor.stamp_one("daily", "2026-12-10", row_for(daily_document("2026-12-10", "55" * 32)), repo)
        os.environ["FAKE_OTS_FAIL"] = "1"
        with self.assertRaisesRegex(anchor.AnchorError, "ots stamp .* failed"):
            anchor.stamp_one("daily", "2026-12-10", row, repo)
        self.assertEqual(repo.changed, [])
        self.assertFalse((self.root / "days/2026/12/10/document.json.ots").exists())

    def test_the_days_chain_by_previous_sha(self):
        repo = self.repo()
        first = row_for(daily_document("2026-12-10"))
        anchor.stamp_one("daily", "2026-12-10", first, repo)
        with self.assertRaisesRegex(anchor.AnchorError, "the one before"):
            anchor.stamp_one("daily", "2026-12-11", row_for(daily_document("2026-12-11")), repo)
        anchor.stamp_one("daily", "2026-12-11", row_for(daily_document("2026-12-11", first["document_sha256"])), repo)
        self.assertEqual([c[1] for c in repo.changed], ["2026-12-10", "2026-12-11"])

    def test_hourly(self):
        repo = self.repo()
        doc = {"v": 1, "hour": "2026-12-10T07:00:00Z", "scheme": "handycapperz +EV record anchor hourly v1",
               "pick_chain": {"seq": 3, "row_hash": "66" * 32, "stamp_id": 9, "stamped_at": "x"},
               "config_chain": {"seq": 1, "row_hash": "77" * 32}, "previous_hourly_sha256": None}
        with self.assertRaisesRegex(anchor.AnchorError, "came with proofs"):
            anchor.stamp_one("hourly", "2026-12-10T07:00:00Z", row_for(doc, good_proofs()), repo)
        anchor.stamp_one("hourly", "2026-12-10T07:00:00Z", row_for(doc), repo)
        self.assertTrue((self.root / "hours/2026/12/10/07/document.json.ots").exists())
        self.assertFalse((self.root / "hours/2026/12/10/07/proofs.json").exists())
        self.assertNotIn("proofs", repo.entry("hourly", "2026-12-10T07:00:00Z")["files"])

    def test_bitcoin_confirmation_needs_every_explorer(self):
        repo = self.repo()
        row = row_for(daily_document("2026-12-10"))
        anchor.stamp_one("daily", "2026-12-10", row, repo)
        ots = self.root / "days/2026/12/10/document.json.ots"
        self.assertIsNone(anchor.confirm_in_bitcoin(ots, row["document_sha256"], ("a", "b"), fetch=None))
        os.environ["FAKE_OTS_HEIGHT"] = "900001"
        subprocess.run(FAKE_OTS.split() + ["upgrade", str(ots)], check=True)
        root = bytes.fromhex(row["document_sha256"])[::-1].hex()
        bhash = "88" * 32

        def fetch_with(merkle):
            def fetch(url):
                if url.endswith("/block-height/900001"):
                    return bhash.encode()
                if url.endswith("/block/" + bhash):
                    return json.dumps({"id": bhash, "height": 900001, "merkle_root": merkle}).encode()
                raise OSError("unexpected " + url)
            return fetch
        self.assertEqual(anchor.confirm_in_bitcoin(ots, row["document_sha256"], ("a", "b"), fetch_with(root)), 900001)
        with self.assertRaisesRegex(anchor.AnchorError, "merkle root"):
            anchor.confirm_in_bitcoin(ots, row["document_sha256"], ("a", "b"), fetch_with("99" * 32))

        def down(url):
            raise OSError("down")
        self.assertIsNone(anchor.confirm_in_bitcoin(ots, row["document_sha256"], ("a", "b"), down))
        with self.assertRaisesRegex(anchor.AnchorError, "is not a sha256 timestamp of"):
            anchor.confirm_in_bitcoin(ots, "aa" * 32, ("a",), fetch_with(root))

    def test_upgrade_all(self):
        repo = self.repo()
        row = row_for(daily_document("2026-12-10"))
        anchor.stamp_one("daily", "2026-12-10", row, repo)
        now = dt.datetime.now(dt.timezone.utc)
        self.assertEqual(anchor.upgrade_all(repo, now), [])
        self.assertEqual(anchor.upgrade_all(repo, now + dt.timedelta(hours=73)), ["daily 2026-12-10 (stamped %s)" % repo.entry("daily", "2026-12-10")["stamped_at"]])
        os.environ["FAKE_OTS_HEIGHT"] = "900002"
        root = bytes.fromhex(row["document_sha256"])[::-1].hex()
        orig = anchor.http_get
        anchor.http_get = lambda url: (b"ab" * 32 if "block-height" in url else
                                       json.dumps({"id": "ab" * 32, "height": 900002, "merkle_root": root}).encode())
        try:
            self.assertEqual(anchor.upgrade_all(repo, now), [])
        finally:
            anchor.http_get = orig
        e = repo.entry("daily", "2026-12-10")
        self.assertEqual((e["ots_status"], e["block_height"]), ("bitcoin", 900002))
        self.assertFalse((self.root / "days/2026/12/10/document.json.ots.bak").exists())
        self.assertNotEqual((self.root / "days/2026/12/10/document.json.ots").read_bytes(),
                            (self.root / "days/2026/12/10/document.json.pending.ots").read_bytes())

    def test_db_settings_fail_closed_and_the_password_stays_out_of_argv(self):
        saved = {k: os.environ.get(k) for k in ("PGHOST", "PGUSER", "PGDATABASE", "RECORD_DB_PASSWORD", "PGPASSWORD")}
        try:
            for k in saved:
                os.environ.pop(k, None)
            with self.assertRaisesRegex(anchor.AnchorError, "missing environment"):
                anchor.Db()
            os.environ.update({"PGHOST": "db.example", "PGUSER": "ev_record_anchor.x", "PGDATABASE": "postgres",
                               "RECORD_DB_PASSWORD": "pa:ss\\word", "PGPASSWORD": "other"})
            db = anchor.Db()
            line = Path(db.passfile).read_text()
            self.assertEqual(line, "db.example:5432:postgres:ev_record_anchor.x:pa\\:ss\\\\word\n")
            if os.name == "posix":
                self.assertEqual(stat.S_IMODE(os.stat(db.passfile).st_mode), 0o600)
            self.assertNotIn("RECORD_DB_PASSWORD", db.env)
            self.assertNotIn("PGPASSWORD", db.env)
            db.close()
            self.assertFalse(Path(db.passfile).exists())
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


if __name__ == "__main__":
    unittest.main()
