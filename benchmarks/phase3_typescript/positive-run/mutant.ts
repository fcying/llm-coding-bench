declare function require(name: string): { readFileSync(fd: number, encoding: string): string };
declare const process: { stdout: { write(s: string): void } };
const input = require("fs").readFileSync(0, "utf8");
function solve(a: number[]): number {
  let run = 0, best = 0;
  for (const x of a) {
    if (x >= 0) run++; else run = 0;
    best = Math.max(best,run);
  }
  return best;
}
for (const line of input.split("\n")) {
  if (line !== "") process.stdout.write(JSON.stringify(solve(JSON.parse(line))) + "\n");
}
