# Site

Code that runs on Cloudflare Workers, as decided in [`docs/decisions/0001-stack.md`](../docs/decisions/0001-stack.md).

At present this holds only the cue-card preview: `wrangler.jsonc` serves a generated directory as Workers static
assets. Nothing in `dist/` is committed. Build it and run it from the repository root:

```sh
python -m scenarios preview
cd site && npx wrangler dev
```

The cards and the tooling that builds the preview are in [`scenarios/`](../scenarios/); see
[`docs/cue-cards.md`](../docs/cue-cards.md).
