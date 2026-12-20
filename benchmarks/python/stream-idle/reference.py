import json
import sys


IDLE = {"first": 5, "next": 3}


def unpack(frame):
    if "error" in frame:
        return "error", frame["error"]
    if frame.get("done"):
        return "done", None
    chunk = frame.get("delta", "")
    if chunk:
        return "text", chunk


def replay(rows):
    live = {}
    out = []
    for now, op, *args in rows:
        # Stable sorting preserves opening order, even after deadline updates.
        due = [(deadline, key, phase) for key, (deadline, phase) in live.items()
               if deadline <= now]
        due.sort(key=lambda item: item[0])
        for deadline, key, phase in due:
            del live[key]
            out.append([deadline, key, "idle", phase])

        if op == "tick":
            continue
        key = args[0]
        if op == "open":
            live.setdefault(key, (now + IDLE["first"], "first"))
        elif key in live:
            part = unpack(args[1])
            if part:
                kind, value = part
                out.append([now, key, kind, value])
                if kind == "text":
                    live[key] = (now + IDLE["next"], "next")
                else:
                    del live[key]
    return out


for line in sys.stdin:
    print(json.dumps(replay(json.loads(line)), separators=(",", ":")))
