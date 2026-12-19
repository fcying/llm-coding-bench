import sys, json
for line in sys.stdin:
    data=json.loads(line); nodes=data['nodes']; done=[]
    while len(done)<len(nodes):
        ready=sorted(n for n in nodes if n not in done and all(a in done for a,b in data['edges'] if b==n))
        if not ready: break
        done.extend(ready)
    print(json.dumps(done if len(done)==len(nodes) else 'cycle',separators=(',',':')))
