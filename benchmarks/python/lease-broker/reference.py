import json
import sys


def replay(commands):
    closed = set()
    leases = {}
    waiting = {}
    events = []
    token = 0
    clock = -1

    def dispatch(t):
        nonlocal token
        available = set("abc") - closed
        for bundle in leases:
            available.difference_update(bundle)
        for client, (choices, ttl, _) in list(waiting.items()):
            for bundle in choices:
                if available.issuperset(bundle):
                    token += 1
                    leases[bundle] = (client, token, t + ttl)
                    del waiting[client]
                    events.append([t, "grant", client, bundle, token])
                    available.difference_update(bundle)
                    break
            else:
                # A blocked request protects one open bundle for this pass only.
                for bundle in choices:
                    if closed.isdisjoint(bundle):
                        available.difference_update(bundle)
                        break

    for now, op, *args in commands:
        while clock < now:
            clock += 1
            for bundle in sorted(leases):
                client, ticket, end = leases[bundle]
                if end == clock:
                    del leases[bundle]
                    events.append([clock, "expire", client, bundle, ticket])
            for client, (_, _, deadline) in list(waiting.items()):
                if deadline == clock:
                    del waiting[client]
                    events.append([clock, "timeout", client])
            dispatch(clock)

        if op == "drain":
            closed.add(args[0])
        elif op == "open":
            closed.discard(args[0])
        elif op != "tick":
            client = args[0]
            bundle = next((b for b, lease in leases.items() if lease[0] == client), None)
            if op == "want" and client not in waiting and bundle is None:
                _, choices, ttl, wait = args
                waiting[client] = (choices, ttl, now + wait)
            elif op == "release" and bundle is not None and leases[bundle][1] == args[1]:
                del leases[bundle]
                events.append([now, "release", client, bundle, args[1]])
            elif op == "cancel" and client in waiting:
                del waiting[client]
                events.append([now, "cancel", client])
            else:
                events.append([now, "reject", client])
        dispatch(now)
    return events


for line in sys.stdin:
    print(json.dumps(replay(json.loads(line)), separators=(",", ":")))
