import json
import sys


IDLE = {"first": 5, "next": 3}


def budget(layers, key, local, phase):
    for layer in (local, layers.get(key, {}), layers.get("*", {})):
        if phase in layer:
            value = layer[phase]
            if value is None:
                return IDLE[phase]
            return value
    return IDLE[phase]


def unpack(frame):
    if "error" in frame:
        return "error", frame["error"]
    if frame.get("done"):
        return "done", None
    chunk = frame.get("delta", "")
    if chunk:
        return "text", chunk


def replay(rows):
    layers = {}
    live = {}
    out = []

    def start(now, key, local, phase):
        ticks = budget(layers, key, local, phase)
        deadline = None
        if ticks:
            deadline = now + ticks
        live[key] = (deadline, phase, local)

    for now, op, *args in rows:
        # Stable sorting preserves opening order, even after deadline updates.
        due = [(deadline, key, phase) for key, (deadline, phase, _) in live.items()
               if deadline is not None and deadline <= now]
        due.sort(key=lambda item: item[0])
        for deadline, key, phase in due:
            del live[key]
            out.append([deadline, key, "idle", phase])

        if op == "tick":
            continue
        key = args[0]
        if op == "config":
            layers[key] = args[1]
        elif op == "open":
            if key not in live:
                start(now, key, args[1], "first")
        elif key in live:
            part = unpack(args[1])
            if part:
                kind, value = part
                out.append([now, key, kind, value])
                if kind == "text":
                    start(now, key, live[key][2], "next")
                else:
                    del live[key]
    return out


for line in sys.stdin:
    print(json.dumps(replay(json.loads(line)), separators=(",", ":")))
