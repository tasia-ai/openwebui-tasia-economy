"""Grid-host CLI only. Back up the money database before adding private tables."""
import gzip
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0,str(ROOT))
from grid_native import Native


def install():
    os.umask(0o077)
    cfg = json.loads((ROOT/"gateway.json").read_text())
    if cfg.get("live") is not False or cfg.get("simulation_only") is not True:
        raise RuntimeError("Disable settlement and drain all holds before migration")
    native = Native(cfg["moneyd_dir"],cfg["ini"])
    sql = native._cfg
    if sql.mysql_database != "money":
        raise ValueError("Check MoneyD configuration")
    path = Path(tempfile.mkdtemp(prefix="tasia-money-",dir="/var/backups" if
                os.access("/var/backups",os.W_OK) else "/var/tmp"))
    target = path/"money.sql.gz"
    def quoted(value):
        if "\n" in value or "\r" in value:
            raise ValueError()
        return '"' + value.replace("\\","\\\\").replace('"','\\"') + '"'
    with tempfile.NamedTemporaryFile(mode="w",dir=path) as settings:
        settings.write("[client]\nuser="+quoted(sql.mysql_user)+"\npassword="+quoted(sql.mysql_password)+"\n")
        settings.flush()
        with subprocess.Popen(["/usr/bin/mariadb-dump","--defaults-file="+settings.name,
                               "--host=127.0.0.1","--port="+str(sql.mysql_port),
                               "--single-transaction","--quick","--hex-blob","--no-tablespaces",
                               "--databases","money"],stdout=subprocess.PIPE,stderr=subprocess.DEVNULL) as proc:
            with gzip.open(target,"xb") as out:
                for block in iter(lambda:proc.stdout.read(65536),b""):
                    out.write(block)
            if proc.wait(timeout=60):
                raise RuntimeError("Backup failed; no migration attempted")
    expected = {b"CREATE TABLE `balances`",b"CREATE TABLE `transactions`"}
    with gzip.open(target,"rb") as f:
        for line in f:
            expected = {item for item in expected if not line.startswith(item)}
    if expected:
        raise RuntimeError("Incomplete backup")
    print("Backup:",target,flush=True)
    db = native.connect()
    try:
        with db.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS n FROM information_schema.tables WHERE table_schema=DATABASE() "
                        "AND table_name IN ('balances','transactions') AND engine='InnoDB'")
            if cur.fetchone()["n"]!=2:
                raise RuntimeError("Transactional wallets and journal required")
            for statement in (ROOT/"grid_schema.sql").read_text().split(";"):
                if statement.strip():
                    cur.execute(statement)
            cur.execute("SELECT request_id,avatar,state FROM tasia_holds LIMIT 0")
            cur.execute("SELECT avatar,revision,attempted FROM tasia_sync LIMIT 0")
        db.commit()
    finally:
        db.close()
    print("Ready")


if __name__ == "__main__":
    install()
