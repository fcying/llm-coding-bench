declare function require(name: string): { readFileSync(fd: number, encoding: string): string };
declare const process: { stdout: { write(s: string): void } };
const input = require("fs").readFileSync(0, "utf8");
function solve(q: {values: number[], k: number}): number {
  const a = q.values, k = q.k;
  let sum = 0;
  for (let i=0; i<k; i++) sum += a[i];
  let best = sum;
  for (let i=k; i<a.length; i++) { sum += a[i] - a[i-k]; best = Math.max(best,sum); }
  return best;
}
for (const line of input.split("\n")) {
  if (line !== "") process.stdout.write(JSON.stringify(solve(JSON.parse(line))) + "\n");
}
