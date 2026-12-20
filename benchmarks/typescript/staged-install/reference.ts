declare function require(name: string): { readFileSync(fd: number, encoding: string): string };
const input = require("fs").readFileSync(0, "utf8");

type Script = "ok" | "throw" | "reject";
type Unit = {id: string; needs: string[]; keep: boolean; install: Script; undo: Script};
type Outcome = [string, boolean];

function run(script: Script): Promise<void> {
  if (script === "throw") throw new Error("bad request");
  if (script === "reject") return Promise.reject(new Error("remote failure"));
  return Promise.resolve();
}

async function attempt(script: Script): Promise<boolean> {
  try {
    await run(script);
    return true;
  } catch {
    return false;
  }
}

async function solve(units: Unit[]) {
  const pending = new Set(units);
  const installed = new Map<string, Unit>();
  const waves: Outcome[][] = [];
  while (pending.size) {
    const ready = [...pending].filter(u => u.needs.every(id => installed.has(id)));
    if (!ready.length) break;
    const results = await Promise.all(ready.map(u => attempt(u.install)));
    const wave: Outcome[] = [];
    ready.forEach((unit, i) => {
      pending.delete(unit);
      if (results[i]) installed.set(unit.id, unit);
      wave.push([unit.id, results[i]]);
    });
    waves.push(wave);
  }

  const live = new Set<string>();
  function retain(id: string): void {
    if (live.has(id)) return;
    live.add(id);
    installed.get(id)!.needs.forEach(retain);
  }
  for (const unit of installed.values()) if (unit.keep) retain(unit.id);

  const cleanup: Outcome[] = [];
  for (const unit of [...installed.values()].reverse()) {
    if (!live.has(unit.id)) cleanup.push([unit.id, await attempt(unit.undo)]);
  }
  const blocked = [...pending].map(u => u.id);
  const retained = units.filter(u => live.has(u.id)).map(u => u.id);
  return {waves, blocked, retained, cleanup};
}

async function main(): Promise<void> {
  for (const line of input.split("\n")) {
    if (line !== "") console.log(JSON.stringify(await solve(JSON.parse(line))));
  }
}
void main();
