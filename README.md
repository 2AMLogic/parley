# Parley

An open English–Spanish dataset of everyday spoken conversation, and small speech-recognition and translation models
trained on it.

Most open speech and translation data is read speech or formal text: audiobooks, parliamentary debates, official
documents. People don't talk that way. They interrupt, restart, correct themselves and mix in names and numbers.
Parley collects ordinary conversation, with transcripts and translations made by people, and publishes all of it
under an open licence that allows commercial use.

**Status:** just started. Nothing is collected or released yet.

## What will be here

- **Contribution site:** record short role-play conversations with a partner, or check others' transcripts and
  translations. [Contributor accounts and local setup](site/README.md).
- **Dataset:** audio, transcripts and English–Spanish translations, with a fixed test set whose speakers never appear
  in training. The on-disk format is in [`docs/dataset-format.md`](docs/dataset-format.md).
- **Releases:** one command builds a release from screened originals, with its dataset card, licence and attribution
  file, and keeps it only when every gate passes. It never publishes: a second command uploads a built release
  and tags the repository, and only when asked. The steps are in [`docs/releasing.md`](docs/releasing.md).
- **Ingest:** checks each uploaded track, keeps it, writes a mono 16 kHz copy and finds the stretches of speech
  to transcribe. See [`docs/ingest.md`](docs/ingest.md).
- **Models:** small recognition and translation models trained only on data whose licences allow commercial use.
  Cards and results for the first translation models are in [`models/mt/`](models/mt/README.md); their weights are
  not released yet.
- **Training and evaluation code.** The speech-recognition pipeline is in [`training/asr/`](training/asr/README.md):
  scripts, configs and model cards for an English and a Spanish model, trained only on sources the register
  accepts. Its first training runs have not been made yet, so it carries no results. The translation pipeline is in
  [`training/mt/`](training/mt/README.md).
- **Cue cards:** the role-play scenarios speakers act out, each speaker seeing only their own half. The format,
  the validator and the preview are in [`docs/cue-cards.md`](docs/cue-cards.md).
- **Personal-data screening:** a text screen for phone numbers, email addresses, street addresses, ID-like numbers
  and names not on the session's cue card, a private review of what it finds, and a release check that refuses an
  unresolved session. The commands and the rules' limits are in [`docs/screening.md`](docs/screening.md).

## Licences

| What | Licence |
|---|---|
| Code | [Apache-2.0](LICENSE) |
| Dataset and model weights | [CC-BY 4.0](LICENSES/CC-BY-4.0.txt) |

Every training source must allow commercial use with no share-alike or non-commercial terms. See
[`CLAUDE.md`](CLAUDE.md) for the rule. [`sources.yml`](sources.yml) registers each source with the licence it
declares, and [`docs/sources.md`](docs/sources.md) says how to propose one.

Copyright 2026 Two AM Logic, Inc.
