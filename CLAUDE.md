# Working in this repo

Parley is a **public** repository: an open English–Spanish conversational speech dataset, the site that collects it,
and models trained on it. Everything committed here is published the moment it is pushed, and may be cached or
indexed even if later deleted.

## Hard rules

1. **Nothing from private repos.** Do not copy, quote, summarize or link content from any private Two AM Logic
   repository. Parley is about data and models only: no hardware or product plans, and no patents or filings.
2. **Training data must pass the licence rule.** Accept only sources whose data and weights are Apache-2.0, MIT, BSD,
   CC-BY 4.0 or CC0, declared by the source itself, for the whole chain. Non-commercial, share-alike, custom,
   gated or undeclared sources fail. Also accepted by the operator on 2026-12-21: the **UN Parallel Corpus v1.0**
   (credit the United Nations as the source) and **Europarl**. Not accepted: **ParaCrawl**. Ask the operator before
   adding any other source.
3. **No third-party model output in the data.** Transcripts, translations and labels come from people or from
   Parley's own models. Never use Whisper, NLLB, SeamlessM4T, Google Translate, DeepL, chat assistants or any other
   outside model to make or clean data: their terms or training data can disqualify the set.
4. **No personal data in git.** Audio, contributor names, emails, signed terms and payment records never enter this
   repo. Files use speaker codes (`S0001`). Role-play conversations use invented names, numbers and addresses; drop
   any recording that contains real ones.
5. **Contributor terms are not drafted here.** The legal terms for contributors come from the operator. Code may
   link to them; do not write or change their wording in this repo.

## Licences

Code is Apache-2.0 (`LICENSE`). Data and model weights are CC-BY 4.0 (`LICENSES/CC-BY-4.0.txt`). Keep a source's own
notice with anything third-party.
