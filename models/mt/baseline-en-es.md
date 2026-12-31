---
license: cc-by-4.0
parley-dataset: none
parley-sources:
  - un-parallel-corpus
  - europarl
---

# Model card: baseline-en-es

## Summary

A small text translation model for en → es, trained only on sources the Parley licence rule accepts. It is a bootstrap model: no Parley conversation pairs went into it.

## Model details

- **Direction:** en → es
- **Architecture:** pre-norm transformer, 6 encoder + decoder layers, d_model 256, 8 heads, d_ff 1024, shared byte-level BPE vocabulary of 32000 tokens
- **Parameters:** 19,382,784
- **Checkpoint:** `best.pt`, step 59000, sha256 `77fa6036ecb4c67d3351b518c9cead04b471761ace77a4de093e2aeb96f754d6`
- **Weights licence:** CC-BY 4.0 (LICENSES/CC-BY-4.0.txt); training code Apache-2.0 (LICENSE)
- **Training seed:** 1234

## Training data

- **UN Parallel Corpus**, version 1.0: custom-terms. <https://conferences.unite.un.org/UNCorpus>
  - The United Nations is the source of the information in the United Nations Parallel Corpus and is acknowledged here as that source, as its disclaimer asks.
- **Europarl**, version v7 (released 15 May 2012): none-declared. <https://www.statmt.org/europarl/>
- **Pairs after cleaning:** train 2,000,000, dev 28,868, test 24,259.
- **Dropped while cleaning:** duplicate 4,080,554, long 39,187, misaligned 5,093, ratio 111,028, short 25,086.
- **Digests of the split files:** `dev.tsv` 83ac707c7d6a; `test.tsv` 44d4f8a0842c; `train.tsv` cada15c6c934

## Training run

- **Steps:** 60,000 on 430,730,495 target tokens
- **Device:** NVIDIA A10G in bf16
- **Time:** 6184.7 s (1.718 GPU hours)
- **Best dev cross-entropy:** 1.0429
- **Code:** commit `0bb2a14f676351151487968d00d4d3f2b2f35dd1`, torch 2.16.0+cu132, tokenizers 0.23.3, sacrebleu 2.6.0

## Evaluation

- **Test set:** UN Parallel Corpus v1.0 test set (4000 pairs).
- **chrF:** 75.68 (`nrefs:1|case:mixed|eff:yes|nc:6|nw:0|space:no|version:2.6.0`)
- **BLEU:** 56.67 (`nrefs:1|case:mixed|eff:no|tok:13a|smooth:exp|version:2.6.0`)
- **Decoding:** greedy.
- **CPU latency, one sentence at a time** (4 threads, 400 sentences): median 346.2 ms, 95th percentile 827.7 ms.

## Known limits

- The training text is formal, United Nations documents and European Parliament debates, never conversation.
- The held-out splits share their style with the training documents, so scores there overstate quality on new domains.
- Decoding is greedy, with no beam search.
- The test set is formal text like the training corpora; conversation is not measured.
- No Parley conversation pairs were used: the model has not been fine-tuned on them.

## How to reproduce

From the repository root, with the `mt` dependency group installed 
(`python -m pip install --group mt .`):

    python -m training.mt all --config training/mt/configs/baseline-en-es.yml
    python -m training.mt evaluate --checkpoint training/mt/.work/baseline-en-es/best.pt

## Licence and attribution

- Weights: CC-BY 4.0 (LICENSES/CC-BY-4.0.txt). Code: Apache-2.0 (LICENSE).
- No output of an outside model was used to make or clean any data (CLAUDE.md rule 3).
- UN Parallel Corpus: The following disclaimer, an integral part of the United Nations Parallel Corpus, shall be respected with regard to the Corpus (no other restrictions apply): [...] When using the United Nations Corpus, the user must acknowledge the United Nations as the source of the information.
  - Citation: Ziemski, Junczys-Dowmunt and Pouliquen (2016), The United Nations Parallel Corpus, LREC'16.
- Europarl: Terms of Use: We are not aware of any copyright restrictions of the material. Please cite the paper, if you use this corpus in your work.
  - Citation: Koehn (2005), Europarl: A Parallel Corpus for Statistical Machine Translation, MT Summit 2005.
