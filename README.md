# llm-coding-bench

Benchmark coding and tool calling with an OpenAI-compatible Chat Completions API.

## Quick start

Use Python 3.11+ and Docker running Linux containers. From the repository root, list the available models and run a four-task smoke test:

```sh
python run.py --list-models
python run.py --model your-model-id --smoke
```

Set `BENCH_MODEL` for a default model. `--model` overrides it for one run. With one available model, requests use its ID while filenames and reports keep your chosen name. JSON records the ID sent as `model.request_id`. With multiple models, an unknown ID stops the run. If `/models` fails or lists no models, runs warn and use your configured ID. `--list-models` reports the error instead.

The API defaults to `http://127.0.0.1:8000/v1`. Set `BENCH_BASE_URL` for a different endpoint and `BENCH_API_KEY` if authentication is required. To change the request timeout (600 seconds by default), edit `BENCH_TIMEOUT` in [config.toml](config.toml).

## Usage

```sh
python run.py                          # Run all 40 tasks
python run.py --language go            # Run one language
python run.py --language json          # Run tool calling tasks
python run.py --task python-log-level  # Run one task
python run.py --label Q4_K_M           # Label the results
python run.py --reasoning high         # Override BENCH_REASONING for this run
python run.py --smoke --rebuild        # Rebuild the Docker image before testing
```

Choose at most one of `--smoke`, `--language` and `--task`. Use `go`, `c`, `python` or `json` (simulated developer tools) to run one group of 10 tasks.

Set `BENCH_REASONING` in `config.toml` or the environment to `none`, `minimal`, `low`, `medium`, `high`, `xhigh` or `max`. Leave it unset or empty to omit `reasoning_effort` and use the server default. `none` explicitly requests no reasoning. Supported values depend on the model. Reports record the requested setting, not whether the server honored it.

Each run saves a Markdown report and detailed JSON results in `results/`. The first `API Error` stops the run and marks all remaining tasks as skipped. Connection retries within a request still apply.

Reasoning time is `N/A` unless every request has a measurable reasoning span. `reasoning_seconds_observed` sums the available spans and `reasoning_requests_observed` counts the requests they came from. Reasoning share is the server-reported reasoning token count divided by completion tokens.
