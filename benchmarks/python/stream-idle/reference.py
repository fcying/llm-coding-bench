import json
import sys


IDLE = {"first": 5, "next": 3}


def budget(layers, key, local, phase):
    value = (layers.get("*", {}) | layers.get(key, {}) | local).get(phase)
    return IDLE[phase] if value is None else value


def unpack(frame):
    if "error" in frame:
        return "error", frame["error"]
    if frame.get("done"):
        return "done", None
    if frame.get("delta"):
        return "text", frame["delta"]


def replay(rows):
    live, layers, out = {}, {}, []
    for t, op, *args in rows:
        due = [(end, key, phase) for key, (end, phase, *_) in live.items()
               if end is not None and end <= t]
        for end, key, phase in sorted(due, key=lambda x: x[0]):
            del live[key]
            out.append([end, key, "idle", phase])

        if op == "tick":
            continue
        key, data = args
        if op == "config":
            layers[key] = data
            continue
        if op == "open":
            if key in live:
                continue
            local, phase, chars, cursor = data, "first", {}, 0
        else:
            if key not in live:
                continue
            part = unpack(data)
            if not part:
                continue
            if part[0] != "text":
                out.append([t, key, *part])
                del live[key]
                continue
            _, _, local, chars, cursor = live[key]
            for pos, char in enumerate(part[1], data.get("offset", cursor)):
                if pos >= cursor:
                    chars.setdefault(pos, char)
            if cursor not in chars:
                continue
            text = []
            while cursor in chars:
                text.append(chars.pop(cursor))
                cursor += 1
            out.append([t, key, "text", "".join(text)])
            phase = "next"

        ticks = budget(layers, key, local, phase)
        end = t + ticks if ticks else None
        live[key] = (end, phase, local, chars, cursor)
    return out


for line in sys.stdin:
    print(json.dumps(replay(json.loads(line)), separators=(",", ":")))
