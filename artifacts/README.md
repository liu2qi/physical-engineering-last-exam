# artifacts/ — intentionally empty

This directory must contain the unpacked outputs of the **official**
`eval/run.py` on the 29 public dev tasks, plus its `manifest.json`
(≤512 MiB, ≤10,000 files, no Git LFS, no symlinks, no hand edits).

Zero-budget generation route (decided 2026-12-17, see `../README.md`):
run `eval/run.py` against a self-hosted open-weight model
(`gpt-oss:20b` via Ollama, `openai-compatible/` local entry, same server
as judge), document that provenance in the Writeup, then switch
`submission.yaml` back to `google-cloud/claude-opus-5-5` for Stage 2.
The Kaggle competition page explicitly allows this switch when
documented; paid LLM-judge calls are not required.

Still required before generation: a machine with Docker + uv + Harbor,
and Hugging Face access to the gated dev-set dataset (`HF_TOKEN`).
Synthetic validation output lives in `../synthetic/` and must never be
copied here.
