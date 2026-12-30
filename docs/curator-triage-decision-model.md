# Experiment: decision model for curator triage

## Goal

Find out whether an open "System One" decision model can replace the prompted LLM call in curator triage. This is an offline test. Don't change production triage until the user has seen the results.

These models follow TypeSafe's Jev. You send a `state` (text or JSON) and typed questions, and get back a probability for each option in one pass, with no generated text. They work without training. The question types are `choice`, `noul` (yes/no) and `score` (ordered levels).

## How triage works today

- `_triage_batch` in `src/alfred/agents/curator/agent.py` sends 8 items per call to `local-triage` (`qwen3.5:9b`) with the user profile, topic list and prompt `curator.triage`.
- Each item gets a `topic_id`, a `relevance` of 0-5 and a `rationale`. The digest pipeline uses only the first two.
- Code then multiplies relevance by topic weight and source quality weight, drops items under 3.0, caps each source at 3 and keeps the top 12.

Reasons to try this:

- Current scores don't filter much. In the last three large runs, 106 of 150, 106 of 146 and 75 of 113 items passed the threshold.
- Output always fits the schema, so missing or malformed batch decisions go away.

## Models to test

The box has one 24 GB RTX 4090, shared with Ollama and Whisper.

| Model | Size | License |
|---|---|---|
| `perplexity-ai/pplx-decider-flash-v1.3` | 4B, about 8.5 GB | Apache-2.0 |
| `StrandsAgents/strands-decider-E2B-gemma4-v2-2611` | 2.3B effective, 10.3 GB | Apache-2.0 |

Start with the Perplexity model. Its card says the repo is private, but on 2026-12-30 Hugging Face listed it as public and ungated.

Skip the larger Strands models: the E4B card asks for a 40 GB GPU.

Setup notes:

- For this test, run the models directly in Python, outside `llm-gateway`.
- `strands-decider serve` is shown on port 8000, which Whisper already uses. Pick another port if you use it.
- The Perplexity model runs Python code from its repo. Pin the revision and read the code before running it.

## Mapping triage to questions

Send one item per request. The state is the item as `_render_item_for_triage` builds it, plus the user profile. Ask:

- `topic`: a `choice` over the topic IDs plus `none`, with each topic's description as its criteria.
- `relevance`: a `score` with six levels, 0-5, worded from the rubric in the current `curator.triage` prompt. The result is an expected level on the same 0-5 scale, so the existing weighting still works.
- `keep`: a `noul` asking whether the item belongs in this user's reading list. Test it as an alternative way to rank.

## Labels

Phoenix (`http://localhost:6006`, project `alfred`) has 2,570 `curator.triage` spans from 2026-05-17 to 2026-12-14. The recent child `ChatCompletion` span I opened has the full item text. I didn't check older ones. The stored scores came from an LLM on an older setup, so they are neither correct answers nor a baseline.

Ask the user to mark items `keep`, `maybe` or `skip`, plus a topic, with the old scores hidden:

- Test set: every item from the 2026-11-30, 12-07 and 12-14 runs, about 176 items. The main metric needs complete runs.
- Tuning set: about 40 items from earlier runs. Use these for question wording and thresholds, never the test set.

## How to judge it

Compare each model with current production triage, rerun on the same items.

- Main metric: of the items marked `keep`, how many land in the top 12 per run after the existing weights and source cap.
- Also report topic accuracy, how often high-confidence answers are wrong, runtime per 150 items and peak VRAM.
- The test set is small, so report confidence intervals. If the result is too close to call, say so.

Don't assume a win. In one study (https://arxiv.org/abs/2609.24574), a commercial decision model trailed the best LLM on 14 of 15 text classification tasks, by a median of 11.6 macro-F1 points. That compared it with the best of 19 LLMs, not a local 9B. The authors got good results by sending low-confidence items to an LLM, so test that too if the plain version falls short.

## Deliverables

1. An export script and the labelling file. Stop there and ask the user to label it.
2. After labelling: an evaluation script, short results and a recommendation. If it's a switch, say how the model would be served.

Keep exported items and labels out of git. Put new ML dependencies in an optional group.
