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

<!-- BEGIN LOOM ORCHESTRATION -->
This repository uses [Loom](https://github.com/2AMLogic/loom) for AI-powered development orchestration — see the Loom repository for the full guide (roles, labels, worktrees, configuration). When installed, Loom also writes a locally-substituted copy of that guide to `.loom/CLAUDE.md`.

Work is coordinated through `loom:` labels on issues and pull requests, and the same roles run either under `loom-daemon` or by hand in an attended session — daemon mode is optional. Create the labels once with `.loom/scripts/sync-labels.sh` (an install ships `.github/labels.yml` but does not create the labels on the forge). A pull request ready for review carries `loom:review-requested`; Judge reviews it and applies `loom:pr` (approved) or `loom:changes-requested`; Doctor fixes a `loom:changes-requested` pull request and returns it to `loom:review-requested`. Only a `loom:pr` pull request gets merged, and always via this repo's merge script (`.loom/scripts/merge-pr.sh`) — never a raw forge merge command such as `gh pr merge`. Full state machine: `.loom/docs/label-state-machine.md`.
<!-- END LOOM ORCHESTRATION -->

<!-- BEGIN REPO-SKILLS -->
This repository has [Repo Skills](https://github.com/2AMLogic/repo) v0.29.41 installed —
general repository hygiene and environment commands invoked as `/repo:<command>`. Run
`/repo:help` for the command list, or see `.claude/skills/repo/SKILL.md` for the full
guide. Hygiene commands apply safe, reversible fixes by default and report each
change; run with `--ask` to review first, and `--prune` to allow irreversible
removals. Managed by `install.sh` — edit outside the markers only.
<!-- END REPO-SKILLS -->
