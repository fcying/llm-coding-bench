import json, sys
for line in sys.stdin:
    obj = json.loads(line)
    counts = {}
    for x in obj['events']:
        if x['time'] >= obj['now'] - obj['window']:
            counts[x['key']] = counts.get(x['key'], 0) + 1
    print(json.dumps(counts, sort_keys=True, separators=(',', ':')))
