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
    for now, locale, path, reply in rows:
        key = locale, path
        old = cache.get(key)
        if old and now < old[0] + 4:
            log.append(["hit", old[2]])
            continue
        try:
            tag, body = fetch(reply, old[1] if old else None)
            status = "load"
        except Unavailable:
            if old and now < old[0] + 7:
                log.append(["stale", old[2]])
            else:
                log.append(["error", None])
            continue
        except NotModified:
            _, tag, body = old
            status = "validated"
        cache[key] = (now, tag, body)
        log.append([status, body])
    return log


for line in sys.stdin:
    print(json.dumps(replay(json.loads(line)), separators=(",", ":")))
