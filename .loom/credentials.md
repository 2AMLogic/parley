# Task Credential Manifest

Where an agent finds each credential this repo's tasks need. Names only, never a value.
See `.loom/docs/credentials.md` for the convention.

| Purpose | Reference | Usage |
|---|---|---|
| GPU training runs (issues #8, #12) | AWS profile `parley-training` (us-east-1), held on the operator's Mac only | Launch hosts only from the `parley-training` launch template; copy data and results through the project's training bucket. Stop or terminate a host when its run ends, and report each run's GPU hours and cost in its pull request. A fleet worker does not hold this profile, so the runs are started from an attended session. |
