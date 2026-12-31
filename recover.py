"""List pending holds, release one expired hold, or sweep expired holds on a schedule."""

import argparse
import time
from manager import valves, request
from tasia_economy import Pipe, Wallet

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--release", metavar="REQUEST_UUID")
    action.add_argument("--auto", action="store_true", help="Release all holds at least 15 minutes old")
    args = parser.parse_args()
    wallet = Wallet(Pipe.Valves(**(request(*valves()) or {})))
    if args.auto or args.release is not None:
        released = wallet.recover_abandoned(request=args.release)
        if args.release is not None and not released:
            raise SystemExit("No matching pending hold at least 15 minutes old")
        print("Released holds:", released)
        raise SystemExit(0)
    with wallet.session() as run:
        pending = run(
            f"SELECT request_id,avatar,held,created FROM {wallet.log} WHERE state='held'"
        ).fetchall()
    for rid, uid, amount, created in pending:
        age = int(time.time()) - created
        print(rid, uid, amount, age, "seconds old")
