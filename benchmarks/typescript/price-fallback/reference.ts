declare function require(name: string): { readFileSync(fd: number, encoding: string): string };
const input = require("fs").readFileSync(0, "utf8");

type Reply = number | null | "throw" | "reject";

function fetchPrice(reply: Reply): Promise<number | null> {
  if (reply === "throw") throw new Error("offline");
  if (reply === "reject") return Promise.reject(new Error("timeout"));
  return Promise.resolve(reply);
}

function solve(pairs: [Reply, Reply][]) {
  return Promise.all(pairs.map(async ([primary, backup]) => {
    try {
      return ["primary", await fetchPrice(primary)];
    } catch {
      try {
        return ["backup", await fetchPrice(backup)];
      } catch {
        return ["failed", null];
      }
    }
  }));
}

async function main(): Promise<void> {
  for (const line of input.split("\n")) {
    if (line !== "") console.log(JSON.stringify(await solve(JSON.parse(line))));
  }
}
void main();
