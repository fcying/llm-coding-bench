import json
import sys


def replay(commands):
    definitions = {}
    cache = {}
    results = []

    def visit(name, trace, active):
        if name in cache:
            return cache[name]
        if name not in definitions:
            raise ValueError("missing:" + name)
        if name in active:
            raise ValueError("cycle:" + name)
        trace.append(name)
        active.add(name)
        total, children = definitions[name]
        for child in children:
            total += visit(child, trace, active)
        active.remove(name)
        cache[name] = total
        return total

    for op, key, *args in commands:
        if op == "read":
            trace = []
            try:
                value = visit(key, trace, set())
            except ValueError as exc:
                value = str(exc)
            results.append([value, trace])
            continue
        dirty = {key}
        while True:
            count = len(dirty)
            for name, (_, children) in definitions.items():
                if not dirty.isdisjoint(children):
                    dirty.add(name)
            if len(dirty) == count:
                break
        for name in dirty:
            cache.pop(name, None)
        if op == "set":
            definitions[key] = args
        else:
            definitions.pop(key, None)
    return results


for line in sys.stdin:
    print(json.dumps(replay(json.loads(line)), separators=(",", ":")))
