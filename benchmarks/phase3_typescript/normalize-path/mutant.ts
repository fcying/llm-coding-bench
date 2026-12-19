declare function require(name: string): { readFileSync(fd: number, encoding: string): string };
declare const process: { stdout: { write(s: string): void } };
const input = require("fs").readFileSync(0, "utf8");
function solve(s:string): string {
  const parts:string[] = [];
  for (const p of s.split('/')) {
    if (p === '' || p === '.') continue;
    if (p.startsWith('..')) parts.pop(); else parts.push(p);
  }
  return '/' + parts.join('/');
}
for (const line of input.split("\n")) {
  if (line !== "") process.stdout.write(JSON.stringify(solve(JSON.parse(line))) + "\n");
}
