import json
import re
import sys


def stage(rows, accepted):
    pending = {}
    for index, row in enumerate(rows):
        if (not isinstance(row, dict) or row.keys() != {"id", "sku", "qty"}
                or not isinstance(row["id"], str) or not re.fullmatch(r"[A-Za-z0-9]{1,8}", row["id"])
                or not isinstance(row["sku"], str) or not re.fullmatch(r"[A-Za-z]{3}", row["sku"])
                or type(row["qty"]) is not int or not 1 <= row["qty"] <= 99):
            return ["invalid", index]
        key = row["id"]
        payload = row["sku"].upper(), row["qty"]
        previous = pending.get(key, accepted.get(key))
        if previous is None:
            pending[key] = payload
        elif previous != payload:
            return ["conflict", index]
    accepted.update(pending)
    return ["ok", len(pending)]


def ingest(pages):
    accepted = {}
    status = [stage(page, accepted) for page in pages]
    totals = {}
    for sku, qty in accepted.values():
        totals[sku] = totals.get(sku, 0) + qty
    return {"status": status, "totals": totals}


for line in sys.stdin:
    print(json.dumps(ingest(json.loads(line)), separators=(",", ":")))
