# Validation fixture: not dataset content

`release/` here is the worked example of the dataset format in [`../../docs/dataset-format.md`](../../docs/dataset-format.md).

- Every speaker, reviewer and session code is invented.
- Every transcript and translation is a placeholder, not something anyone said.
- The audio files the tracks name do not exist here. Audio is never committed.

It exists so the tests in `tests/schema/` have a complete, valid release to check, and so a reader can see every
field in place. Do not read it as a sample of the Parley dataset, and do not copy its records into a release.
