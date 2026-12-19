import sys
for line in sys.stdin:
    values = [int(x) for x in line.split(',')] if line.strip() else []
    values.sort()
    n = len(values)
    print(values[n // 2] if n else 'none')
