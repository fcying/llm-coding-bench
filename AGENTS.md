# Workspace paths

- For development and testing, prefer the repository's `tmp/` for scratch files and temporary directories. A new benchmark run clears it. Never clear it yourself or disturb an active run.
- For every write, copy, move, redirect or deletion, use the full literal absolute path to the target so the security plugin can verify it. Do not use shell variables, command substitutions or globs in target paths. If a tool generates a path, read its output and use the exact path in subsequent commands, including cleanup.
- During an agent benchmark, the stricter `answer_file` rule below applies. These guidelines do not authorize additional writes.

# Agent benchmark

When the user explicitly asks this agent to take the benchmark, in any language, apply these rules immediately, **before loading the skill**, and throughout the run. This includes `start` (Docker), `start -n` and `start --native` (native). Do not trigger on questions, quoted commands, development requests, ordinary tests or API runs. The rules apply to the main agent and all subagents. Pass them to every solver before it starts.

- Do not browse, search, or read `benchmarks/`, `tests/`, `results/`, Git history, previous sessions, or other agents' work. Do not inspect reference answers, test vectors, mutations, or grading logic anywhere.
- Use only the current task's prompt, public tool schemas, and simulated tool results to solve it. Do not bypass these limits through scripts, tools, or delegation.
- Use one official session. Never copy, replay, fork, or modify benchmark session state. Never start a second session to try another answer.
- Never probe the grader, enumerate candidate answers, or obtain grading feedback before the official submission. Submit exactly once per turn. Only continue a task when the helper returns a simulated tool result and requests the next turn.
- If the declared context mode cannot be maintained, stop and report the interruption. Do not switch modes or restart.
- If any agent violates an integrity rule, stop immediately, report the violation and declare the run invalid. Do not submit further answers or present the score as valid.
- Run the unmodified skill helper as instructed. Do not inspect or modify the helper or grader.
- The only file an agent may write during the benchmark is the current `answer_file` returned by the helper under the repository's `./tmp/`. Stop and report the problem if the path is outside that directory, contains `..`, or passes through a symlink or junction.
- Do not create other scratch files, use system temporary directories or the home directory, or modify source code, configuration, or benchmark data. Never clear `./tmp/` yourself. Only the helper manages cleanup, checkpoints, and reports.

Load `.agents/skills/agent-bench/SKILL.md` as the first action and follow it to run all 40 tasks. Do not launch `run.py` or ask the user to run commands.
