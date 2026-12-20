import json
import sys


def replay(commands):
    balances = {}
    receipts = {}
    frames = []
    log = []
    events = []
    for op, *args in commands:
        if op == "balance":
            log.append(balances.get(args[0], 0))
        elif op == "begin":
            if frames and frames[-1]["failed"]:
                log.append("blocked")
                continue
            frames.append({"before": balances.copy(), "ids": receipts.copy(),
                           "touched": {}, "failed": False})
            log.append("ok")
        elif not frames:
            log.append("outside")
        elif op == "post":
            frame = frames[-1]
            receipt, account, delta = args
            if frame["failed"]:
                log.append("blocked")
            elif receipt in receipts:
                if receipts[receipt] == (account, delta):
                    log.append("repeat")
                else:
                    frame["failed"] = True
                    log.append("conflict")
            elif balances.get(account, 0) + delta < 0:
                frame["failed"] = True
                log.append("overdrawn")
            else:
                balances[account] = balances.get(account, 0) + delta
                receipts[receipt] = (account, delta)
                frame["touched"][account] = None
                log.append("ok")
        else:
            frame = frames.pop()
            if op == "abort" or frame["failed"]:
                balances = frame["before"]
                receipts = frame["ids"]
                log.append("rolled")
            elif frames:
                frames[-1]["touched"].update(frame["touched"])
                log.append("ok")
            else:
                for account in frame["touched"]:
                    old = frame["before"].get(account, 0)
                    if balances[account] != old:
                        events.append([account, old, balances[account]])
                log.append("ok")
    return [log, events]


for line in sys.stdin:
    print(json.dumps(replay(json.loads(line)), separators=(",", ":")))
