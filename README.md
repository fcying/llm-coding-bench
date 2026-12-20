# llm-coding-bench

Benchmark coding and tool calling with an OpenAI-compatible Chat Completions API. Dataset 6.0.0 has 10 tasks each for Go, C, Python and simulated tools. Compare scores only across runs with the same dataset hash.

## Quick start

Use Python 3.11+ and, by default, Docker running Linux containers. From the repository root, list the available models and run a four-task smoke test:

```sh
python run.py --list-models
python run.py --model your-model-id --smoke
```

Requests and reports use the server's model ID, falling back to `--model` or `BENCH_MODEL` if `/models` provides none. A single model is selected automatically. With multiple models, specify a listed ID.

Set `BENCH_LABEL = "Q4_K_M"` in `config.toml` or set the `BENCH_LABEL` environment variable to label filenames and reports. Use `--label Q8_0` to override it or `--label ""` to omit it for one run.

The API defaults to `http://127.0.0.1:8000/v1`. Set `BENCH_BASE_URL` for a different endpoint and `BENCH_API_KEY` if authentication is required. To change the request timeout (600 seconds by default), edit `BENCH_TIMEOUT` in [config.toml](config.toml).

**Keep the repository's `tmp/` directory free of personal files.** Each new API or agent run clears it, including unsubmitted answers. Continuing an agent session does not clear it. Saved reports stay in `results/`.

Concurrent benchmark runs in the same repository are not supported. To run benchmarks in parallel, use a separate repository directory for each run.

## Agent mode

Ask the coding agent to take the benchmark in your own words, or send `start` (Docker) or `start -n` (native). Docker is the default unless you explicitly request execution directly on the host. The [skill](.agents/skills/agent-bench/SKILL.md) runs all 40 tasks and saves JSON and Markdown reports in `results/agent/`. The agent needs file and command access, but no benchmark API configuration. The benchmark imposes no token budget or answering deadline.

**Agent mode is an honor-system benchmark.** The skill tells the agent not to read solutions, grading data, past reports or Git history, but it does not restrict repository access. Docker isolates submitted programs, not the agent.

The skill prefers `isolated`: a fresh context per task, shared across that task's tool calls. Otherwise it uses `shared`: one session for the entire run. The host manages context compression; the skill never forces it. Reports record the answering agent, model ID and context mode when known. Compare runs using the same mode.

## Running without Docker

Use `-n` or `--native` with `run.py`, or send `start -n` or `start --native` to an agent. **Native runs generated code with your account's permissions, including file and network access. Use a disposable VM.** Timeouts and output limits still apply, but Docker isolation and memory limits do not.

A full native run needs Python 3.11+, `go` and `gcc` (C11) on PATH. Only the selected languages are checked. Missing tools stop the API run; an agent can offer to install them with your approval. Docker mode stops if Docker is unavailable, without falling back to native. Reviews, pure diagnosis and simulated tools need neither Docker nor compilers.

## API usage

```sh
python run.py                          # Run all 40 tasks
python run.py -n --smoke               # Native smoke test without Docker
python run.py --language go            # Run one language
python run.py --language json          # Run tool calling tasks
python run.py --task python-log-level  # Run one task
python run.py --label Q4_K_M           # Label the results
python run.py --reasoning high         # Override BENCH_REASONING for this run
python run.py --rebuild                # Rebuild the Docker image and exit
```

Choose at most one of `--smoke`, `--language` and `--task`. Use `go`, `c`, `python` or `json` (simulated developer tools) to run one group of 10 tasks.

`python run.py --rebuild` rebuilds the Docker image without cache, streams build logs, verifies the image and prints toolchain versions. It does not read API configuration, contact a model, clear `tmp/` or create reports.

Each Docker build uses a temporary Buildx configuration under `tmp/` instead of `~/.docker/buildx`. Docker credentials and connection settings are unchanged.

Set `BENCH_REASONING` in `config.toml` or the environment to `none`, `minimal`, `low`, `medium`, `high`, `xhigh` or `max`. Leave it unset or empty to omit `reasoning_effort` and use the server default. `none` explicitly requests no reasoning. Supported values depend on the model. Reports record the requested setting, not whether the server honored it.

Each run saves a Markdown report and detailed JSON results in `results/`. Docker and native runs use the same filename format. See the Markdown report's **Environment** section for the execution environment and available toolchain versions.

The first `API Error` stops the run and marks all remaining tasks as skipped. Connection retries within a request still apply.

Reasoning time is `N/A` unless every request has a measurable reasoning span. `reasoning_seconds_observed` sums the available spans and `reasoning_requests_observed` counts the requests they came from. Reasoning share is the server-reported reasoning token count divided by completion tokens.
