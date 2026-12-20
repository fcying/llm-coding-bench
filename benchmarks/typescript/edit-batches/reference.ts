declare function require(name: string): { readFileSync(fd: number, encoding: string): string };
const input = require("fs").readFileSync(0, "utf8");

type Edit = ["new", string] | ["drop", string] | ["clone", string, string]
  | ["push", string, number] | ["pop", string, number];
type Lists = Map<string, readonly number[]>;

function apply(lists: Lists, edit: Edit): boolean {
  const name = edit[1];
  const list = lists.get(name);
  switch (edit[0]) {
    case "new":
      if (list) return false;
      lists.set(name, []);
      return true;
    case "drop":
      return lists.delete(name);
    case "clone":
      if (!list || lists.has(edit[2])) return false;
      lists.set(edit[2], list);
      return true;
    case "push":
      if (!list) return false;
      lists.set(name, [...list, edit[2]]);
      return true;
    case "pop":
      if (!list || list[list.length - 1] !== edit[2]) return false;
      lists.set(name, list.slice(0, -1));
      return true;
  }
}

function solve(batches: Edit[][]) {
  let current: Lists = new Map();
  return batches.map(batch => {
    const draft = new Map(current);
    const failed = batch.findIndex(edit => !apply(draft, edit));
    if (failed === -1) current = draft;
    const snapshot = Array.from(current.keys()).sort().map(k => [k, current.get(k)]);
    return [failed === -1 ? null : failed, snapshot];
  });
}

for (const line of input.split("\n")) {
  if (line !== "") console.log(JSON.stringify(solve(JSON.parse(line))));
}
