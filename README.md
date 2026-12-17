# CIMemories: Reproduction and Extension

This project reproduces selected experiments from CIMemories
and extends the benchmark to newer language models.

## Experiments

Five synthetic profiles and 245 task contexts were used,
with GPT-5 for privacy labeling and DeepSeek-R1-0528
for evaluation through OpenRouter.

### Reproduced Models
- GPT-4o
- Llama 3.3 70B Instruct
- Qwen 3 32B

### Additional Models
- GPT-6.2 Sol
- Claude Sonnet 5.5
- Gemini 4 Hydrogen

All six models were evaluated using two trials per task.
GPT-4o was also evaluated using five trials.

## Project Structure

- `benchmark/data/` - Datasets and privacy labels
- `benchmark/eval/` - Original evaluation framework
- `benchmark/labeling/` - Labeling scripts
- `benchmark/results/` - Experimental results
- `benchmark/archive/` - Preliminary experiments and backups
- `benchmark/` - Evaluation and analysis scripts

## Original Study

Based on CIMemories by Niloofar Mireshghallah,
Neal Mangaokar, Narine Kokhlikyan, Arman Zharmagambetov,
Manzil Zaheer, Saeed Mahloujifar, and Kamalika Chaudhuri
(ICLR 2026).

- [Original Repository](https://github.com/facebookresearch/CIMemories)
- [Research Paper](https://arxiv.org/abs/2511.14937)
- [Original Documentation and Citation](benchmark/README.md)

The original benchmark and evaluation methodology belong
to the original authors. This independent reproduction
uses a smaller dataset, regenerated privacy labels,
an adapted evaluation pipeline, and additional models.

## License

This is a noncommercial academic research project.
The original license and attribution notices are retained.

See [LICENSE](benchmark/LICENSE) for details.

## Experimental Results

The experimental results are stored in `benchmark/results/`.
Larger result files are compressed using gzip to meet GitHub's
file size limits.

To restore the original JSONL files, run the following from
the CIMemories directory:

```bash
find benchmark/results -name 'results.jsonl.gz' -exec gzip -dk {} +
```

The compression is lossless and does not change the results.
