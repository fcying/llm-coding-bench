declare function require(name: string): { readFileSync(fd: number, encoding: string): string };
declare const process: { stdout: { write(s: string): void } };
const input = require("fs").readFileSync(0, "utf8");
function solve(a:string[]): string[] {
  const last = new Map<string,number>();
  a.forEach((s,i) => last.has(s) ? undefined : last.set(s,i));
  return [...last.entries()].sort((x,y) => x[1]-y[1]).map(x => x[0]);
}
for (const line of input.split("\n")) {
  if (line !== "") process.stdout.write(JSON.stringify(solve(JSON.parse(line))) + "\n");
}
