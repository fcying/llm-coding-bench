declare function require(name: string): { readFileSync(fd: number, encoding: string): string };
declare const process: { stdout: { write(s: string): void } };
const input = require("fs").readFileSync(0, "utf8");
function solve(q: {n:number, edges:number[][]}): number[] | null {
  const adj: number[][] = Array.from({length:q.n}, () => []);
  const deg: number[] = Array(q.n).fill(0);
  for (const [u,v] of q.edges) { adj[u].push(v); deg[v]++; }
  const result: number[] = [];
  const used: boolean[] = Array(q.n).fill(false);
  for (let i=0; i<q.n; i++) {
    let v = -1;
    for (let j=0; j<q.n; j++) if (!used[j] && deg[j] === 0) { v=j; break; }
    if (v < 0) return null;
    used[v] = true; result.push(v);
    for (const w of adj[v]) deg[w]--;
  }
  return result;
}
for (const line of input.split("\n")) {
  if (line !== "") process.stdout.write(JSON.stringify(solve(JSON.parse(line))) + "\n");
}
