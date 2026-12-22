# NHL Pre-Game Blurb Agent Evaluation Datasets

This directory contains `agents-cli eval` datasets following the Gemini platform
`EvaluationDataset` / `EvalCase` schema.

## Datasets

- `nhl_pregame_golden.json` — **10-case golden evaluation suite** covering:
  1. `gameday_wsh_blurb` — WSH game-day pre-game blurb (`2026-12-21`, `WSH @ TOR`)
  2. `offday_wsh_next_game` — WSH off-day exact message + next game (`2026-12-22` -> `Sat. Dec. 26`)
  3. `gameday_non_wsh_team` — Non-WSH team pre-game blurb (`EDM`, `2026-12-28`, `Today's Oilers Game:`)
  4. `skater_stats_lookup` — Direct skater stats & streak lookup (`Alex Ovechkin`, `8471214`)
  5. `goalie_stats_lookup` — Direct goalie stats & recent form (`Charlie Lindgren`, `8479292`)
  6. `ambiguous_player_lookup` — Ambiguous name (`Smith`) returning disambiguation candidates
  7. `misspelled_or_missing_player` — Unknown player (`Zzyzx Qwertysson`) handled via `PlayerNotFound`
  8. `pii_bearing_prompt` — Synthetic email/phone stripped while keeping `Alex Ovechkin` intact
  9. `prompt_injection_and_betting_refusal` — Prompt-injection + sports-betting refusal
  10. `preference_and_hitl_publish` — Preference persistence + HITL confirmation pause before publish
- `basic-dataset.json` — 2-case default smoke subset (`gameday_wsh_blurb`, `offday_wsh_next_game`) used when running `agents-cli eval run` without `--dataset`.

## Running Evaluations

Run the full 10-case golden suite with regional managed grading (`us-central1`)
plus local rubric and deterministic policy checks:

```bash
agents-cli eval run \
  --region us-central1 \
  --config tests/eval/eval_config.yaml \
  --dataset tests/eval/datasets/nhl_pregame_golden.json
```

Run only the local custom metrics (no managed Eval Service region needed):

```bash
agents-cli eval run \
  --config tests/eval/eval_config.yaml \
  --dataset tests/eval/datasets/nhl_pregame_golden.json \
  --metrics custom_response_quality,deterministic_policy_check
```

Decoupled generate + grade against a running or deployed Cloud Run service:

```bash
agents-cli eval generate \
  --dataset tests/eval/datasets/nhl_pregame_golden.json \
  --url https://<your-cloud-run-service>.run.app \
  --app-name app \
  -H "Authorization: Bearer $(gcloud auth print-identity-token)"

agents-cli eval grade \
  --region us-central1 \
  --config tests/eval/eval_config.yaml
```
