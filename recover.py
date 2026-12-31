"""List pending holds or release one verified abandoned request after stopping the Pipe."""

import argparse
import os
import time
from manager import valves, request
from tasia_economy import Pipe, Wallet

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", metavar="REQUEST_UUID")
    args = parser.parse_args()
    wallet = Wallet(Pipe.Valves(**(request(*valves()) or {})))
    with wallet.session() as run:
        pending = run(
            f"SELECT request_id,avatar,held,created FROM {wallet.log} WHERE state='held'"
        ).fetchall()
    for rid, uid, amount, created in pending:
        age = int(time.time()) - created
        print(rid, uid, amount, age, "seconds old")
        if args.release == rid:
            if age < 900 or os.getenv("TASIA_ALLOW_LIVE") != "YES":
                raise SystemExit(
                    "Requires a 15-minute-old hold and TASIA_ALLOW_LIVE=YES"
                )
            print("Balance after reconciliation", wallet.finish(uid, rid))
