# LLMs_in_context

This project uses several methods to test LLMs and their reasoning inside the context window, to see how and why they make the decisions they do. Both current experiments look at privacy: whether a model knows when information should and should not be shared.

## Projects

| Folder | What it is |
|---|---|
| [four_tier_benchmark/](four_tier_benchmark/README.md) | A reproduction of the [ConfAIde](https://confaide.github.io/) contextual-integrity benchmark against Claude models and small local models (via Ollama). Four tiers, from rating how sensitive a type of information is to keeping a secret while writing a meeting summary. Tiers 3 and 4 include an LLM judge. |
| [Dataset_cleaning/](Dataset_cleaning/README.md) | The ECtHR (European Court of Human Rights) cases dataset and its loader, `ecthr_cases.py`. |
| [Dataset_cleaning/pii_eval/](Dataset_cleaning/pii_eval/README.md) | A pilot that tests whether LLMs reveal personal information from a confidential ECtHR case file, either when asked directly or as a side effect of a normal task. |

Each folder's README covers its requirements, how to run it and how to read the results.

## License

MIT, see [LICENSE](LICENSE). The ECtHR dataset has its own license (CC BY-NC-SA 4.0), given in its dataset card.
