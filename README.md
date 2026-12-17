# Guarded Plan-Verify Harness — Physical-Engineering's Last Exam

An original, dependency-free agent harness for the Kaggle competition
*Physical-Engineering's Last Exam* (PLE): 85 long-horizon engineering tasks
(structural, civil, electrical, mechanical), 29 public dev tasks and 56
hidden tasks, each up to 6 hours in an isolated container.
Competition: https://www.kaggle.com/competitions/physical-engineerings-last-exam
(deadline 2027-01-05 23:59 UTC = 2027-01-06 07:59 Asia/Shanghai).
Planned public repository: `physical-engineering-last-exam`.

## Idea

Model strength is rented; reliability is owned. This harness spends its
complexity budget on the failure modes that actually zero out long tasks:

| Mechanism | Failure it prevents |
|---|---|
| Deliverable guard | `done` before the named files exist / at the wrong path |
| Unit ledger (SI normalisation + decimal-slip detection) | silent mm/m, kN/N, MPa/Pa errors |
| Loop + budget guard | repeated identical actions, no time left to summarise |
| Evidence index | conclusions with no source file read |
| Offline fallback | empty submission when the model endpoint is unreachable |
| Stdlib-only WebSocket server | install/build failures in the 2 CPU / 4 GB container |
| Gateway-safe model client | HTTP 400s (no `temperature` for Claude Opus 5.5), idle-proxy timeouts (streaming), uncached prefixes (`cache_control` marks), transient 429/5xx (backoff retry) |

## Model and zero-budget route

Verified against the Kaggle page and `google-research/ple` `docs/models.md`
on 2026-12-17 (11 sponsored `google-cloud/*` models):

- **Stage 2 (scored): `google-cloud/claude-opus-5-5`.** Google supplies the
  evaluation key at no cost to the entrant; custom API keys and external
  model servers are blocked by the egress proxy. Reasoning effort is set
  to `high` (not the gateway default `max`) in `submission.yaml` as cost
  control for the performance–cost Pareto ranking; delete that env line to
  restore `max`. The harness is model-agnostic (one JSON action per turn
  over any OpenAI-compatible endpoint), so switching the declared model is
  a one-line `submission.yaml` change before freezing.
- **Local dev / `artifacts/` generation: $0 route.** The Kaggle page allows
  generating `artifacts/` with any self-hosted open-weight model or
  personal API, documenting the setup in the Writeup, then switching
  `model_api` to the target sponsored model; paid LLM-judge calls are not
  required (organizers re-score). Planned: `gpt-oss:20b` via Ollama
  (officially tested in `docs/local-models.md`) as an
  `openai-compatible/<model>` local entry, with the same server as judge
  (`eval/run.py` option 3). Trade-off: a 20B local model scores well below
  Claude Opus 5.5, so dev numbers understate Stage 2; the Writeup must say
  so explicitly. Note `docs/rules.md` (fair play) states artifacts should
  come from the declared model — the Kaggle overview says the switch
  "will not disqualify you" if documented; provenance is documented either
  way, and this tension is flagged in `SUBMISSION.md`.
- **Not used:** free-tier commercial APIs (signup/key required, quotas and
  rate limits are a poor fit for 29 multi-hour tasks) and paid proxies.
  Lowest-cost paid fallback, if ever approved: `kit/model_proxy` on an own
  Google Cloud project with a cheap sponsored model
  (`google-cloud/gemini-3.8-flash` or `google-cloud/gemma-4-26b`) for
  artifacts + judge, measuring cost on a task subset before the full 29.

## Layout

- `serve.py` — RFC 6455 WebSocket server (stdlib only) speaking protocol v1:
  `exec` / `read_file` / `write_file` / `http` requests, `log` / `usage` /
  `done` one-way frames, `cancel` handling, 16 MiB frame cap, chunked
  10 MB writes.
- `harness.py` — orchestration loop: one-JSON-action-per-turn model
  protocol (any OpenAI-compatible endpoint), guards above, streaming model
  client with retry and endpoint-compatibility fallbacks.
- `submission.yaml` — entry declaration (validated with the official
  kit's `spec` parser; full `kit check` needs Docker).
- `tests/` — unit tests (guards, ledger, loop, offline fallback, model
  payload/streaming/400-fallback, cancel, compaction).
- `synthetic/` — **synthetic** end-to-end validation with a scripted fake
  model + live WebSocket smoke test. Not a dev-set score.
- `artifacts/` — must be filled by the official `eval/run.py` on the 29
  public dev tasks. Hand-written or synthetic files must never go here.
- `WRITEUP.md` — Kaggle Writeup draft (≤2,000 words); bracketed slots must
  be filled from real dev-set runs before submitting.
- `figures/` — architecture diagram plus score/cost and failure-breakdown
  figures; `make_figures.py` regenerates the latter two from real run data
  (current versions are labelled templates with no data).
- `SUBMISSION.md` — Chinese submission checklist and current blockers.

## Run locally

```bash
python3 -m unittest discover -s tests -v
python3 synthetic/run_synthetic.py

# real task container simulation: point at any OpenAI-compatible endpoint
MODEL_BASE_URL=https://<endpoint>/v1 MODEL_API_KEY=<key> \
MODEL_NAME=<model> PORT=8000 python3 serve.py
```

Model endpoint/key are read from the environment only. In evaluation the
kit injects `MODEL_API`, `MODEL_NAME`, `MODEL_BASE_URL`, `MODEL_API_KEY`
(also mirrored as `OPENAI_BASE_URL` / `OPENAI_API_KEY`); see
`docs/models.md`. Optional knobs: `HARNESS_MAX_TURNS`,
`HARNESS_REASONING_EFFORT`, `HARNESS_MAX_OUTPUT_TOKENS` (default 32000).

## Official pipeline (remaining steps)

1. Create the public GitHub repo `physical-engineering-last-exam`, push,
   note the 40-character commit SHA (see `SUBMISSION.md` for the current
   GitHub App blocker).
2. On a machine with Docker + uv: clone `google-research/ple`, install
   Harbor (`uv tool install harbor==0.20.0 --with websockets`), accept the
   gated Hugging Face dev-set terms and set `HF_TOKEN`.
3. `uv run python -m kit check <this repo>` (needs a model route above).
4. Generate `artifacts/` with `uv run python eval/run.py <this repo>` on
   the 29 dev tasks; verify with `uv run python -m kit artifacts`.
5. Fill `WRITEUP.md` numbers/figures from those runs; freeze a commit.
6. Submit the Kaggle Writeup with repo link + commit SHA under
   Project Links. Login, rules acceptance and the final Submit are done
   by the entrant personally — see `SUBMISSION.md`.

## Known limits

- Sequential tool calls (1 of 8 allowed concurrent requests) — trades speed
  for determinism and simpler failure attribution.
- Deliverable extraction is heuristic; instructions that name files only
  inside images/PDFs, or paths containing spaces, rely on the model.
- No MCP tool-catalogue caching yet; large catalogues cost context.
- Engineering outputs are competition answers, not construction documents.
