# Agent benchmark

When the entire user message is `start`, the following rules apply immediately, **before loading the skill**, and throughout the run. They apply to the main agent and all subagents. Pass them to every solver before it starts.

- Do not browse, search, or read `benchmarks/`, `tests/`, `results/`, Git history, previous sessions, or other agents' work. Do not inspect reference answers, test vectors, mutations, or grading logic anywhere.
- Use only the current task's prompt, public tool schemas, and simulated tool results to solve it. Do not bypass these limits through scripts, tools, or delegation.
- Run the unmodified skill helper as instructed and write answers only to the `answer_file` it returns. Do not inspect or modify the helper or grader.

Load `.agents/skills/agent-bench/SKILL.md` as the first action and follow it to run all 40 tasks. Do not launch `run.py` or ask the user to run commands.
