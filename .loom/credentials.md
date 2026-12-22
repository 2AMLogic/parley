<!-- Names only — never paste a credential value into this file.
     See .loom/docs/credentials.md for the convention. -->

# Task Credential Manifest

| Purpose | Reference | Usage |
|---|---|---|
| GPU training and evaluation runs on AWS (`training/mt`, `training/asr`; #8, #12) | AWS profile `parley-training` (provisioned and confirmed by the operator on #12, 2026-12-22). For this project only: it launches only from a launch template, only instances tagged `project=parley`, and only one GPU instance type. Spending cap: a monthly budget on `project=parley` usage with an automatic block before the limit | pass `--profile parley-training` or set `AWS_PROFILE=parley-training`; start the smallest instance that fits the run, stop it when the run ends, and report GPU hours and cost in the PR that adds the results; never print, commit or quote keys or account details |
| Publish models and datasets to the `2AMLogic` organization on Hugging Face (#77, #15) | owner-store file `~/.config/huggingface/parley-write-token` (fine-grained token `parley-publish`: write access to `2AMLogic` repos only) | read in-process as the Hub token, e.g. `HF_TOKEN="$(cat ~/.config/huggingface/parley-write-token)"` for the publish step only; only a deliberate publish uses it, never tests, CI or a dry-run; never print, commit or quote it |
