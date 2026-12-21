import json
import sys


def replay(commands):
    leases, queue, closed = {}, {}, set()
    events = []
    token = 0
    clock = -1

    def dispatch(t):
        nonlocal token
        blocked = closed.union(*leases)
        plans = [()]
        chosen = []
        for client, (choices, _, _) in queue.items():
            # Prefixes stay in preference order. At most three grants fit.
            extended = [plan + (b,) for plan in plans for b in choices
                        if blocked.isdisjoint(b) and set(b).isdisjoint("".join(plan))]
            if extended:
                plans = extended
                chosen.append(client)
            else:
                blocked.update(next((b for b in choices if closed.isdisjoint(b)), ""))
        for client, bundle in zip(chosen, plans[0]):
            _, ttl, _ = queue.pop(client)
            token += 1
            leases[bundle] = client, token, t + ttl
            events.append([t, "grant", client, bundle, token])

    for t, op, *args in commands:
        while clock < t:
            clock += 1
            for b in sorted(leases):
                name, ticket, end = leases[b]
                if end == clock:
                    del leases[b]
                    events.append([clock, "expire", name, b, ticket])
            for name, (_, _, deadline) in list(queue.items()):
                if deadline == clock:
                    del queue[name]
                    events.append([clock, "timeout", name])
            dispatch(clock)

        if op == "drain":
            closed.add(args[0])
        elif op == "open":
            closed.discard(args[0])
        elif op != "tick":
            name, *params = args
            b = next((b for b in leases if leases[b][0] == name), None)
            if op == "want" and name not in queue and b is None:
                choices, ttl, wait = params
                queue[name] = choices, ttl, t + wait
            elif op == "cancel" and name in queue:
                del queue[name]
                events.append([t, op, name])
            elif op == "release" and b and leases[b][1] == params[0]:
                del leases[b]
                events.append([t, op, name, b, params[0]])
            else:
                events.append([t, "reject", name])
        dispatch(t)
    return events


for line in sys.stdin:
    print(json.dumps(replay(json.loads(line)), separators=(",", ":")))
