# Cue cards

A conversation in Parley is a role-play. Each one follows a **cue card**: the setting, two roles, and a set of
invented details. Each speaker sees only their own half of the card, so the other speaker's goal, rules and
private details stay hidden and the conversation stays unscripted.

| Path | What it holds |
|---|---|
| [`scenarios/card.schema.json`](../scenarios/card.schema.json) | The card format, as JSON Schema draft 2020-12 |
| [`scenarios/cards/`](../scenarios/cards/) | The cards, one YAML file each |
| [`scenarios/lists.yml`](../scenarios/lists.yml) | The invented values that details are filled from |
| [`scenarios/card.py`](../scenarios/card.py) | Loading, the schema check and the rules that need more than one field |
| [`scenarios/details.py`](../scenarios/details.py) | The fill: one invented value per detail, and its text in each language |
| [`scenarios/view.py`](../scenarios/view.py) | One role's half of a filled card |
| [`scenarios/preview.py`](../scenarios/preview.py) | The static preview |
| [`site/`](../site/) | The preview's Workers configuration, and the pairing command that fills a card for a session ([instructions](../site/README.md)) |
| [`tests/scenarios/`](../tests/scenarios/) | The tests |

The three committed cards are placeholders with `status: example`. Their text is not production text: paid
bilingual writers write and check that (`CLAUDE.md` rule 3).

## A card

```yaml
id: pharmacy-pickup            # stable; a session record names it as its scenario_id
version: 1                     # raise by one whenever the text or the details change
status: example                # example, draft or production
setting: Pharmacy counter      # a label for writers and operators; speakers never see it
details:
  customer_name: {kind: name, label: {en: Your name, es: Nombre del cliente}}
  prescription_number: {kind: code, label: {en: Prescription number, es: Número de receta}}
  copay: {kind: amount, label: {en: Copay, es: Copago}}
roles:
  A:
    language: en
    goal: You are at a pharmacy counter to collect medicine for {customer_name}. Ask what you must pay.
    constraints:
      - Speak only English.
      - Give the prescription number {prescription_number} when asked.
      - Do not give any name, number or address that is not on this card.
    details: [customer_name, prescription_number, copay]
  B:
    language: es
    goal: Eres el farmacéutico de turno. Atiende a {customer_name} y di cuánto debe pagar.
    constraints:
      - Habla solo en español.
    details: [customer_name, copay]
```

| Field | What it holds |
|---|---|
| `id` | Lower-case letters, digits and single hyphens. It never changes; `version` does. |
| `version` | Starts at 1. A session keeps the version it used, so a recording can be told from one made with other text. |
| `status` | `example`, `draft` or `production`. See [Who writes the text](#who-writes-the-text). |
| `setting` | Where the role-play takes place, in English, for the people who write and choose cards. |
| `written_by`, `checked_by` | Reviewer codes (`R0004`), as in the dataset format. Required by `draft` and `production`. |
| `details` | The invented details, each with a `kind` and a `label` in each language a reader speaks. |
| `roles.A`, `roles.B` | Each role's `language`, its `goal`, its `constraints`, and the `details` it may see. |

A role's `language` is `en` or `es`. The two may be the same, which gives a same-language session. A role's
text refers to a detail by its key in braces, `{customer_name}`, and is shown with the value filled in.

### Details

A detail is filled once per conversation, so a detail both roles may see has one value on both halves. What a
speaker reads depends on their language:

| Kind | Value kept | English | Spanish |
|---|---|---|---|
| `name` | first and last name | `Isabel Crane` | `Isabel Crane` |
| `phone` | `555-01` and two digits | `555-0164` | `555-0164` |
| `address` | number, street, street type, town | `412 Alder Street, Fairholm` | `Calle Alder 412, Fairholm` |
| `date` | a day, one to twenty-one after the fill date | `Sunday, January 10` | `domingo, 10 de enero` |
| `time` | between 8:00 and 17:45, on a quarter hour | `3:30 p.m.` | `15:30` |
| `amount` | cents, between $1.00 and $500.00 | `$12.50` | `US$12.50` |
| `code` | three consonants, a hyphen, three digits | `PLG-190` | `PLG-190` |
| `number` | a whole number, 1 to 999 unless `min` and `max` say otherwise | `3` | `3` |

Every value is invented. Names pair a first name and a last name from the lists; the names are common ones and
the pairing is made afresh at each fill. Phone numbers are in the range 555-0100 to 555-0199, which the North
American Numbering Plan reserves for fiction. Streets and towns are made up. Nothing in `lists.yml` is a real
person's name, number or address (`CLAUDE.md` rule 4), and nothing may be added there that is.

Spanish is rendered one way for every region: a 24-hour clock and `US$`. Regional variants are not told apart
in this format.

### What the validator refuses

`python -m scenarios validate` checks every card against the schema, then against the rules that need more than
one field:

- A role's text uses a detail the role may not see. This is the leak the halves exist to prevent, so it is
  caught when the card is written, not when it is shown.
- A role lists a detail that is not declared, a declared detail that no role may see, or a detail without a
  label in the language of a role that may see it.
- A brace that is not a detail reference: `{Guest Name}`, a brace that is opened and never closed or closed and
  never opened, or a reference inside another pair of braces, such as `{{guest_name}}`. Only a role's goal and
  constraints refer to a detail, so a label and the setting take no brace at all.
- A whole number written with a decimal point, such as `min: 101.0` or `version: 1.0`. JSON Schema counts these
  as integers; the validator does not, because a card's numbers are drawn from and kept as they are written.
- An email address, or a run of digits long enough to be a phone number, typed into the text. A writer who
  needs one declares a `phone` or a `date` detail instead. The 555-01xx range is allowed.
- Text that begins or ends with white space, which a folded block written with `>` produces. Write `>-`.
- Two files that give the same `id`.

The command reads every file before it reports, and names the file and the field of each problem.

## Who writes the text

`CLAUDE.md` rule 3 says that card text is written and checked by paid bilingual writers, never by an AI tool.
The `status` makes that visible to the site:

| Status | Meaning | `written_by` | `checked_by` |
|---|---|---|---|
| `example` | A placeholder, for previews and tests. Never used for a recorded session. | must be absent | must be absent |
| `draft` | A paid writer's text that nobody has checked yet. | required | must be absent |
| `production` | Written by one paid writer and checked by another. | required | required, and a different code |

`half()` refuses an `example` or `draft` card unless it is called with `allow_unchecked=True`, which the
preview does. The site should choose cards for a recorded session from `production` only. The pairing command,
`node pair.js`, does the same: it refuses an unchecked card unless the operator passes `--allow-unchecked`, which
is for staging and tests only ([site instructions](../site/README.md)).

## A fill, and what a session keeps

`fill(card, seed=..., today=...)` draws one value per declared detail. The same card, seed and date always give
the same fill, and a different seed gives different values. `record(fill)` turns a fill into JSON, which is
what a session should keep beside its `scenario_id`:

```json
{
  "card": "pharmacy-pickup",
  "version": 1,
  "details": {
    "customer_name": {"kind": "name", "value": {"first": "June", "last": "Serrano"},
                      "text": {"en": "June Serrano", "es": "June Serrano"}},
    "copay": {"kind": "amount", "value": 521, "text": {"en": "$5.21", "es": "US$5.21"}}
  }
}
```

The recording session (#6) keeps this record so that a release knows which invented values a session used. The
personal-data screen (#14) reads the names from it with `person_names(record)`. It takes the record as the
session kept it, read back from JSON, and needs neither the card nor the fill:

```python
person_names(json.loads(kept))
# {"customer_name": {"first": "June", "last": "Serrano", "full": "June Serrano"}}
```

A name in a transcript that is not one of those is not from the card.

`half(card, fill, "A")` gives one role's view, and nothing of the other role: the role, its language, the goal
and constraints with the values filled in, and each permitted detail with its label. The other role's goal,
constraints and private details are not in it. A site renders a half on the server, as the preview does, and
sends only that to the speaker.

`python -m scenarios session <card> --seed N [--today D] [--allow-unchecked]` prints one fill as a single JSON
document: the card's id, version, status and role languages, the `record(fill)`, and both halves of that fill.
Each of `fill`, `half` and `session` takes a card id or the path of a card file.

The generator is Python. The site runs on Workers, which does not run it: the pairing command, `node pair.js`
([site instructions](../site/README.md)), calls `session` once and stores the record and the two halves beside the
session. That is the contract above in use: whatever fills a card, the session keeps the values it used.

## Local commands

Run these from the root of the repository, with the package and its dev group installed
(`pip install --group dev .`). The cue-card commands need only the package: `pip install .` brings PyYAML and
jsonschema, which they import. The dev group adds pytest.

```sh
python -m scenarios validate                 # every card in scenarios/cards/
python -m scenarios validate path/to/card.yml  # or given files and directories
python -m pytest tests/scenarios             # the tests

python -m scenarios fill pharmacy-pickup --seed 3            # the record, as JSON
python -m scenarios half pharmacy-pickup --role B --seed 3 --allow-unchecked   # one role's half
python -m scenarios session pharmacy-pickup --seed 3 --allow-unchecked        # one fill with both halves

python -m scenarios preview --seed 7          # write site/dist/ (a new seed each time when left out)
python -m http.server 8000 --directory site/dist   # then open http://localhost:8000/
```

## The preview

The preview is a static site, built by `python -m scenarios preview` into `site/dist/`. It holds an index and,
for each card and role, a page and a JSON file with that role's half alone. The other role's half is not in the
page, and no page loads anything from the network. Each page says that its details are invented, and an example
card is marked as a placeholder.

A build also writes `preview-files.json`, the list of the pages it wrote. The next build into the same directory
removes the card files on that list that it no longer writes, and a card's directory once it is empty, so a card
that was removed or renamed leaves no page behind in what is deployed. Files the build did not write stay.

The site decision ([`docs/decisions/0001-stack.md`](decisions/0001-stack.md)) puts site code on Cloudflare
Workers, so the preview is served as Workers static assets. `site/wrangler.jsonc` names `site/dist/` as the
assets directory:

```sh
python -m scenarios preview
cd site
npx wrangler dev        # http://localhost:8787/
npx wrangler deploy     # publishes the preview
```

The contributor Worker can run alongside the preview on `http://localhost:8788` with
`site/wrangler.contributors.jsonc`. The dataset export Worker uses `site/wrangler.export.jsonc`.
For local migrations and startup commands, see the [site instructions](../site/README.md).

Checked with wrangler 4.176.2 on 2026-12-22: `wrangler deploy --dry-run` reads the directory, and under
`wrangler dev` the index, a role page and a JSON file are served and an unknown path is a 404.

## Not here

- Recording, aligning and uploading audio (#93, #94). Pairing two speakers and showing each one their half is
  `site/pair.js` and `site/room.js` ([site instructions](../site/README.md)).
- Screening transcripts for personal data (#14).
- Production card text, which paid bilingual writers supply.
- Regional varieties of English and Spanish.
