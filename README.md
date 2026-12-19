# llm-coding-bench

Evaluate coding and native tool calling through an OpenAI-compatible Chat Completions API. Run a local coding model or use a hosted model as a reference baseline. The benchmark evaluates one deployment as served. It does not manage models, set inference parameters, run a coding agent, or rank historical results.

## Quick start

Use Python 3.11+, a working API endpoint, and Docker with a running Linux container daemon. On Windows, use Docker Desktop in Linux containers mode. The host needs no third-party Python packages, virtual environment, or candidate language toolchains. Run from the repository root; the benchmark prepares the image and creates `results/` automatically.

Linux:

```sh
export BENCH_MODEL='your-model-id'
python run.py
```

Windows PowerShell:

```powershell
$env:BENCH_MODEL = 'your-model-id'
python run.py
```

This runs **all 60 tasks** against `http://127.0.0.1:8000/v1` by default. For another endpoint, set `BENCH_BASE_URL` and, if required, `BENCH_API_KEY` before running. Use HTTPS for remote endpoints. To check the setup with just six tasks, run `python run.py --smoke` instead.

## API configuration

The repository includes [config.toml](config.toml). No copying or editing is required to use environment variables. These are the only supported settings:

```toml
BENCH_MODEL = "$BENCH_MODEL"
BENCH_BASE_URL = "$BENCH_BASE_URL"
BENCH_API_KEY = "$BENCH_API_KEY"
BENCH_TIMEOUT = 600
```

For each of the first three fields, the exact matching placeholder reads the corresponding environment variable. A missing field or file does the same. Other strings are literal, including `""`; there is no general variable expansion or `OPENAI_*` fallback.

- `BENCH_MODEL` must be a nonempty model ID accepted by the endpoint.
- `BENCH_BASE_URL` is the API base URL, not the full chat completions route. It defaults to the local URL above when unset.
- `BENCH_API_KEY` defaults to empty. An empty key omits the `Authorization` header. **Keep keys in the environment; never commit a key to the tracked file.**
- `BENCH_TIMEOUT` is a positive integer in seconds, set only in TOML. It defaults to `600` if omitted. Strings, environment references, floats and booleans are invalid.

The timeout covers **one logical API request**, not the run or the entire tool dialogue. Connecting (up to 10 seconds), waiting for the model, streaming, compatibility fallback and up to two safe transport retries share that budget. Each new tool dialogue request gets its own budget. Once model output arrives, the benchmark does not retry to get a better answer.

Streaming requests ask for usage via `stream_options.include_usage`. If the endpoint explicitly rejects that option, the benchmark can fall back once and remembers the setting for this run. Sampling and reasoning settings are controlled by the server.

## Choosing a run

Each invocation runs one selection serially and writes its own results. For another measurement, run the command again.

| Option | Effect |
| --- | --- |
| `--smoke` | Check the environment with six fixed tasks, one per language plus Tool Calling. |
| `--language NAME` | Run one group: `go`, `c`, `python`, `bash`, `typescript`, or `json` (Tool Calling). |
| `--task ID` | Run one exact task ID from the [manifest](benchmarks/manifest.json) or its included task files. |
| `--label TEXT` | Add a label to the filenames and metadata only. It does not change the model, requests, image, tasks or scoring. |
| `--rebuild` | Force a fresh Docker build if a candidate needs execution. |

Use at most one of `--smoke`, `--language` and `--task`. Lists and wildcards are not supported. Invalid selections fail before any API request. `--label` and `--rebuild` work with any mode.

```sh
python run.py --smoke
python run.py --language go
python run.py --task python-status-protocol
python run.py --label Q4_K_M
python run.py --rebuild
python run.py --rebuild --smoke
python run.py --help
```

## Dataset and scoring

| Group | Easy | Medium | Hard | Total |
| --- | ---: | ---: | ---: | ---: |
| Coding (Go, C, Python, Bash, TypeScript) | 10 | 25 | 15 | 50 |
| Tool Calling | 2 | 5 | 3 | 10 |
| Overall | 12 | 30 | 18 | 60 |

Each programming language has ten tasks: three code generation, three bugfix, two review and two instruction following. Review requires selecting the exact set of defects from a closed list. Tool tasks check calls, arguments and final answers against fixed fixtures. Scoring is deterministic, without an LLM judge or automatic answer repair. The tests and reference solutions are public and may appear in training data. Scores measure performance on these tasks, not general programming ability.

To reproduce an older dataset, find the original revision with `git log --oneline -- benchmarks/`. Check out the **whole revision** in a separate working tree so the runner and grading assets match. Replace `<commit>` with the chosen commit ID and follow that revision's README:

```sh
git worktree add --detach ../llm-coding-bench-old <commit>
cd ../llm-coding-bench-old
```

Check the recorded dataset version and hash against the original result. Matching tasks alone do not reproduce the serving configuration or toolchain versions.

## Docker image and isolation

The first candidate that needs execution triggers a check of the local `llm-coding-bench` image (`llm-coding-bench:latest`). Review and Tool Calling do not need Docker, even with `--rebuild`.

- The `llm-coding-bench.build-hash` image label must match the full SHA256 of the [Dockerfile](environments/Dockerfile) and actual build inputs. A missing image, missing label or mismatch triggers a build. Changes to the API, model, dataset or ordinary host Python code do not. The run uses the verified **image ID**, not the mutable tag.
- `--rebuild` bypasses reuse and builds with `--no-cache --pull=false` at most once per run, then continues the benchmark. A failed build is an infrastructure error. The run neither retries the build for each task nor falls back to an old image. Review and Tool Calling can still proceed.
- The Debian 13 base is pinned by digest. A build may need network access for the base image and Debian packages. APT package versions can change between builds. Configure registry mirrors in Docker itself. The benchmark does not periodically refresh images, remove old images or prune caches.

Candidate source and compiled programs run only in restricted Docker containers, never on the host. Each test case runs in isolation, without network access, host directory mounts, Docker socket or host credentials. Containers run as non-root with a read-only root filesystem, dropped capabilities and no privilege escalation. Limits cover CPU, memory, processes, files, temporary storage, elapsed time and output. Expected outputs and scoring stay on the host.

Docker is **not a virtual machine or a guarantee of safety**. Avoid running untrusted code on a host with valuable secrets.

## Reading results

The terminal shows task progress, outcomes, failure reasons, elapsed time, generation speed and running pass counts. The final summary separates Coding, Tool Calling and Overall scores. **Smoke, language and single-task scores describe only the selected tasks**, not the full benchmark.

Each run creates a matching JSON and Markdown pair in `results/`:

```text
{model}_{mode}[_{label}]_{YYYYMMDD_HHMMSS}.{ext}

results/my-model_full_20261219_093015.json
results/my-model_full_20261219_093015.md
results/my-model_smoke_Q4_K_M_20261219_095200.json
results/my-model_smoke_Q4_K_M_20261219_095200.md
```

The name uses `BENCH_MODEL`, the mode (`full`, `smoke`, language or task ID), the optional label and the UTC start time. Unsafe filename characters become `-`. If either filename already exists, both names take the next free suffix (`_2`, `_3`, etc.) before the extension. New runs never overwrite or restore previous runs.

- **JSON** is saved atomically after each task. It records versions, dataset hash, selected tasks, model, redacted endpoint, request policy and attempts, scores and timings. When Docker is used, it records the build hash, image ID, base digest and toolchain versions. It also includes raw responses, candidate code, diagnostics, failed inputs and expected versus actual outputs, and tool interactions.
- **Markdown** summarizes the environment, selection, completion status, scores by language, category and difficulty, performance and individual outcomes with failure reasons. It omits raw responses and candidate source.

Incorrect answers, explicit truncation, compilation or runtime failures, candidate timeouts and output limits count against the model. API errors, infrastructure errors, unsupported tasks and skipped tasks are unresolved, not model failures. Unresolved tasks make the score **Incomplete**. On Ctrl+C the benchmark tries to write the current report. An abrupt interruption leaves the last successfully saved JSON; unexecuted tasks are not counted as failures.

The API key is not recorded, but responses and diagnostics may contain sensitive data. Review files before sharing. Git ignores `results/`.

### Performance metrics

- Run and task elapsed times include more than API time. Sandbox time includes compilation, execution and container overhead. Docker time does not enter model generation speed.
- Time to first token (TTFT) excludes empty and role-only streaming events. Time to first visible content can be longer, for example when reasoning precedes the answer. Reasoning is not scored.
- Usage comes from the API, not character counts. Reasoning tokens are not added to completion tokens a second time. Multi-turn tool tasks can have multiple requests; request counts, transport attempts and tool calls are separate.
- Client-estimated tokens/s reflects network and protocol overhead. Server-reported tokens/s reflects timing supplied by the endpoint. Missing metrics are `null` in JSON and `N/A` in the report and terminal.

## Development

Run unit tests from the repository root on Linux:

```sh
PYTHONPATH=src python -m unittest discover -s tests
```

Or on Windows PowerShell:

```powershell
$env:PYTHONPATH = 'src'
python -m unittest discover -s tests
```

CI runs unit tests on both platforms and real Docker checks on Linux. To exercise the CLI and sandbox integrations and validate all coding references and deliberately faulty implementations, use a running Linux Docker daemon. These tests do not require a live model API.

```sh
PYTHONPATH=src LCB_DOCKER_INTEGRATION=1 python -m unittest discover -s tests -p 'test_*integration.py'
PYTHONPATH=src LCB_DOCKER_FULL=1 python -m unittest discover -s tests -p 'test_dataset.py'
```
