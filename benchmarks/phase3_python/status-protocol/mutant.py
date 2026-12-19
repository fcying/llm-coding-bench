import sys
for line in sys.stdin:
    print('OK' if line.strip().upper() == 'READY' else 'ERR')
