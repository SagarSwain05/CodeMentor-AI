# Coding Task Factory Validation

**Status:** COMPLETE

**Repository baseline:** `pallets/click` at `fd183b2ced1cb5857784fe7fb22f4982f671f098`

**Model:** Ollama `qwen2.5-coder:14b` was attempted, but its candidates were rejected; accepted packages were hand-authored.

**Tools:** CodeMentor provider failover, BM25 RAG, syntax/security analyzers, Git, Python, pytest 8.3.5, Docker, Harbor 0.25.x.

| Axis | Task | Base commit | nop | oracle | Mutations | Local validation (s) | Harbor runs (s) |
|---|---|---|---:|---:|---:|---:|---:|
| cli-output-formatting | `cli-output-command-registration-order` | `fd183b2ced1cb5857784fe7fb22f4982f671f098` | 0.0 | 1.0 | 2/2 | 7.4 | 29.3 |
| command-routing-lifecycle | `command-routing-aliases` | `fd183b2ced1cb5857784fe7fb22f4982f671f098` | 0.0 | 1.0 | 2/2 | 10.1 | 29.8 |
| error-handling-interactive-ux | `error-handling-command-suggestions` | `fd183b2ced1cb5857784fe7fb22f4982f671f098` | 0.0 | 1.0 | 2/2 | 7.0 | 28.8 |
| input-precedence-environment | `input-precedence-empty-envvar` | `fd183b2ced1cb5857784fe7fb22f4982f671f098` | 0.0 | 1.0 | 2/2 | 8.4 | 30.3 |
| type-validation | `type-validation-unicode-choice-normalization` | `fd183b2ced1cb5857784fe7fb22f4982f671f098` | 0.0 | 1.0 | 2/2 | 8.5 | 31.3 |

The Ollama-only type-validation attempt exhausted three sequential generation attempts without an acceptable candidate; all five packages were hand-authored and independently validated.

The local Ollama request deadline is 600 seconds; cloud API keys are not used and Ollama-only mode does not fall back to cloud providers.
Harbor acceptance requires `nop=0.0` and `oracle=1.0` for every task.
