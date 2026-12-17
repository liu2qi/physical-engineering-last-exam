# Guarded Plan-Verify: Reliability Mechanisms for Long-Horizon Engineering Agents

Repository: [TODO https://github.com/liu2qi/physical-engineering-last-exam]
Commit: [TODO 40-character SHA] · Stage 2 model: `google-cloud/claude-opus-5-5`

**Headline finding.** On long engineering tasks the model is rarely the
weakest link — the plumbing is. A deliverable written to the wrong path, a
`done` declared before any file exists, a span silently switching from mm
to m, or one HTTP 400 from a sampling parameter the gateway rejects will
zero out hours of correct reasoning. This entry therefore spends its
complexity budget on deterministic guards around a strong rented model,
and on a model client that cannot die from protocol details.

> Draft status: bracketed slots are filled from the real 29-task dev run
> (official `eval/run.py`) before submission. No bracketed number below is
> a measured result yet. Synthetic checks are labelled as such and are
> never presented as dev scores.

![Figure 1 — architecture](figures/architecture.svg)

## 1. Insight and failure analysis (25)

We designed against five failure classes, each observable without a
grader: (i) missing or misplaced deliverables, (ii) unit/decimal slips,
(iii) action loops and clock exhaustion with no final summary, (iv)
conclusions with no source file read, and (v) transport failures —
install breakage, idle-proxy disconnects, rejected request parameters.
Class (v) is not hypothetical: the official model documentation states
Claude Opus 5.5 returns HTTP 400 if `temperature` is set, and an invalid
model request counts as the harness's outcome. A harness that sends
conventional sampling parameters would fail every task before reasoning
starts. [TODO: dev-set failure counts per class, Figure 3, before/after
each guard.]

## 2. Engineering reasoning (25)

Five ablatable mechanisms wrap a one-JSON-action-per-turn loop
(`exec` / `read_file` / `write_file` / `http` / `note` / `done`):

1. **Deliverable guard.** Paths named in the instruction are extracted up
   front; `done` is refused until each exists and is non-empty *in the
   task container* (`test -s`, shell-quoted), not on the model's claim.
2. **Unit ledger.** Quantities in instructions, tool output, notes and
   deliverables are normalised to SI with provenance. Value pairs a clean
   10×/100×/1000× apart trigger a decimal-slip warning to the model —
   the classic mm/m and kN/N failure made visible mid-task.
3. **Loop and budget guard.** Identical actions are cut at three repeats;
   turn and wall-clock budgets reserve wrap-up time, model calls are
   time-capped so they cannot eat that reserve, and a cancel frame
   produces an immediate `done` summary.
4. **Evidence index.** The final message lists source files actually
   read, so rubric graders can trace conclusions.
5. **Offline fallback.** If the model endpoint is unreachable, the
   harness still inventories the workspace and writes a structured stub
   with the SI ledger — partial credit instead of an empty submission.

The transport is a pure-standard-library WebSocket server: no install
step can fail inside the 2 CPU / 4 GB container, and startup is instant
against the 120 s limit. The model client streams (the egress proxy
closes connections idle for 30 minutes), marks Claude cache breakpoints,
sends no sampling parameters, sets a generous output limit, retries
429/5xx/timeouts with backoff, and adapts once if an endpoint rejects
`reasoning_effort`, `max_completion_tokens`, `cache_control` or streaming
by name. [TODO: one concrete dev task walked through end to end, compared
with a licensed engineer's workflow; ablation table, one row per guard.]

Pipeline checks so far (synthetic, not dev scores): 13 unit tests cover
the guards, ledger, streaming parser, 400-fallback, cancel handling and
context compaction; a scripted-model run over four invented mini-tasks
(one per discipline) plus a live WebSocket smoke test passes end to end,
including the guard rejecting a premature `done`.

## 3. Cross-model generalisation (15)

Nothing is tuned to one model beyond tolerant JSON extraction and the
documented gateway rules; the declared model is a one-line
`submission.yaml` change. Stage 2 runs on `google-cloud/claude-opus-5-5`
with Google's key. For local development we use a zero-budget route
allowed by the competition page: `artifacts/` generated with a
self-hosted open-weight model (`gpt-oss:20b` via Ollama, also serving as
the local judge), documented here, with `model_api` switched to the
sponsored model for submission. A 20B local model understates Stage 2
performance; we report it as a floor, not a forecast.

| Model | Route | Dev score (29) | Mean turns | Mean cost/task |
|---|---|---|---|---|
| claude-opus-5-5 | Stage 2 sponsored | [TODO if run] | [TODO] | [TODO] |
| gpt-oss:20b | local Ollama, $0 | [TODO] | [TODO] | $0 |
| [second local model] | local, $0 | [TODO] | [TODO] | $0 |

[TODO: which guards help every model, which help only one.]

## 4. Efficiency and scaling (20)

Sequential tool calls (1 of 8 concurrent slots) trade speed for
determinism and clean failure attribution. Context is compacted with the
plan state preserved; tool results are head/tail clipped; usage
(including cache-read tokens) is reported per call. Reasoning effort is
set to `high` rather than the gateway default `max`, and turns are capped
at 120 — the entry aims at the performance–cost Pareto frontier instead
of buying score with unbounded calls. [TODO: mean cost/task, turns/task,
wall-time distribution, and where accuracy plateaus, Figure 2.]

![Figure 2 — dev score vs mean cost per task](figures/score_cost.svg)

![Figure 3 — dev-set failure breakdown](figures/failure_breakdown.svg)

## 5. Clarity and visualisation (15)

Figure 1: architecture. Figure 2: dev score against mean cost per task,
per model. Figure 3: failure-category breakdown. Figures 2–3 are
generated from run logs by `figures/make_figures.py` in the repository;
the committed copies are regenerated from the real dev run before
submission (template placeholders are labelled as such until then).

## Limitations

Deliverable extraction is heuristic; files named only inside drawings, or
paths with spaces, rely on the model reading them. MCP tool catalogues
are not cached yet, so large catalogues cost context. The local-model dev
numbers are a floor for the sponsored Stage 2 model, not an estimate of
it. Outputs are competition answers, not construction-grade engineering
documents.
