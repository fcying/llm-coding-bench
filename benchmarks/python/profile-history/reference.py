import copy
import json
import sys


def edit(state, changes):
    draft = copy.deepcopy(state)
    for op, group, name, *args in changes:
        if op == "put":
            draft.setdefault(group, {})[name] = args[0]
        elif op == "remove":
            del draft[group][name]
            if not draft[group]:
                del draft[group]
        elif draft[group][name] != args[0]:
            raise ValueError
    return draft


def session(commands):
    state = {}
    past, future = [], []
    output = []
    for op, *args in commands:
        if op == "show":
            output.append(state)
            continue
        if op == "edit":
            try:
                draft = edit(state, args[0])
            except (KeyError, ValueError):
                output.append("error")
                continue
            if draft == state:
                output.append("same")
                continue
            past.append(state)
            state = draft
            future.clear()
        else:
            src, dst = (past, future) if op == "undo" else (future, past)
            if not src:
                output.append("empty")
                continue
            dst.append(state)
            state = src.pop()
        output.append("ok")
    return output


for line in sys.stdin:
    print(json.dumps(session(json.loads(line)), separators=(",", ":")))
