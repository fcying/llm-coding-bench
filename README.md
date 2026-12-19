# llm-coding-bench

An experimental benchmark for evaluating coding and native tool calling through an OpenAI-compatible Chat Completions API. Scores should not be treated as a validated public leaderboard.

## Status and security

The dataset defines 50 coding tasks across five languages and 10 tool tasks. The fixed smoke suite contains five language tasks (including a closed-set TypeScript review) and one multi-turn tool task. Review questions use closed candidate sets and do not measure unrestricted code review. Coding answers execute only through the experimental QEMU guest runner; there is no host execution fallback. **No guest image is distributed or prevalidated, and this isolation mechanism has not received an independent adversarial security audit.** Do not run untrusted code on a host containing valuable secrets. See [guest provisioning and limitations](environments/README.md) before use. Without a configured, independently trusted guest image, coding tasks produce `Infrastructure Error`, not a model failure.

Reference and mutant programs in the repository are trusted development fixtures, not model output. The developer test suite executes these fixtures directly to check their expected behavior.

## Requirements

- Python 3.11+.
- An OpenAI-compatible Chat Completions endpoint.
- For coding evaluation: Linux/POSIX host, QEMU and qemu-img, and a separately built and approved guest image. The guest image's toolchains and trusted runner must match the documented protocol. Software virtualization is used.

## Run the smoke suite

Run from the repository root so the dataset and its vector paths are available:

```sh
python -m pip install -e .
cp configs/models.example.toml models.toml
# Edit models.toml; configure an approved guest image and its SHA-256.
export BENCH_API_KEY='your-api-key'
llm-coding-bench run --config models.toml --model local --suite smoke --output out/smoke.json
```

Use `--suite quick` or `--suite full` for the fixed larger sets. Filters select from the full dataset unless a suite is specified explicitly:

```sh
llm-coding-bench run --config models.toml --model local --language go --output out/go.json
llm-coding-bench run --config models.toml --model local --category review --repeat 3 --output out/review.json
llm-coding-bench run --config models.toml --model local --task go-reverse-words --output out/task.json
llm-coding-bench compare out/ --output out/comparison.md
```

`--resume` continues only the unstarted suffix of an existing result with identical dataset, task selection, model parameters, timeout, and image fingerprint. Completed failures and infrastructure errors are preserved; resume does not regenerate a completed answer. Comparisons separate mismatched datasets and evaluation conditions, and leave incomplete results unranked. Explicitly declaring an unsupported tool capability in the model configuration marks affected tasks `Unsupported`; an API error alone does not establish whether a model or backend supports the capability.

For a local server requiring no authentication, use a nonempty placeholder environment value if appropriate. The key itself must not be placed in the config. API requests are sent to the configured endpoint; use HTTPS for remote endpoints. `models.toml` can contain private endpoint details and should not be committed.

The command writes private JSON and a Markdown report. It retains raw API responses and candidate source for review; they can contain sensitive data. The key is redacted by exact string matching, which cannot detect transformed secrets. Inspect artifacts before sharing. Tests and reference solutions are published and are not contamination-resistant. Smoke scores cover only this small fixed suite.

Each coding answer must be a plain complete source file. Only fixed guest commands are supported. The controller compares stdout against its private expected outputs; the guest receives only the current input, not expected values or other cases. API and sandbox failures are reported separately from model failures. No unsupported request parameters are silently removed. Transport retries are restricted to failures before response headers; a retry can still duplicate a request or charge.

`Passed / selected tasks` is reported only when every selected task has a resolved outcome. `Unsupported`, `Skipped`, and `Infrastructure Error` remain in the denominator and make the score incomplete. Tool calls are tested separately from coding tasks. Non-streaming requests do not provide a first-token latency.

## Development

```sh
PYTHONPATH=src python -m unittest discover -s tests
```

A trusted guest image must be independently provisioned and evaluated. The dataset and execution boundary are experimental; published scores require independent task review, reference and mutant validation, and a security audit. No external dataset is included in the scores.
