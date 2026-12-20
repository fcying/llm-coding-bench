import heapq
import json
import sys


def dispatch(commands):
    queue = []
    pending = {}
    log = []
    for seq, (op, key, *args) in enumerate(commands):
        if op == "add":
            pending[key] = seq
            heapq.heappush(queue, (args[0], seq, key, 1))
        elif op == "cancel":
            pending.pop(key, None)
        else:
            now = key
            while queue and queue[0][0] <= now:
                due, ticket, name, attempt = heapq.heappop(queue)
                if pending.get(name) != ticket:
                    continue
                del pending[name]
                log.append([name, attempt])
                if not args[0] and attempt == 1:
                    pending[name] = seq
                    heapq.heappush(queue, (now + 2, seq, name, 2))
                break
            else:
                log.append(None)
    return log


for line in sys.stdin:
    print(json.dumps(dispatch(json.loads(line)), separators=(",", ":")))
