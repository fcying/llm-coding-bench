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
        for client, (choices, ttl, _) in list(waiting.items()):
            for device in choices:
                if device not in closed and device not in leases:
                    token += 1
                    leases[device] = (client, token, t + ttl)
                    del waiting[client]
                    events.append([t, "grant", client, device, token])
                    break

    for now, op, *args in commands:
        while clock < now:
            clock += 1
            for device in sorted(leases):
                client, ticket, end = leases[device]
                if end == clock:
                    del leases[device]
                    events.append([clock, "expire", client, device, ticket])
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
            device = next((d for d, lease in leases.items() if lease[0] == client), None)
            if op == "want" and client not in waiting and device is None:
                _, choices, ttl, wait = args
                waiting[client] = (choices, ttl, now + wait)
            elif op == "release" and device is not None and leases[device][1] == args[1]:
                del leases[device]
                events.append([now, "release", client, device, args[1]])
            elif op == "cancel" and client in waiting:
                del waiting[client]
                events.append([now, "cancel", client])
            else:
                events.append([now, "reject", client])
        dispatch(now)
    return events


for line in sys.stdin:
    print(json.dumps(replay(json.loads(line)), separators=(",", ":")))
