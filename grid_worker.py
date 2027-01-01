"""Private CLI helper, invoked only by the authenticated grid endpoint."""
import json
import logging
import signal
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from grid_ledger import Ledger
from grid_native import Native


def dispatch(ledger, q):
    action = q["action"]
    if action == "overview":
        return ledger.overview(q["avatar"])
    if action == "stats":
        return ledger.stats()
    if action == "reserve":
        return ledger.reserve(q)
    if action in ("finish", "refund"):
        tokens = (q["prompt_tokens"], q["completion_tokens"]) if action == "finish" else None
        return ledger.finish(q["avatar"], q["request_id"], tokens)
    if action == "recover":
        return ledger.recover()
    raise PermissionError()


if __name__ == "__main__":
    signal.alarm(20)
    logging.disable(logging.CRITICAL)
    cfg = json.loads((ROOT / "gateway.json").read_text())
    try:
        native = Native(cfg["moneyd_dir"], cfg["ini"], cfg["region_hosts"],cfg.get("local_regions"))
        print(json.dumps(dispatch(Ledger(native, cfg), json.load(sys.stdin))))
    except (ValueError, PermissionError):
        print('{"error":"denied"}')
    except Exception as exc:
        cause = exc.__context__ or exc
        code = cause.args[0] if cause.args and type(cause.args[0]) is int else 0
        tb = cause.__traceback__
        while tb.tb_next:
            tb = tb.tb_next
        print(json.dumps({"error":"backend","kind":f"{type(cause).__name__}_{code}_{tb.tb_lineno}"}))
