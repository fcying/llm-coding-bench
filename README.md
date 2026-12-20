# llm-coding-bench

Benchmark coding and tool calling with an OpenAI-compatible Chat Completions API.

## Quick start

Use Python 3.11+ and Docker running Linux containers. From the repository root, set your model ID and run a four-task smoke test:

```sh
export BENCH_MODEL='your-model-id'
python run.py --smoke
```

In PowerShell, use `$env:BENCH_MODEL = 'your-model-id'` instead of `export`.

The API defaults to `http://127.0.0.1:8000/v1`. Set `BENCH_BASE_URL` for a different endpoint and `BENCH_API_KEY` if authentication is required. To change the request timeout (600 seconds by default), edit `BENCH_TIMEOUT` in [config.toml](config.toml).

## Usage

```sh
python run.py                          # Run all 40 tasks
python run.py --language go            # Run one language
python run.py --language json          # Run tool calling tasks
python run.py --task python-log-level  # Run one task
python run.py --label Q4_K_M           # Label the results
python run.py --smoke --rebuild        # Rebuild the Docker image before testing
```

Choose at most one of `--smoke`, `--language` and `--task`. Use `go`, `c`, `python` or `json` (simulated developer tools) to run one group of 10 tasks.

Each run saves a Markdown report and detailed JSON results in `results/`. After five consecutive API request failures, the run stops and marks remaining tasks as skipped. Retries of the same request count as one failure.
