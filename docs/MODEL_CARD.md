# Win probability model v0.1.0

## Purpose and data

This prototype estimates the probability that a dispute is ultimately won from facts available when preparing a response. The training data and all reported evaluation results are synthetic. The dataset contains 5,000 simulated GBP disputes generated with seed `42`. See [the generator assumptions](DATA.md).

## Inputs and evaluation

The model uses dispute reason, amount band in minor units, evidence checklist count and share, delivery confirmation, tracking availability, days from order to dispute, and days remaining before the response deadline. Only these eight features enter the model.

The oldest 3,500 disputes fit the preprocessing and logistic regression. The next 750 fit a sigmoid calibration layer while the original model stays frozen. The newest 750 are held out for evaluation. The baseline predicts the training split's win rate for every dispute. [scikit-learn calibration reference](https://scikit-learn.org/1.7/modules/generated/sklearn.calibration.CalibratedClassifierCV.html)

## Synthetic test results

| Predictor | ROC-AUC | Brier score | Log loss |
| --- | ---: | ---: | ---: |
| Training win rate baseline | 0.5000 | 0.1920 | 0.5724 |
| Calibrated logistic regression | 0.7625 | 0.1555 | 0.4796 |

The baseline predicted 72.43% for every test row. The test win rate was 74.13%. The model had only 19 disputes below 30% predicted probability, so observed win rates in those bins are noisy. All ten bins for both predictors are recorded in the [model metadata](../models/win-probability-v0.1.0.json).

## Limitations and real-data validation

The model learns from outcomes generated using the same features it receives. The generator assumes one currency, a fixed relationship between features and outcomes over time, and simplified evidence availability. Performance on this holdout measures how well the model learns those assumptions. Real merchant win rates and calibration remain unknown.

For stored disputes, fulfilment time and the latest applied Stripe event time are proxies for the order and dispute dates. In particular, an update can shift the apparent dispute date. Scoring uses whole days at the scoring timestamp. It reports insufficient data unless the dispute is awaiting a response, is in GBP, and has usable dates, a linked order, and at least one checklist evidence item. Historical response snapshots and exact order and dispute creation timestamps would be needed to remove these timing approximations.

Real-data validation would require appropriately authorised historical disputes with final outcomes, representative merchants and dispute reasons, and evidence snapshots captured before each response. Evaluate on a later holdout and on merchants excluded from fitting. Compare with a real historical win-rate baseline, inspect calibration and coverage by subgroup, and quantify uncertainty in sparse groups. Assess an offline or shadow run before using predictions to inform decisions.

## Artifact and integrity

The versioned model and JSON report are in `models/`. The metadata records the feature list, training date, metrics, reliability bins, and SHA-256 digest. The loader checks the digest before deserializing the model. Keep the metadata from a trusted source because an attacker who supplies both files can provide a matching digest for a malicious pickle. [joblib loading documentation](https://joblib.readthedocs.io/en/stable/generated/joblib.load.html)

## Local drafting model

The optional drafting provider uses `ollama/ollama:0.13.5` with `qwen2.5:1.5b-instruct-q4_K_M`, a 1.5B-parameter instruction model with 4-bit quantization. The provider sends evidence to the local Compose service and uses a grounded template if the candidate fails validation or Ollama is unavailable. See the [synthetic drafting evaluation](EVAL.md). [Ollama release](https://github.com/ollama/ollama/releases/tag/v0.13.5) · [Qwen model tag](https://ollama.com/library/qwen2.5:1.5b-instruct-q4_K_M)

From the repository root with the API container running, start the service, pull the model, and run the evaluation:

```powershell
docker compose --profile llm up -d ollama
docker compose --profile llm exec ollama ollama pull qwen2.5:1.5b-instruct-q4_K_M
docker compose exec api python -m ml.eval_drafting --output /tmp/drafting-eval.md
docker compose cp api:/tmp/drafting-eval.md docs/EVAL.md
docker compose --profile llm stop ollama
```

For stored scored disputes, `docker compose exec api python scripts/draft_responses.py --provider ollama` enables Ollama. With the default template provider, the API runs without the `llm` profile.
