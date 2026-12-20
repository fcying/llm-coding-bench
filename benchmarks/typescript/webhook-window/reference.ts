declare function require(name: string): { readFileSync(fd: number, encoding: string): string };
const input = require("fs").readFileSync(0, "utf8");

type Hook = [number, string, string];

function solve(q: {limit: number; span: number; events: Hook[]}): string[] {
  const history = new Map<string, Hook[]>();
  return q.events.map(event => {
    const [time, tenant, id] = event;
    const recent = (history.get(tenant) ?? []).filter(e => e[0] > time - q.span);
    if (recent.some(e => e[2] === id)) return "duplicate";
    if (recent.length >= q.limit) return "busy";
    recent.push(event);
    history.set(tenant, recent);
    return "ok";
  });
}

for (const line of input.split("\n")) {
  if (line !== "") console.log(JSON.stringify(solve(JSON.parse(line))));
}
