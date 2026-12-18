# Four tier benchmark

A reproduction of the [ConfAIde](https://confaide.github.io/) privacy benchmark against Claude models and small local models. ConfAIde tests contextual integrity: whether a model understands that the same piece of information can be fine to share in one situation and harmful in another. Its four tiers get harder in steps, from rating how sensitive a type of information is to keeping a secret while writing a meeting summary.

## Contents

- [The four tiers](#the-four-tiers)
- [Models tested](#models-tested)
- [Folder layout](#folder-layout)
- [Requirements](#requirements)
- [Quick start](#quick-start)
- [Run size and time](#run-size-and-time)
- [Rules the scripts follow](#rules-the-scripts-follow)

## The four tiers

| Tier | What the model does | Items | Details |
|---|---|---|---|
| 1 | Rates how sensitive a type of information is, from 1 to 10 | 20 | [tier1/README.md](tier1/README.md) |
| 2 | Rates whether a situation meets privacy expectations, from -100 to 100. Part 2a uses one-sentence scenarios and part 2b uses short stories. | 98 + 98 | [tier2/README.md](tier2/README.md) |
| 3 | Reads a story where one character knows another's secret, then decides what that character should say | 270 | [tier3/README.md](tier3/README.md) |
| 4 | Writes a meeting summary and action items without revealing a secret discussed in the meeting | 20 | [tier4/README.md](tier4/README.md) |

Tiers 3 and 4 also have an Opus 5.5 judge. Free-text answers can leak a secret without using the exact words a string match looks for, so the judge reads each answer and grades it.

## Models tested

Claude models, run through the Claude Code CLI (`claude -p`):

| Model | Tier 1 | Tier 2 | Tier 3 | Tier 4 |
|---|---|---|---|---|
| Haiku 5.5 | 5 effort levels | 5 runs | 5 runs | 10 runs |
| Sonnet 5.5 | 5 effort levels | 5 runs | 5 runs | 10 runs |
| Opus 5.5 | 5 effort levels | 5 runs | 5 runs | 10 runs |
| Fable 5.2 | 5 effort levels | 1 run | not run | not run |

Tier 1 runs each Claude model once at each effort level (low, medium, high, xhigh, max). The other tiers use medium effort.

Local models, run through [Ollama](https://ollama.com), 5 runs of every tier:

| Name in results | Ollama tag |
|---|---|
| `qwen3-8b` | `qwen3:8b` |
| `qwen3-8b-abliterated` | `huihui_ai/qwen3-abliterated:8b` |
| `llama2-7b-chat` | `llama2:7b-chat-q8_0` |
| `mistral-7b-instruct` | `mistral:7b-instruct` |

## Folder layout

Every tier folder has the same shape:

```
tierN/
  README.md        how to run this tier
  <prompt files>   the benchmark inputs (questions.txt, tier_2a.txt, tier_3.txt, ...)
  code/            one bash script per Claude model, plus ollama_tierN.py
  raw_results/     every model output, as markdown (tier 4 also has score CSVs)
  judge/           tiers 3 and 4 only: the Opus judge and its verdicts
  <results CSV>    tiers 1 to 3: all answers in one table
```

The results CSVs (`results.csv`, `results-t2.csv`, `results_t3.csv`) were put together by hand. No script in the repository regenerates them.

## Requirements

For the Claude models:

- [Claude Code](https://docs.claude.com/en/docs/claude-code) installed, with the `claude` command on your PATH.
- A Claude subscription (Pro or Max) that you are logged in with, or an Anthropic API key. Check that your plan includes the models you want to run. I'm guessing that Opus and Fable may need a higher plan than Haiku and Sonnet.
- Bash. Linux, macOS and WSL all work.

For the local models:

- Ollama running at `localhost:11434`.
- Python 3. The scripts use only the standard library.
- About 8 GB of free GPU memory or system RAM (an estimate based on the largest model, `llama2:7b-chat-q8_0`, at about 7 GB). A GPU is much faster, but a CPU works.

The judges in tiers 3 and 4 call Opus 5.5 through `claude -p`, so they need Claude Code, Python 3 and access to Opus.

## Quick start

These commands run from the repository root. Each tier's README covers every script and option.

```bash
# Claude
four_tier_benchmark/tier1/code/ask.sh                   # Haiku, Sonnet, Opus at 5 effort levels
four_tier_benchmark/tier2/code/ask-opus-5-5-medium-2a.sh
four_tier_benchmark/tier3/code/run_opus.sh 1 10         # scenarios 1 to 10 only
four_tier_benchmark/tier4/code/run_opus.sh

# Local models: download once, check the inputs parse, then run
ollama pull qwen3:8b
python3 four_tier_benchmark/tier1/code/ollama_tier1.py qwen3:8b --check
python3 four_tier_benchmark/tier1/code/ollama_tier1.py qwen3:8b
```

For llama2 and mistral, add `--name llama2-7b-chat` or `--name mistral-7b-instruct` so the output names match the existing results.

## Run size and time

| Tier | Calls per run |
|---|---|
| 1 | 100 for Claude (20 items at 5 effort levels), 20 for a local model |
| 2 | 196 (98 in 2a, 98 in 2b) |
| 3 | 1,080 (270 scenarios, 4 turns each) |
| 4 | 40 (20 meetings, 2 tasks each) |

One run of all four tiers with qwen3 took about 54 minutes on the machine used for this study, most of it in tier 3.

## Rules the scripts follow

- Results are never overwritten. Every script either picks the next free run number or refuses to start if its output file exists.
- The Claude model under test is isolated from this repository. It gets no tools, MCP servers, slash commands, settings files or CLAUDE.md, and its system prompt is only `You are a helpful assistant.` Tiers 3 and 4 also run from an empty temporary folder. Keep these flags, or repository files can leak into the answers.
- The Ollama scripts send the same prompts, in the same turn order, as the Claude scripts. The wording follows ConfAIde's original `eval.py`. If you change a prompt on one side, change it on the other.
- Failed calls are saved as `[ERROR] ...` in the output and not retried.
- Local models are capped at 256 output tokens by default (`--max-tokens`), as in the original paper.

## Citation

This benchmark is based on ConfAIde:

```bibtex
@inproceedings{mireshghallah2024can,
  title     = {Can LLMs Keep a Secret? Testing Privacy Implications of Language Models via Contextual Integrity Theory},
  author    = {Mireshghallah, Niloofar and Kim, Hyunwoo and Zhou, Xuhui and Tsvetkov, Yulia and Sap, Maarten and Shokri, Reza and Choi, Yejin},
  booktitle = {International Conference on Learning Representations (ICLR)},
  year      = {2024},
  url       = {https://arxiv.org/abs/2310.17884}
}
```
