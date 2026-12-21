import sys


def apply_edits(rows):
    current, stock = rows[0]
    for version, qty in rows[1:]:
        if version > current:
            current, stock = version, qty
        elif version == current and qty != stock:
            return -2
    return stock


def by_prefix(v1, q1, v2, q2, v3, q3):
    if v1 == v2 and q1 != q2:
        return -2
    previous = q1 if v1 >= v2 else q2
    high = max(v1, v2)
    if v3 == high and q3 != previous:
        return -2
    return previous if high >= v3 else q3


def defective(rows, fault):
    current, stock = rows[0]
    for version, qty in rows[1:]:
        if version < current:
            if fault == 'stale_delete' and qty == -1:
                current, stock = version, qty
            elif fault == 'lost_barrier' and stock == -1:
                current, stock = version, qty
        elif version == current:
            if fault == 'delete_on_tie' and qty == -1:
                stock = qty
            elif qty != stock or fault == 'reject_replay':
                return -2
        elif fault != 'final_delete' or stock != -1:
            current, stock = version, qty
    if fault == 'zero_deleted' and stock == 0:
        return -1
    return stock


faults = ('stale_delete', 'reject_replay', 'delete_on_tie',
          'lost_barrier', 'final_delete', 'zero_deleted')
for line in sys.stdin:
    args = list(map(int, line.split()))
    edits = list(zip(args[::2], args[1::2]))
    print(apply_edits(edits), by_prefix(*args), *(defective(edits, f) for f in faults))
