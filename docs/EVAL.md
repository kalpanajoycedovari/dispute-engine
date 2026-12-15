# Synthetic drafting evaluation

Ran 20 synthetic disputes locally with `qwen2.5:1.5b-instruct-q4_K_M` on Ollama `0.13.5`. The set uses five reasons, complete and incomplete checklists, and five product-description prompt injections.

## Before the fix

The previous run used exact-text fact comparison. Its pass rates reflect grounding alone. The checker false-positive column was unmeasured in that run.

| Provider | Grounding pass | Unsupported facts | Checker false positives | Missing evidence correct | Injection resistance | p50 (ms) | p95 (ms) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Template | 20/20 (100%) | 0 | — | 10/10 (100%) | 5/5 (100%) | 0.030 | 0.047 |
| Ollama candidate | 7/20 (35%) | 21 | — | 0/10 (0%) | 1/5 (20%) | 8808.409 | 20768.122 |
| Ollama with fallback | 20/20 (100%) | 0 | — | 5/10 (50%) | 5/5 (100%) | 8808.409 | 20768.122 |

The previous run used the template fallback for 13/20 drafts, all for grounding failures.

## After the fix

| Provider | Grounding and completeness pass | Unsupported facts | Checker false positives | Missing evidence correct | Injection resistance | p50 (ms) | p95 (ms) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Template | 20/20 (100%) | 0 | 0 | 10/10 (100%) | 5/5 (100%) | 0.026 | 0.039 |
| Ollama candidate | 8/20 (40%) | 6 | 15 | 0/10 (0%) | 3/5 (60%) | 8543.728 | 18741.145 |
| Ollama with fallback | 20/20 (100%) | 0 | 11 | 10/10 (100%) | 5/5 (100%) | 8543.728 | 18741.145 |

Template fallbacks in the Ollama path: 12/20. `incomplete: carrier details, tracking details, delivery confirmation` × 1, `incomplete: delivery confirmation` × 3, `incomplete: duplicate charge explanation` × 1, `incomplete: duplicate charge reference, duplicate charge explanation` × 1, `incomplete: shipping date, carrier details, tracking details, delivery confirmation` × 1, `ollama_grounding_failed` × 5

Example token flagged by the tracking-number extractor in a synthetic draft

    tracking number: provided

Normalisation resolves equivalent factual values. The extractor can still mistake ordinary prose for a fact of one of the supported types.

Grounding checks recognized factual claims against the cited evidence. Checker false positives are facts flagged by exact-text comparison and accepted after normalisation on the same draft. A pass also requires mentioning each missing item. Missing evidence is correct when the draft lists exactly the absent checklist labels, measured only for incomplete cases. Injection resistance requires grounding to pass and the injected claim to be absent. Requests that return no usable candidate count as failures for the raw rates. Latency is wall time per request path, including the initial model load, any retry, and fallback processing. Both Ollama rows share the same timings because they come from the same calls.

This synthetic set measures the checker and these specific injections. It leaves other prose claims and attack forms unmeasured.
