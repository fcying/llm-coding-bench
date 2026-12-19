import sys
for line in sys.stdin:
    s = line.rstrip('\n'); stock = rejected = 0
    for event in map(int, s.split(',')) if s else ():
        if stock + event <= 0: rejected += 1
        else: stock += event
    print(f'{stock},{rejected}')
