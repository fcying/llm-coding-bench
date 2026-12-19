import sys

for line in sys.stdin:
    a, b = map(int, line.split(','))
    print(max(0, min(100, a + b)))
