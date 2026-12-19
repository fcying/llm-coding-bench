import sys
for line in sys.stdin:
    s=line.rstrip('\n'); a=list(map(int,s.split(','))) if s else []
    print(f'{len(a)};{sum(a)};{max(a) if a else "NA"}')
