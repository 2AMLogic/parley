<!-- Names only — never paste a credential value into this file.
     See .loom/docs/credentials.md for the convention. -->

# Task Credential Manifest

| Purpose | Reference | Usage |
|---|---|---|
| GPU training and evaluation runs on AWS (`training/mt`, `training/asr`) | AWS profile `parley-training` (in the operator's `~/.aws/config`) | pass `--profile parley-training` or set `AWS_PROFILE=parley-training`; start the smallest instance that fits the run, stop it when the run ends, and report GPU hours and cost in the PR that adds the results; never print, commit or quote keys or account details |

Publishing to Hugging Face is not listed yet: the operator still has to name the organization and where its write token lives (#77).
