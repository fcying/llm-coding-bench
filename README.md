# llm-coding-bench

An experimental benchmark for evaluating coding and native tool-calling behavior through an OpenAI-compatible Chat Completions API. It evaluates the model in its current deployment configuration; it does not manage models or set sampling or other inference parameters.

## Requirements and setup

Use Linux with Docker or Windows with Docker Desktop configured for Linux containers, Python 3.11 or newer, and an OpenAI-compatible API. The benchmark itself uses the Python standard library; candidate language toolchains are supplied by the Docker image. From the repository root on Linux:

```sh
export BENCH_MODEL='your-model-id'
python run.py
```

On Windows PowerShell:

```powershell
$env:BENCH_MODEL = 'your-model-id'
python run.py
```

`BENCH_MODEL` is required. `BENCH_BASE_URL` defaults to `http://127.0.0.1:8000/v1`; set it to use another local or remote endpoint. `BENCH_API_KEY` is optional; when empty or unset, no Authorization header is sent. Use HTTPS for remote endpoints and keep credentials out of commands and files shared with others.

The root `config.toml` is tracked and optional at runtime. Environment variables are recommended, particularly for credentials. Python 3.11 or newer provides the standard-library `tomllib` parser; no extra dependency is needed. Its default fields are:

```toml
BENCH_MODEL = "$BENCH_MODEL"
BENCH_BASE_URL = "$BENCH_BASE_URL"
BENCH_API_KEY = "$BENCH_API_KEY"
```

Each exact placeholder shown above reads the corresponding environment variable. Other strings are used literally, including empty strings. A missing file or field falls back to the corresponding environment variable; the default URL and empty key apply when unset, while the model remains required. The configuration does not set inference parameters. Set credentials through `BENCH_API_KEY`; **do not commit a literal API key** in the tracked `config.toml`.

## Runs

The default run uses the full set of 60 tasks. The fixed smoke and quick suites contain 6 and 13 tasks respectively. Filters select tasks by language, category, difficulty, or task ID; repeat runs measure variation rather than selecting the best result. A label distinguishes deployments without changing the model ID sent to the API.

```sh
python run.py --suite smoke
python run.py --suite quick
python run.py --language go
python run.py --category bugfix --repeat 3 --label quantized
python run.py --difficulty hard
python run.py --task go-reverse-words
python run.py --resume results/existing-run.json
```

Each new run creates uniquely named JSON and same-basename Markdown files directly in `results/`, without overwriting earlier runs. The JSON is saved atomically after each task. The Markdown report summarizes the current run's scores by language, category, and difficulty, performance metrics, and per-task results; it does not include raw responses. Replace `existing-run.json` above with the actual filename to resume an interrupted run; its identity and evaluation conditions must match. Historical results are read only when explicitly resuming. See `python run.py --help` for timeout and other execution options.

Results retain model answers, candidate code, execution diagnostics, and tool interactions for analysis. API credentials are not intended to be stored, but model responses and inputs can themselves contain sensitive data; review artifacts before sharing. The `results/` directory is ignored by Git.

## Execution and security

When candidate code first needs execution, the benchmark automatically builds a local Docker image from the project's build inputs if it is not already present in the local daemon, and reuses it on later runs. An existing image need not be downloaded or rebuilt. Review and tool-calling tasks do not need Docker. Image identity and toolchain versions matter when interpreting results: a pinned base-image digest and identical build inputs do **not** pin the Debian packages obtained from APT, so separate builds can differ.

Candidate code runs in disposable containers without host directory or Docker socket mounts, with network and resource restrictions. Expected outputs and scoring remain outside the container. Docker is a practical isolation boundary, **not** a virtual machine or an independently audited security guarantee. Do not run untrusted code on a host holding valuable secrets. Reference and mutant programs are trusted development fixtures; their execution tests use Docker and are enabled separately with `LCB_DOCKER_FULL=1`.

## Interpreting results

The dataset contains 50 coding and review tasks across Go, C, Python, Bash, and TypeScript, plus 10 tool-calling tasks. Review questions use closed candidate sets, not unrestricted code review. The tests and reference solutions are public and are not contamination-resistant. Smoke and filtered scores apply only to the selected tasks; the benchmark is not a general measure of programming ability.

Model failures are distinguished from API, unsupported, skipped, and infrastructure outcomes. Unresolved outcomes make scores incomplete. Repeated runs report distribution statistics rather than a best-of-N score. API and execution timing are distinct; token usage, reasoning usage, and derived speeds depend on what the API actually supplies and may be unavailable. Client-observed streaming latency is not necessarily server-side decoding speed. Server-side inference settings can affect both scores and timings.

## Development

On Linux:

```sh
PYTHONPATH=src python -m unittest discover -s tests
PYTHONPATH=src LCB_DOCKER_INTEGRATION=1 python -m unittest discover -s tests -p test_sandbox_integration.py
```

The Docker integration tests need a running daemon and network access for the first image build. No real model scores are included or implied.
