"""Display denominations only. The ledger, tariff and caps always use Doritos."""
import json
import re
import sqlite3
from contextlib import closing
from decimal import Decimal

import grid_client as grid

DEFAULTS = [
    dict(name="Dorito",plural="Doritos",symbol="🌽",value=1),
    dict(name="Bag",plural="Bags",symbol="🛍️",value=100),
    dict(name="Sheepy",plural="Sheepies",symbol="🐑",value=10000),
    dict(name="Agi",plural="Agi",symbol="👑",value=1000000),
]


def validate(units):
    if not isinstance(units,list) or len(units)!=4 or units[0]!=DEFAULTS[0]:
        raise ValueError("Keep the Dorito base unit.")
    names=set()
    previous=0
    for row in units:
        if not isinstance(row,dict) or row.keys()!=DEFAULTS[0].keys():
            raise ValueError("Invalid unit fields.")
        value=row["value"]
        if type(value)!=int or value<=previous or value not in (1,10,100,1000,10000,100000,1000000,10000000,100000000,1000000000):
            raise ValueError("Use increasing powers of ten up to 1,000,000,000 Doritos.")
        previous=value
        if not all(isinstance(row[k],str) and re.fullmatch(r"[A-Za-z]{1,20}",row[k]) for k in ("name","plural")):
            raise ValueError("Use single-word names of 1–20 letters.")
        aliases={row["name"].lower(),row["plural"].lower()}
        if names & aliases:
            raise ValueError("Each denomination needs a distinct name.")
        names.update(aliases)
        if not isinstance(row["symbol"],str) or not re.fullmatch(r"[^\s<>&]{1,8}",row["symbol"]) or not row["symbol"].isprintable():
            raise ValueError("Choose a short printable symbol.")
    return units


def catalog(before=None,update=None):
    path=grid.directory()/"denominations.sqlite"
    if update is None and not path.exists():
        return DEFAULTS
    if update is not None:
        validate(update)
        path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    with closing(sqlite3.connect(path,timeout=3)) as db, db:
        if update is not None:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS display_units (id INTEGER PRIMARY KEY, config TEXT NOT NULL)")
        row=db.execute("SELECT config FROM display_units WHERE id=1").fetchone()
        current=validate(json.loads(row[0])) if row else DEFAULTS
        if update is None:
            return current
        if current!=before:
            raise ValueError("Units changed. Reload before saving.")
        db.execute("INSERT OR REPLACE INTO display_units VALUES (1,?)",(json.dumps(update),))
        return update


def display(amount,unit):
    value=Decimal(amount)/unit["value"]
    number=format(value,",f")
    if "." in number:
        number=number.rstrip("0").rstrip(".")
    return f"{number} {unit['name'] if value==1 else unit['plural']}"


def equivalent(amount,units):
    unit=next((r for r in reversed(units[1:]) if amount>=r["value"]),None)
    return display(amount,unit) if unit else ""


def wallet_balance(currency,balance):
    base=grid.amount(currency,format(balance,","))
    if grid.currency_label(currency)=="Doritos" and balance>0:
        try:
            for unit in reversed(catalog()[1:]):
                if balance>=unit["value"]:
                    return f"{unit['symbol']} {display(balance,unit)} ({base})"
        except (sqlite3.Error,OSError,ValueError):
            # A display preference must not interrupt a settled reply.
            pass
    return base


def conversion(text):
    if text in ("currency units","currency denominations","list currency units","list denominations",
                "what are the currency units","what are the denominations","what is the currency"):
        return ("units",)
    # Accept both “125,000 Doritos in Sheepies” and “how many Bags in one Agi?”.
    amount=r"(?:(\d{1,12}|\d{1,3}(?:,\d{3}){1,3})(\.\d{1,6})?|one|a|an)"
    match=re.fullmatch(r"(?:convert |how much is |what is )?"+amount+r" ([a-z]+)(?: in| to) ([a-z]+)",text)
    if match:
        n,f,source,target=match.groups()
    else:
        match=re.fullmatch(r"how many ([a-z]+) (?:are there |are )?in "+amount+r" ([a-z]+)",text)
        if not match:
            return None
        target,n,f,source=match.groups()
    units=catalog()
    aliases={u[k].lower():u for u in units for k in ("name","plural")}
    if source not in aliases or target not in aliases:
        return None
    value=Decimal((n or "1").replace(",","")+(f or ""))*aliases[source]["value"]
    return ("convert",display(value,aliases[source]),display(value,aliases[target]))
