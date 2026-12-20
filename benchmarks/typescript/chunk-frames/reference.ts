declare function require(name: string): { readFileSync(fd: number, encoding: string): string };
const input = require("fs").readFileSync(0, "utf8");

function solve(chunks: string[]) {
  const reports: string[][][] = [];
  let data = "";
  let escaped = false;
  let invalid = false;
  for (const chunk of chunks) {
    const batch: string[][] = [];
    for (const ch of chunk) {
      if (escaped) {
        escaped = false;
        if (ch !== "!" && ch !== "~") invalid = true;
      } else if (ch === "!") {
        escaped = true;
        continue;
      } else if (ch === "~") {
        batch.push(invalid ? ["error"] : ["data", data]);
        data = "";
        invalid = false;
        continue;
      }
      if (data.length === 8) invalid = true;
      if (!invalid) data += ch;
    }
    reports.push(batch);
  }
  reports.push(data || invalid || escaped ? [["truncated"]] : []);
  return reports;
}

for (const line of input.split("\n")) {
  if (line !== "") console.log(JSON.stringify(solve(JSON.parse(line))));
}
