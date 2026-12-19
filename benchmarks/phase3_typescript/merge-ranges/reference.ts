declare function require(name: string): { readFileSync(fd: number, encoding: string): string };
declare const process: { stdout: { write(s: string): void } };
const input = require("fs").readFileSync(0, "utf8");
function solve(a: number[][]): number[][] {
  a.sort((x,y) => x[0]-y[0] || x[1]-y[1]);
  const out: number[][] = [];
  for (const [l,r] of a) {
    const last = out[out.length-1];
    if (last && l <= last[1]) last[1] = Math.max(last[1],r);
    else out.push([l,r]);
  }
  return out;
}
for (const line of input.split("\n")) {
  if (line !== "") process.stdout.write(JSON.stringify(solve(JSON.parse(line))) + "\n");
}
