# The test set

The test set is the part of the dataset that measures a model. A model must never train on it, and its transcripts and
translations must not be the model's own output, or a score on it only says how well the model agrees with itself.
Three rules keep it honest, and each one is enforced rather than trusted:

- **Its speakers are held out.** Nothing a test speaker recorded is in `train` or `dev`.
- **Its texts are written by people, from scratch.** No model draft is shown to the reviewer or carried into the text.
- **A second person checks every text**, someone who wrote none of it.

A published release version keeps one fixed test set. Any change to it, including a withdrawal, is a new version.

The records are in the [dataset format](dataset-format.md). The review workspace and its settings are in
[`site/README.md`](../site/README.md). The release check is the dataset check, `schema/check.py`.

## Reserving test and dev speakers

A speaker's `split` is drawn once, when they first sign up, and never changes. Two of the contributor Worker's variables
set the draw: `TEST_SHARE` is the share of new speakers reserved for `test`, and `DEV_SHARE` the share reserved for
`dev`, the held-out speakers a model is tuned against. Everyone else is `train`. One random number decides between the
three, so the chance of `test` is `TEST_SHARE` whatever `DEV_SHARE` is. The draw is made by the insert that creates the
speaker's record, so a later sign-up by the same person changes nothing, whatever the shares are by then.

Set both before sign-up opens. A speaker who has already signed up cannot be moved into `dev` or `test` by changing a
share. Like `SECOND_PASS_RATE`, each is written as text from `"0"` to `"1"`, and the two add up to no more than 1. The
committed values are `"0.1"` for `TEST_SHARE` and `"0"` for `DEV_SHARE`, which reserves no `dev` speakers, and the
operator sets the real ones. `npm run check:deploy` refuses any other values. While either variable is missing or
invalid, or the two add up to more than 1, sign-up answers with an error rather than guess a split that can never be
corrected.

A share has a cost. Only speakers of the same split can be paired (`site/pair.js`), so a small `dev` share means few
possible partners for a `dev` speaker, and makes pairs harder to find.

A split belongs to a speaker, never to a session or a segment ([Splits](dataset-format.md#splits)). So no test speaker
reaches training or development data:

| Where | What keeps a test speaker out of `train` and `dev` |
|---|---|
| Pairing | `node pair.js` refuses two speakers in different splits. |
| Export | The export leaves out a session whose speakers are in different splits. |
| Dataset check | A speaker assigned to two splits, or a session whose speakers disagree, fails the check, across every manifest checked together. |

## Writing the references

A transcript or translation of a test session is a **reference**. A person writes it from the recording, with no model
text to start from. Train and dev segments keep draft-assisted review. Test segments do not:

- **No draft is shown.** Until a person has saved a version of a test segment, the workspace returns both texts empty,
  whether or not a model draft is stored for it.
- **No draft is inherited.** The first save treats a stored draft as absent, so the text's `provenance` names the person
  who wrote it and nobody else.
- **The transcript** is written from the recording. **The translation** is written by the same person, from their own
  transcript, in the other language.
- **The history is kept.** A stored draft stays in the version history with its `model:` provenance. Nothing rewrites
  it, so a later edit by a person cannot hide where a text came from.

The server enforces this, not only the editor. A client that sends a stored draft back cannot carry it into a reference.

## Independent review

Every finished test segment returns for a second pass, whatever `SECOND_PASS_RATE` is. Only a reviewer who saved no
first-pass version of the segment may take it, so the second person is never one of those who wrote the text. Marking
the second pass done sets both texts `reviewed`, with that reviewer in `by`. The rules are in
[The second pass](review-quality.md#the-second-pass).

## The release check

From the repository root, with the release directory in the [dataset format](dataset-format.md):

```sh
python -m schema.check path/to/release
```

For a session whose `split` is `test`, the check fails when a transcript or a translation:

- names a model in its `provenance`, including a model draft that a person later corrected;
- is not `reviewed`;
- was reviewed by its first author.

The speaker check runs with it, so a test speaker who appears in `train` or `dev` also fails the release.
`schema.check.check_manifests` is the form the release job calls: it takes manifest paths and returns every problem.
Records alone cannot show everyone who took part in a first pass. The workspace rule in
[Independent review](#independent-review) stands behind the third check.

## Versions

A release's `name` and `version` identify one test set. When several manifests are checked together, two with the same
`name` and `version` must hold the same test sessions, with the same speakers and the same texts. The check fails when
they differ. Train and dev sessions may change under the same version.

Any change to the test set is therefore a new version: a corrected reference, a session added, a speaker who
[withdraws](../site/README.md#track-uploads). A withdrawal removes the speaker's sessions from later releases. It does
not change a version that is already published. A result names the release version it was measured on, because two
versions are not measured on the same test set.

## Tests

`site/test/contributors.test.js` checks that sign-up draws the split once from `TEST_SHARE` and `DEV_SHARE` and refuses
without valid ones. `site/test/review.test.js` checks that a test segment shows no draft and inherits none, in the server
and in the editor. `site/test/deploy.test.js` checks the settings. `tests/schema/test_check.py` checks the release
rules and the frozen version:

```sh
python -m pytest tests/schema
```

The Python fixtures are copies of the example release, with invented codes and placeholder texts. The site tests
generate their own audio. No recording is needed.
