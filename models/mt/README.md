# English–Spanish translation models

Bootstrap text translation models trained by [`training/mt`](../../training/mt/README.md) on the
United Nations Parallel Corpus v1.0 (acknowledging the United Nations as the source of the
information) and Europarl v7, with post-training 8-bit and 4-bit quantized checkpoints evaluated
through the same pipeline. No outside model output was used to make, clean or calibrate any data.

- Model cards: [`baseline-en-es.md`](baseline-en-es.md) (`en → es`) and
  [`baseline-es-en.md`](baseline-es-en.md) (`es → en`)
- Weights licence: [CC-BY 4.0](../../LICENSES/CC-BY-4.0.txt); training and evaluation code:
  [Apache-2.0](../../LICENSE)

## Full-precision baselines

Produced on an AWS `g5.xlarge` (`NVIDIA A10G`, `bf16`, 4-thread CPU latency measurement) at commit
`0bb2a14f676351151487968d00d4d3f2b2f35dd1` (`torch 2.16.0+cu132`, `tokenizers 0.23.3`,
`sacrebleu 2.6.0`):

```sh
python -m training.mt all --config training/mt/configs/baseline-en-es.yml
python -m training.mt all --config training/mt/configs/baseline-es-en.yml
python -m training.mt baseline --run-dir training/mt/.work/baseline-en-es \
    --run-dir training/mt/.work/baseline-es-en
```

| Run | Direction | Parameters | Steps | chrF | BLEU | CPU median | GPU hours | Test set |
|---|---|---:|---:|---:|---:|---:|---:|---|
| baseline-en-es | en → es | 19,382,784 | 60,000 | 75.68 | 56.67 | 346.2 ms | 1.718 | UN Parallel Corpus v1.0 test set |
| baseline-es-en | es → en | 19,382,784 | 60,000 | 76.75 | 55.89 | 332.4 ms | 1.7262 | UN Parallel Corpus v1.0 test set |

## Post-training quantization (8-bit and 4-bit)

Every 2-D weight tensor (including the tied embedding/output matrix, stored once in both `float32`
and quantized checkpoints) is quantized by symmetric round-to-nearest with no calibration data:

- **`int8`**: signed 8-bit integers with one symmetric `float32` scale per row (`group_size: null`).
- **`int4-g128`**: signed 4-bit integers packed two to a byte with one symmetric `float32` scale per
  group of **128** consecutive weights within a row (`--group-size 128`, the default).

Biases and LayerNorm vectors stay `float32`. Inference dequantizes weights to `float32` on load, so
CPU median latency reflects `float32` execution rather than integer kernels.

Produced and evaluated on an AWS `g5.xlarge` (`NVIDIA A10G`, 4-thread CPU latency on 400 sentences,
greedy decoding on all 4,000 pairs of `un-test`) at commit
`d30bde4324d96b330fc789adfaaa3e733eec1e53`:

```sh
for R in training/mt/.work/baseline-en-es training/mt/.work/baseline-es-en; do
    python -m training.mt quantize --checkpoint "$R/best.pt" --bits 8
    python -m training.mt quantize --checkpoint "$R/best.pt" --bits 4
    python -m training.mt evaluate --checkpoint "$R/best.int8.pt"
    python -m training.mt evaluate --checkpoint "$R/best.int4-g128.pt"
done
python -m training.mt results --run-dir training/mt/.work/baseline-en-es \
    --run-dir training/mt/.work/baseline-es-en
```

| Run | Direction | Precision | Checkpoint | Size (bytes) | chrF | BLEU | Δ chrF | Δ BLEU | CPU median |
|---|---|---|---|---:|---:|---:|---:|---:|---:|
| baseline-en-es | en → es | float32 | best.pt | 77,631,725 | 75.68 | 56.67 | — | — | 346.2 ms |
| baseline-en-es | en → es | int8 | best.int8.pt | 19,946,187 | 75.67 | 56.65 | -0.01 | -0.02 | 346.6 ms |
| baseline-en-es | en → es | int4-g128 | best.int4-g128.pt | 10,619,923 | 74.91 | 55.58 | -0.77 | -1.09 | 353.3 ms |
| baseline-es-en | es → en | float32 | best.pt | 77,631,725 | 76.75 | 55.89 | — | — | 332.4 ms |
| baseline-es-en | es → en | int8 | best.int8.pt | 19,946,187 | 76.72 | 55.87 | -0.03 | -0.02 | 309.4 ms |
| baseline-es-en | es → en | int4-g128 | best.int4-g128.pt | 10,619,923 | 76.04 | 54.82 | -0.71 | -1.07 | 303.3 ms |

### Checkpoint digests (`sha256`)

| Run | Checkpoint | SHA-256 |
|---|---|---|
| `baseline-en-es` | `best.pt` | `77fa6036ecb4c67d3351b518c9cead04b471761ace77a4de093e2aeb96f754d6` |
| `baseline-en-es` | `best.int8.pt` | `6d46287738c54c2f8c9003bf7eea1f5e0579f06dcba1faf0b05272720cd193c4` |
| `baseline-en-es` | `best.int4-g128.pt` | `7d2642c000606708e321d3e4facd1aa14289b1a3a42b063779df693695ac7e11` |
| `baseline-es-en` | `best.pt` | `2448bffdef372a8294a8328b2b9aafde6bdf42157af0d8a06b5f2d75c5e98f10` |
| `baseline-es-en` | `best.int8.pt` | `c250beacf37b4b9003e2d2fefb7eb259ea1238aec8c5eace0666545d93a70c7d` |
| `baseline-es-en` | `best.int4-g128.pt` | `f359834a77ad68ac3b3ae9ec2c798220e936f95e9751c14e89bb20eb329c20fc` |
