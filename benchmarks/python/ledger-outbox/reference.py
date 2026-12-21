import json
import sys


def replay(commands):
    balances, ids = {}, {}
    stack, log, events = [], [], []
    failed = False
    for op, *args in commands:
        status = "ok"
        if op == "balance":
            status = balances.get(args[0], 0)
        elif op == "rewind":
            for i in reversed(range(len(stack))):
                label, old, saved = stack[i]
                if label == args[0]:
                    del stack[i + 1:]
                    balances, ids = old.copy(), saved.copy()
                    status, failed = "rolled", False
                    break
            else:
                status = "missing"
        elif failed and op in ("begin", "post", "void"):
            status = "blocked"
        elif op == "begin":
            stack.append((args[0], balances.copy(), ids.copy()))
        elif not stack:
            status = "outside"
        elif op in ("abort", "commit"):
            _, old, saved = stack.pop()
            if op == "abort" or failed:
                balances, ids = old, saved
                status, failed = "rolled", False
            elif not stack:
                touched = dict.fromkeys(a for r, (a, _) in ids.items() if r not in saved)
                for a in touched:
                    if balances[a] != old.get(a, 0):
                        events.append([a, old.get(a, 0), balances[a]])
        elif op == "void":
            r = args[0]
            if r not in ids or r in stack[0][2]:
                status = "missing"
            else:
                a, delta = ids[r]
                if balances[a] < delta:
                    status, failed = "overdrawn", True
                else:
                    balances[a] -= delta
                    del ids[r]
        else:
            r, a, delta = args
            value = balances.get(a, 0) + delta
            if r in ids:
                status = "repeat" if ids[r] == (a, delta) else "conflict"
                failed = status == "conflict"
            elif value < 0:
                status, failed = "overdrawn", True
            else:
                ids[r] = a, delta
                balances[a] = value
        log.append(status)
    return [log, events]


for line in sys.stdin:
    print(json.dumps(replay(json.loads(line)), separators=(",", ":")))
