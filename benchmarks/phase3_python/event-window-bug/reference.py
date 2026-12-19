import json, sys
for line in sys.stdin:
    obj = json.loads(line); counts = {}
    for x in obj['events']:
        if obj['now'] - obj['window'] < x['time'] <= obj['now']:
            counts[x['key']] = counts.get(x['key'], 0) + 1
    print(json.dumps(counts, sort_keys=True, separators=(',', ':')))
