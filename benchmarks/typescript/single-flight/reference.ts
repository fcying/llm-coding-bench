declare function require(name: string): { readFileSync(fd: number, encoding: string): string };
const input = require("fs").readFileSync(0, "utf8");

type Action = ["get", string, string] | ["cancel", string] | ["ok" | "error", number];
type Job = {ticket: number; key: string; clients: Set<string>};

function solve(q: {slots: number; events: Action[]}) {
  const active = new Map<string, Job>();
  const waiting = new Map<string, Job>();
  const queue: Job[] = [];
  const running = new Map<number, Job>();
  const trace: (string | number)[][] = [];

  q.events.forEach((event, index) => {
    if (event[0] === "get") {
      const [, client, key] = event;
      if (waiting.has(client)) return;
      let job = active.get(key);
      if (!job) {
        job = {ticket: index, key, clients: new Set<string>()};
        active.set(key, job);
        queue.push(job);
      }
      job.clients.add(client);
      waiting.set(client, job);
    } else if (event[0] === "cancel") {
      const client = event[1];
      const job = waiting.get(client);
      if (!job) return;
      waiting.delete(client);
      job.clients.delete(client);
      if (job.clients.size === 0) {
        active.delete(job.key);
        if (running.has(job.ticket)) trace.push(["abort", job.ticket]);
      }
    } else {
      const job = running.get(event[1]);
      if (!job) return;
      running.delete(job.ticket);
      if (job.clients.size) active.delete(job.key);
      for (const client of job.clients) {
        waiting.delete(client);
        trace.push([event[0], job.ticket, client]);
      }
    }
    while (running.size < q.slots && queue.length) {
      const next = queue.shift()!;
      if (!next.clients.size) continue;
      running.set(next.ticket, next);
      trace.push(["start", next.ticket, next.key]);
    }
  });
  return trace;
}

for (const line of input.split("\n")) {
  if (line !== "") console.log(JSON.stringify(solve(JSON.parse(line))));
}
