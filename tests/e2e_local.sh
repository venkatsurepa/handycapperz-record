#!/usr/bin/env bash
# End-to-end proof of scripts/anchor.py against a real database built from the app repository's own migrations.
#
#   tests/e2e_local.sh <path to a handycapperz-app checkout that holds 20261204120000_ev_publication_config_chain>
#
# Local only: a throwaway initdb cluster on localhost (port 55499), a bare git repository as "origin", the fake OTS
# client (tests/fake_ots.py) and a local fake block explorer. No network, no secrets, nothing reaches production.
# The database is #330's fixture, #181's prod layer, #330, #353 and #389, built the way the app's own harness
# (scripts/test-ev-publication-config-chain-pg.sh) builds it; a published and an unpublished pick; the stamps and
# documents written at fixed instants; then ev_record_anchor is given a password (scram-sha-256 in pg_hba) and
# anchor.py runs as that role.
#
# Needs PostgreSQL 15+ binaries (initdb, pg_ctl, psql) on PATH or PG_BIN, git, and PYTHON (default python3) with
# the opentimestamps library installed (requirements.txt).
set -uo pipefail
app="${1:?usage: tests/e2e_local.sh <handycapperz-app checkout>}"
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
record_src="$(cd "$here/.." && pwd)"
bin="${PG_BIN:-$(dirname "$(command -v initdb)")}"
py="${PYTHON:-python3}"
port=55499
work="$(mktemp -d)"
failures=0
export PGOPTIONS='-c TimeZone=UTC' PGCLIENTENCODING=UTF8
cleanup() { "$bin/pg_ctl" -D "$work/pg" -m fast stop >/dev/null 2>&1 || true; [ -n "${srv_pid:-}" ] && kill "$srv_pid" 2>/dev/null; rm -rf "$work"; }
trap cleanup EXIT
check() { if [ "$2" = "$3" ]; then echo "ok   $1"; else echo "FAIL $1: expected [$2] got [$3]"; failures=$((failures + 1)); fi; }
lf() { local out="$work/$(basename "$1")"; tr -d '\015' < "$1" > "$out"; echo "$out"; }
psql_db() { "$bin/psql" -X -q -h localhost -p "$port" -U postgres -d bare -v ON_ERROR_STOP=1 "$@"; }
value() { psql_db -At -c "$1" 2>&1 | tr -d '\015'; }

h="$app/scripts/test-ev-publication-config-chain-pg.sh"
for f in "$h" "$app/supabase/migrations/20261204120000_ev_publication_config_chain.sql"; do
  [ -f "$f" ] || { echo "not found: $f"; exit 1; }
done

"$bin/initdb" -D "$work/pg" -U postgres -A trust -E UTF8 >/dev/null || exit 1
printf "port = %s\nlisten_addresses = 'localhost'\nunix_socket_directories = ''\n" "$port" >> "$work/pg/postgresql.conf"
cat > "$work/pg/pg_hba.conf" <<'EOF'
host all ev_record_anchor 127.0.0.1/32 scram-sha-256
host all ev_record_anchor ::1/128 scram-sha-256
host all all 127.0.0.1/32 trust
host all all ::1/128 trust
EOF
"$bin/pg_ctl" -D "$work/pg" -l "$work/pg.log" -w start >/dev/null || exit 1
"$bin/psql" -X -q -h localhost -p "$port" -U postgres -d postgres -c "CREATE DATABASE bare" >/dev/null || exit 1

# ── the database, as the app harness builds it ───────────────────────────────────────────────────────────
for f in 00_schema 00b_pinned_prod_functions 01_prod_layer_20261117 02_post_250_20261023060000; do
  psql_db -f "$(lf "$app/scripts/fixtures/ev-pick-generator/$f.sql")" >/dev/null 2>"$work/$f.err" || { echo "FAIL fixture $f"; head -5 "$work/$f.err"; exit 1; }
done
awk '/^psql_db >\/dev\/null <<.SQL. \|\| \{ echo "FAIL cron stub/{f=1; next} f&&/^SQL$/{exit} f{print}' "$(lf "$h")" > "$work/layer.sql"
awk '/^CREATE FUNCTION u\(t text\) RETURNS uuid/{f=1} f&&/^SQL$/{exit} f{print}' "$(lf "$app/scripts/test-ev-pick-generator-pg.sh")" > "$work/helpers_a.sql"
awk '/^-- n synthetic picks of one cell, each on its own game/{f=1} f&&/^SQL$/{exit} f{print}' "$(lf "$app/scripts/test-ev-pick-generator-pg.sh")" > "$work/helpers_b.sql"
for f in layer helpers_a; do [ -s "$work/$f.sql" ] || { echo "FAIL $f.sql not extracted"; exit 1; }; done
psql_db -f "$work/layer.sql" >/dev/null || { echo "FAIL layer"; exit 1; }
psql_db -f "$work/helpers_a.sql" >/dev/null || { echo "FAIL helpers a"; exit 1; }
psql_db --single-transaction -f "$(lf "$app/supabase/migrations/20261113120000_ev_pick_generator.sql")" >/dev/null 2>"$work/330.err" || { echo "FAIL #330"; head -5 "$work/330.err"; exit 1; }
psql_db -f "$work/helpers_b.sql" >/dev/null || { echo "FAIL helpers b"; exit 1; }
psql_db --single-transaction -f "$(lf "$app/supabase/migrations/20261121130000_ev_pick_ledger_chain.sql")" >/dev/null 2>"$work/353.err" || { echo "FAIL #353"; head -5 "$work/353.err"; exit 1; }
psql_db -c "INSERT INTO ev_publication_events (action, reason, details) VALUES ('enabled', 'Initial publication of +EV Bets (US-licensed books)', '{}')" >/dev/null || exit 1
psql_db --single-transaction -f "$(lf "$app/supabase/migrations/20261204120000_ev_publication_config_chain.sql")" >/dev/null 2>"$work/389.err" || { echo "FAIL #389"; head -5 "$work/389.err"; exit 1; }
render() { sed -e "s/__SPORT__/NBA/g" -e "s/__MARKET__/spread/g" -e "s/__KIND__/original/g" -e "s/__UPDATED_BY__/owner/g" -e "s/__NOTE__/e2e on/g" -e "s/__PACKET__/e2e/g" "$(lf "$1")"; }
psql_db >/dev/null <<'SQL' || { echo "FAIL gate"; exit 1; }
SET session_replication_role = replica;
UPDATE ev_pick_publication_cells SET gate_pass = true, checked_on = current_date, checked_at = now()
 WHERE sport = 'NBA' AND market_type = 'spread' AND pick_kind = 'original';
SET session_replication_role = origin;
SQL
render "$app/supabase/switches/TEMPLATE-cell-on.sql" > "$work/on.sql"; render "$app/supabase/switches/TEMPLATE-master-on.sql" > "$work/master.sql"
psql_db --single-transaction -f "$work/on.sql" >/dev/null 2>&1 && psql_db --single-transaction -f "$work/master.sql" >/dev/null 2>&1 || { echo "FAIL switches"; exit 1; }
published="$(value "SELECT fx_live('E2', 'NBA', 'spread')")"
unpublished="$(value "SELECT fx_live('E1', 'NHL', 'h2h')")"
check "fixture: one published pick, one unpublished" "t|f" \
  "$(value "SELECT (SELECT published_at IS NOT NULL FROM ev_pick_ledger WHERE pick_id::text = '$published') || '|' || (SELECT published_at IS NOT NULL FROM ev_pick_ledger WHERE pick_id::text = '$unpublished')" | sed 's/true/t/g; s/false/f/g')"
at() { echo "((current_date + $1)::timestamp + time '$2') AT TIME ZONE 'UTC'"; }
value "SELECT fn_ev_pick_chain_stamp_at($(at 1 00:04:59))" >/dev/null
value "SELECT fn_ev_config_chain_stamp_at($(at 1 00:05:00))" >/dev/null
value "SELECT fn_ev_pick_chain_stamp_at($(at 1 00:05:00))" >/dev/null
check "fixture: the day's document and the 00:00 hourly document are written" "2" "$(value "SELECT fn_ev_record_anchor_documents_at($(at 1 01:10:00))")"
D0="$(value "SELECT current_date")"; D0P="$(value "SELECT to_char(current_date, 'YYYY/MM/DD')")"
H0P="$(value "SELECT to_char(current_date + 1, 'YYYY/MM/DD')")/00"; H0="$(value "SELECT to_char(current_date + 1, 'YYYY-MM-DD')")T00:00:00Z"
SHA_D="$(value "SELECT encode(document_sha256, 'hex') FROM ev_record_anchor_documents WHERE day = current_date")"
SHA_H="$(value "SELECT encode(document_sha256, 'hex') FROM ev_record_anchor_hourly")"
PW='e2e:pass\word'
psql_db -c "ALTER ROLE ev_record_anchor LOGIN PASSWORD 'e2e:pass\\word'" >/dev/null || exit 1

# ── the record repository: a bare origin and a clone holding this branch's files ─────────────────────────
git init -q --bare -b main "$work/origin.git"
git clone -q "$work/origin.git" "$work/rec" 2>/dev/null
cp -r "$record_src/scripts" "$record_src/index.json" "$work/rec/"
(cd "$work/rec" && git -c core.autocrlf=false add -A && git -c user.name=e2e -c user.email=e2e@invalid commit -q -m init && git push -q origin HEAD:main) || exit 1
git -C "$work/rec" config user.name e2e; git -C "$work/rec" config user.email e2e@invalid

wp() { if command -v cygpath >/dev/null 2>&1; then cygpath -m "$1"; else echo "$1"; fi; } # Git Bash: a path for Windows programs
run_anchor() { # mode, extra env as NAME=VALUE...
  local mode="$1"; shift
  (cd "$work/rec" || exit 1
   export PGHOST=localhost PGPORT="$port" PGUSER=ev_record_anchor PGDATABASE=bare PGSSLMODE=disable RECORD_DB_PASSWORD="$PW"
   export PSQL="$(wp "$bin")/psql" OTS_CMD="$(wp "$py") $(wp "$here")/fake_ots.py"
   local kv; for kv in "$@"; do export "$kv"; done
   "$py" scripts/anchor.py "$mode") 2>&1 | tr -d '\015'
}
origin_commits() { git -C "$work/origin.git" rev-list --count main; }

# ── a wrong password fails closed: nothing written, nothing marked ───────────────────────────────────────
out="$(PW=wrong; run_anchor run)"
check "wrong password: the run fails, no commit, nothing marked" "1|1|0" \
  "$(grep -c 'ERROR: database call failed' <<<"$out")|$(origin_commits)|$(value "SELECT count(*) FROM ev_record_anchor_documents WHERE published <> '[]'")"

# ── the run ──────────────────────────────────────────────────────────────────────────────────────────────
out="$(run_anchor run)"
check "run: two documents pending, both stamped and marked; one commit pushed" "1|2|2|2" \
  "$(grep -c '^2 document(s) pending$' <<<"$out")|$(grep -c '^stamped ' <<<"$out")|$(grep -c '^marked ' <<<"$out")|$(origin_commits)"
[ "$(grep -c '^marked ' <<<"$out")" = "2" ] || echo "$out" | tail -5
git -C "$work/rec" fetch -q origin
files="$(git -C "$work/rec" ls-tree -r --name-only origin/main -- days hours | sort | tr '\n' ' ')"
check "run: the day's five files and the hour's four are in origin" \
  "days/$D0P/document.json days/$D0P/document.json.ots days/$D0P/document.json.pending.ots days/$D0P/document.json.sha256 days/$D0P/proofs.json hours/$H0P/document.json hours/$H0P/document.json.ots hours/$H0P/document.json.pending.ots hours/$H0P/document.json.sha256 " "$files"
check "run: document.json is byte-exact the stored document" "t|t" \
  "$([ "$(sha256sum "$work/rec/days/$D0P/document.json" | cut -c1-64)" = "$SHA_D" ] && echo t)|$([ "$(sha256sum "$work/rec/hours/$H0P/document.json" | cut -c1-64)" = "$SHA_H" ] && echo t)"
check "run: proofs.json holds the published pick and never the unpublished one" "1|0" \
  "$(grep -c "\"pick_id\": \"$published\"" "$work/rec/days/$D0P/proofs.json")|$(grep -c "$unpublished" "$work/rec/days/$D0P/proofs.json")"
vp="$(cd "$work/rec/days/$D0P" && "$py" "$work/rec/scripts/verify_proof.py" proofs.json "$published" 2>&1 | tr -d '\015')"; rc=$?
check "run: verify_proof.py folds the published pick to the anchored document" "0|1" "$rc|$(grep -c '^ok   pick entry' <<<"$vp")"
check "run: the database holds both references on the document, #353's daily stamp and the config daily stamp; nothing pending" \
  "2|2|2|1|0" \
  "$(value "SELECT jsonb_array_length(published) FROM ev_record_anchor_documents WHERE day = current_date")|$(value "SELECT jsonb_array_length(published) FROM ev_pick_ledger_chain_stamps WHERE kind = 'daily' AND day = current_date")|$(value "SELECT jsonb_array_length(published) FROM ev_config_chain_stamps WHERE day = current_date")|$(value "SELECT count(*) FROM ev_record_anchor_hourly WHERE published @> '[{\"target\": \"opentimestamps\", \"reference\": \"https://github.com/venkatsurepa/handycapperz-record/blob/main/hours/$H0P/document.json.ots\"}]'")|$(value "SELECT count(*) FROM fn_ev_record_anchor_pending()")"
check "run: index.json lists both, pending in Bitcoin" "2026|1|1|pending|pending" \
  "$("$py" -c "import json,sys; d=json.load(open(sys.argv[1])); print('2026' if d['v']==1 else 'x', len(d['days']), len(d['hours']), d['days'][0]['ots_status'], d['hours'][0]['ots_status'], sep='|')" "$work/rec/index.json" | sed "s/^2026|/2026|/")"
out="$(run_anchor run)"
check "run again: nothing pending, no new commit" "1|0|2" "$(grep -c '^0 document(s) pending$' <<<"$out")|$(grep -c '^stamped ' <<<"$out")|$(origin_commits)"

# ── upgrade: the day's proof reaches Bitcoin; both explorers must show the block's merkle root ───────────
mkdir -p "$work/ex/a/block-height" "$work/ex/a/block" "$work/ex/b/block-height" "$work/ex/b/block"
BH="$(printf 'ab%.0s' {1..32})"; ROOT="$("$py" -c "import sys; print(bytes.fromhex(sys.argv[1])[::-1].hex())" "$SHA_D")"
for e in a b; do printf '%s' "$BH" > "$work/ex/$e/block-height/912345"; printf '{"id": "%s", "height": 912345, "merkle_root": "%s"}' "$BH" "$ROOT" > "$work/ex/$e/block/$BH"; done
"$py" -m http.server 55500 --bind 127.0.0.1 --directory "$work/ex" >/dev/null 2>&1 & srv_pid=$!
for _ in 1 2 3 4 5 6 7 8 9 10; do "$py" -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:55500/a/block-height/912345')" 2>/dev/null && break; sleep 0.5; done
out="$(run_anchor upgrade FAKE_OTS_HEIGHTS="{\"$SHA_D\": 912345}" RECORD_EXPLORERS="http://127.0.0.1:55500/a,http://127.0.0.1:55500/b")"
check "upgrade: the day is in block 912345, the hour still pending; committed; no .bak left" "bitcoin|912345|pending|3|0" \
  "$("$py" -c "import json,sys; d=json.load(open(sys.argv[1])); print(d['days'][0]['ots_status'], d['days'][0]['block_height'], d['hours'][0]['ots_status'], sep='|')" "$work/rec/index.json")|$(origin_commits)|$(find "$work/rec" -name '*.bak' | wc -l | tr -d ' ')"
for e in a b; do printf '{"id": "%s", "height": 912345, "merkle_root": "%s"}' "$BH" "$(printf 'cd%.0s' {1..32})" > "$work/ex/$e/block/$BH"; done
out="$(run_anchor upgrade FAKE_OTS_HEIGHTS="{\"$SHA_H\": 912345}" RECORD_EXPLORERS="http://127.0.0.1:55500/a,http://127.0.0.1:55500/b")"
check "upgrade: an explorer showing another merkle root stops the run; the hour stays pending, nothing committed" "1|pending|3" \
  "$(grep -c 'ERROR: .*merkle root' <<<"$out")|$("$py" -c "import json,sys; print(json.load(open(sys.argv[1]))['hours'][0]['ots_status'])" "$work/rec/index.json")|$(origin_commits)"

echo
if [ "$failures" -eq 0 ]; then echo "ALL PASS"; exit 0; fi
echo "$failures FAILED"; exit 1
