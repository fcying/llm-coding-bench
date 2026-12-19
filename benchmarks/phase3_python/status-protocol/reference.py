import sys
for line in sys.stdin.buffer:
    print('OK' if line == b'READY\n' else 'ERR')
