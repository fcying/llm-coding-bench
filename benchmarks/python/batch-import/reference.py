import json
import re
import sys


def ingest(rows):
    accepted = {}
    totals = {}
    status = []
    for row in rows:
        if (not isinstance(row, dict) or row.keys() != {"id", "sku", "qty"}
                or not isinstance(row["id"], str) or not re.fullmatch(r"[A-Za-z0-9]{1,8}", row["id"])
                or not isinstance(row["sku"], str) or not re.fullmatch(r"[A-Za-z]{3}", row["sku"])
                or type(row["qty"]) is not int or not 1 <= row["qty"] <= 99):
            status.append("invalid")
            continue
        key, sku, qty = row["id"], row["sku"].upper(), row["qty"]
        if key in accepted:
            status.append("repeat" if accepted[key] == (sku, qty) else "conflict")
        else:
            accepted[key] = (sku, qty)
            totals[sku] = totals.get(sku, 0) + qty
            status.append("new")
    return {"status": status, "totals": totals}


for line in sys.stdin:
    print(json.dumps(ingest(json.loads(line)), separators=(",", ":")))
