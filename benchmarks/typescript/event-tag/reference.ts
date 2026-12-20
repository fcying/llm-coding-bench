declare function require(name: string): { readFileSync(fd: number, encoding: string): string };
const input = require("fs").readFileSync(0, "utf8");

function solve(value: unknown): string | null {
  if (value === null || typeof value !== "object" || Array.isArray(value)) return null;
  const { level, id } = value as Record<string, unknown>;
  if (level !== "info" && level !== "warn" && level !== "error") return null;
  if (typeof id !== "number" || !Number.isInteger(id) || id < 0 || id > 9999) return null;
  return `${level.toUpperCase()}:${id}`;
}

for (const line of input.split("\n")) {
  if (line !== "") console.log(JSON.stringify(solve(JSON.parse(line))));
}
