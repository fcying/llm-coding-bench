import re
import sys


def decode(text):
    escapes = {"|": "|", "\\": "\\", "t": "\t"}
    chars = iter(text)
    out = []
    for c in chars:
        if c == "|":
            raise ValueError
        if c == "\\":
            c = escapes.get(next(chars, None))
            if c is None:
                raise ValueError
        out.append(c)
    return "".join(out)


def handle(line, store):
    fields = line.split("|", 3)
    op = fields[0]
    if len(fields) != {"G": 2, "D": 3, "P": 4}.get(op):
        return "ERR"
    key = fields[1]
    if not re.fullmatch("[a-z][a-z0-9]*", key):
        return "ERR"
    old, current = store.get(key, (0, None))
    if op == "G":
        if current is None:
            return f"MISS:{old}"
        value = current.replace("\\", "\\\\").replace("\t", "\\t")
        return f"HIT:{old}:{value}"
    if not re.fullmatch("[1-9][0-9]{0,2}", fields[2]):
        return "ERR"
    rev = int(fields[2])
    try:
        value = decode(fields[3]) if op == "P" else None
    except ValueError:
        return "ERR"
    if rev < old:
        return "STALE"
    if rev == old:
        return "SAME" if value == current else "CONFLICT"
    store[key] = (rev, value)
    return "OK"


store = {}
for line in sys.stdin:
    print(handle(line.removesuffix("\n"), store))
