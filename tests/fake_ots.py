#!/usr/bin/env python3
"""A stand-in for the `ots` client in tests: real .ots files (opentimestamps library), no network.

    fake_ots.py stamp [-m N] [--timeout S] FILE   writes FILE.ots with a pending attestation
    fake_ots.py upgrade FILE.ots                  if FAKE_OTS_HEIGHT is set (or FAKE_OTS_HEIGHTS, a JSON map of file
                                                  digest to height, names this file), adds a Bitcoin attestation at
                                                  that height on the file digest (renaming the old file to .bak, as
                                                  the real client does); exits 1 while not complete
"""
import hashlib
import os
import sys

from opentimestamps.core.notary import BitcoinBlockHeaderAttestation, PendingAttestation
from opentimestamps.core.op import OpSHA256
from opentimestamps.core.serialize import BytesDeserializationContext, BytesSerializationContext
from opentimestamps.core.timestamp import DetachedTimestampFile, Timestamp


def dump(dtf, path):
    ctx = BytesSerializationContext()
    dtf.serialize(ctx)
    with open(path, "xb") as f:
        f.write(ctx.getbytes())


def main(argv):
    if argv[1] == "stamp":
        target = argv[-1]
        if os.environ.get("FAKE_OTS_FAIL"):
            print("Failed to create timestamp: need at least 2 attestations", file=sys.stderr)
            return 1
        with open(target, "rb") as f:
            digest = hashlib.sha256(f.read()).digest()
        dtf = DetachedTimestampFile(OpSHA256(), Timestamp(digest))
        dtf.timestamp.attestations.add(PendingAttestation("https://calendar.invalid"))
        dump(dtf, target + ".ots")
        return 0
    if argv[1] == "upgrade":
        path = argv[-1]
        with open(path, "rb") as f:
            dtf = DetachedTimestampFile.deserialize(BytesDeserializationContext(f.read()))
        height = os.environ.get("FAKE_OTS_HEIGHT")
        if os.environ.get("FAKE_OTS_HEIGHTS"):  # JSON {file digest hex: height}; other files stay pending
            import json
            height = json.loads(os.environ["FAKE_OTS_HEIGHTS"]).get(dtf.file_digest.hex())
        complete = any(isinstance(a, BitcoinBlockHeaderAttestation) for _, a in dtf.timestamp.all_attestations())
        if height and not complete:
            dtf.timestamp.attestations.add(BitcoinBlockHeaderAttestation(int(height)))
            os.rename(path, path + ".bak")
            dump(dtf, path)
            complete = True
        return 0 if complete else 1
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
