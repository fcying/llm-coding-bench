# llm-coding-bench

Benchmark coding and tool calling with an OpenAI-compatible Chat Completions API. Dataset 7.1.0 has 10 tasks each for Go, C, Python and simulated tools. Compare scores only across runs with the same dataset hash. Do not combine 7.0 and 7.1 scores.

Version 7.1 replaces `go-review-routes` with `go-review-build-cache` and `c-fence-retry` with `c-diagnose-range-remap`. It simplifies seven tasks and adds prerequisite handling to `tool-change-gate`. The other 30 tasks, including all four smoke tasks, are unchanged. Category and difficulty counts are unchanged.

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

`--smoke` defaults to `--reasoning none` for both Docker and native runs, ignoring `BENCH_REASONING`. To test reasoning or use a model that rejects `none`, specify a supported level, e.g. `python run.py --smoke --reasoning high`.

For other runs, set `BENCH_REASONING` in `config.toml` or the environment to `none`, `minimal`, `low`, `medium`, `high`, `xhigh` or `max`. Leave it unset or empty to omit `reasoning_effort` and use the server default. `none` explicitly requests no reasoning. Supported values depend on the model. Reports record the requested setting, not whether the server honored it.

Each run saves a Markdown report and detailed JSON results in `results/`. Docker and native runs use the same filename format, with the full dataset version before the timestamp, e.g. `model_full_high_Q4_v7.1.0_20261221_153837.json` and its matching `.md`. The report shows scores first, separates failed tasks from unresolved ones, and includes review and tool metrics when available. The **Environment** section lists toolchain versions and the full dataset hash. The API endpoint is recorded only in JSON.

Chat requests retry connection failures and HTTP 408, 429, 500, 502, 503 and 504. HTTP retries wait 1 then 2 seconds unless the server specifies `Retry-After`. All attempts, including `stream_options` fallback, share `BENCH_TIMEOUT` and a limit of three attempts per request. A retry repeats only the current turn, not completed tool calls. If the request still fails, the run stops at the first `API Error` and marks the remaining tasks as skipped.

Streaming requests allow 120 seconds of read inactivity. A stalled read can trigger a retry before any response body arrives (`response_timeout`) or after only heartbeats, role metadata or reasoning (`stream_idle_timeout`). Once answer text, a refusal, a tool call fragment or a finish signal arrives, the client does not replay the turn. An incomplete SSE event also blocks replay. The overall deadline (`total_timeout`) still applies across attempts. The server may continue processing and billing an abandoned request.

Retries are logged on stderr. JSON `requests[].failed_attempts` records HTTP status when available, body bytes read, and elapsed times in seconds from the start of that request, including prior retries. Failed attempts do not store partial response text. Markdown shows the last failure under **Unresolved Tasks**.

**Performance** shows how many requests contributed to timing measurements and how many tasks contributed to throughput averages. Observed reasoning time sums only measurable spans. JSON records a value for `reasoning_seconds` only when timing covers every request. In **Tasks**, tokens are completion tokens and reasoning share is the fraction reported as reasoning by the server.

**Stream idle** summarizes one peak per completed streaming request: the longest gap between consecutive nonempty body reads at the client, including heartbeats. JSON stores `max_stream_idle_seconds` per response. The report shows the mean, nearest-rank P95 and maximum of these peaks. Initial waits, retry delays and time after the last read are excluded. Single-read streams have no measurable gap. Failed attempts keep their own measurements for diagnostics only.

## Preview or regenerate Markdown

```sh
python run.py --report                         # Synthetic preview in results/preview.md
python run.py --report results/run.json        # Regenerate Markdown from saved run data
python run.py --report "results/*.json"        # All matching API results
python run.py --report results/a.json results/b.json
python run.py --report "results/agent/*/report.json"
```

`--report` works offline without reading API configuration, starting Docker or clearing `tmp/`. With no paths it writes only a clearly marked preview, not a JSON result. With paths it rebuilds Markdown from the saved scores. Globs are relative to the current directory; quote them to let the program expand them.

For legacy API results, `--report` renames the JSON without changing its contents, using the dataset version stored in that file. It removes the old matching `.md` only after writing the new report. Migration requires hard-link support and refuses to overwrite an existing destination pair or either file. Already versioned results and Agent `report.json` files keep their names. Invalid files, name conflicts and unmatched patterns are reported without stopping the batch and cause a nonzero exit status.
