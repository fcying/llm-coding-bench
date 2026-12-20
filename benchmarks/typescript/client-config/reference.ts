declare function require(name: string): { readFileSync(fd: number, encoding: string): string };
const input = require("fs").readFileSync(0, "utf8");

function adapt(item: unknown) {
  if (typeof item === "number" && Number.isInteger(item) && item >= 0 && item <= 60) {
    return ["ok", item * 1000, true];
  }
  if (item === null || typeof item !== "object" || Array.isArray(item)) return ["error", "shape"];
  const obj = item as Record<string, unknown>;
  let ms = 5000;
  if ("timeoutMs" in obj || "seconds" in obj) {
    const modern = "timeoutMs" in obj;
    const value = (modern ? obj.timeoutMs : obj.seconds) ?? 0;
    if (typeof value !== "number" || !Number.isInteger(value) || value < 0 || value > (modern ? 60000 : 60)) {
      return ["error", "timeout"];
    }
    ms = modern ? value : value * 1000;
  }
  if ("retry" in obj && typeof obj.retry !== "boolean") return ["error", "retry"];
  return ["ok", ms, obj.retry ?? true];
}

for (const line of input.split("\n")) {
  if (line === "") continue;
  const items: unknown[] = JSON.parse(line);
  console.log(JSON.stringify(items.map(adapt)));
}
