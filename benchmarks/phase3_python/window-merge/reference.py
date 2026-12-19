import sys
for line in sys.stdin:
    s = line.rstrip('\n')
    intervals = sorted(tuple(map(int, x.split(':'))) for x in s.split(',')) if s else []
    merged = []
    for a, b in intervals:
        if merged and a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    print(','.join(f'{a}:{b}' for a, b in merged))
