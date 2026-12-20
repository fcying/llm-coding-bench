import json
import sys


class Unavailable(Exception):
    pass


class NotModified(Exception):
    pass


def fetch(reply, validator):
    if reply is None:
        raise Unavailable
    if reply[0] == validator:
        raise NotModified
    return reply


def replay(rows):
    cache = {}
    log = []
    dirty = set()
    for row in rows:
        if len(row) == 3:
            dirty.update(key for key in cache if key[1] == row[2])
            continue
        now, locale, path, reply = row
        key = locale, path
        old = cache.get(key)
        usable = old is not None and key not in dirty
        if usable and now < old[0] + 4:
            log.append(["hit", old[2]])
            continue
        try:
            validator = None
            if old:
                validator = old[1]
            tag, body = fetch(reply, validator)
            status = "load"
        except Unavailable:
            if usable and now < old[0] + 7:
                log.append(["stale", old[2]])
            else:
                log.append(["error", None])
            continue
        except NotModified:
            _, tag, body = old
            status = "validated"
        dirty.discard(key)
        cache[key] = (now, tag, body)
        log.append([status, body])
    return log


for line in sys.stdin:
    print(json.dumps(replay(json.loads(line)), separators=(",", ":")))
