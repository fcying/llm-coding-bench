import sys, json, heapq
for line in sys.stdin:
    data = json.loads(line); nodes = data['nodes']; adj = {n: [] for n in nodes}; degree = {n: 0 for n in nodes}
    for a,b in data['edges']:
        adj[a].append(b); degree[b] += 1
    ready = [n for n in nodes if degree[n] == 0]; heapq.heapify(ready); out = []
    while ready:
        n = heapq.heappop(ready); out.append(n)
        for v in adj[n]:
            degree[v] -= 1
            if degree[v] == 0: heapq.heappush(ready, v)
    print(json.dumps(out if len(out) == len(nodes) else 'cycle', separators=(',', ':')))
