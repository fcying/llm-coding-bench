declare function require(name: string): { readFileSync(fd: number, encoding: string): string };
declare const process: { stdout: { write(s: string): void } };
const input = require("fs").readFileSync(0, "utf8");
function solve(ops: [string,number][]): {balances: [string,number][], rejected: number} {
  const m = new Map<string,number>();
  let rejected = 0;
  for (const [name, delta] of ops) {
    const v = (m.get(name) ?? 0) + delta;
    if (v <= 0) { rejected++; if (!m.has(name)) m.set(name,0); }
    else m.set(name,v);
  }
  return {balances: [...m.entries()].sort((a,b) => a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : 0), rejected};
}
for (const line of input.split("\n")) {
  if (line !== "") process.stdout.write(JSON.stringify(solve(JSON.parse(line))) + "\n");
}
