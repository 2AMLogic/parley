---
name: "update-tools"
description: "Check installed tool packages (Loom, Anvil, Repo Skills, …) against their source repos and offer to update"
domain: repo
type: command
user-invocable: true
---

# /repo:update-tools — Tool Package Updates

Find every tool package installed into this repo by an Anvil/Loom-style
installer, compare each against the latest version of its source, and offer
to update the stale ones.

Scope is *installer-managed tool packages* only. Third-party dependency
currency — npm/cargo/pip packages and GitHub Actions, i.e. Dependabot setup and
Dependabot PR triage — is [[deps]], not this command: there is no local source
clone to diff against, so it needs a different comparison model.

## Usage

```
/repo:update-tools               # Report, then offer updates (commit + land on the default branch)
/repo:update-tools --check       # Report only, never writes
/repo:update-tools loom          # Only check/update one tool
/repo:update-tools --no-commit   # Update the working tree but leave it uncommitted for review
/repo:update-tools --branch      # Force the tooling-branch + PR landing path, from any branch
```

An update runs the tool's own installer or updater (executing code from its
source repo and rewriting `.claude/`), so unlike the safe-fix hygiene commands
this one is **not** auto-applied — it reports and confirms before updating.
`--check` is the report-only form.

Once an update is confirmed, it is committed and landed on the default branch
(`main`) by default — it does **not** push, and it never folds a pre-existing
dirty working tree into the update commit. Pass `--no-commit` (alias
`--stage-only`) to restore the old behavior of leaving the changes uncommitted
for manual review. `<this-repo>`'s own default branch is sometimes PR-protected
(a ruleset or legacy branch protection requiring a pull request), in which case
landing on local `main` is a dead end — the commit cannot be pushed straight to
`main` — so step 4 selects a `tooling/…` branch in a worktree as the landing
checkout *before* anything is applied, and step 5 lands there instead, offering
to push it and open a PR. `--branch` forces that same path when detection
itself cannot run (a non-GitHub remote, or Gitea) — and it does so from
**any** branch: from a feature checkout too, the update lands on the
`tooling/…` branch, never on the feature branch. See steps 4–5 and the Safety
Rules for details.

## Steps

### 1. Discover installed tools

Tools in this family record their install in a metadata file. Sweep for it
rather than listing known paths — a fixed list structurally cannot find a
family member added after this doc was last updated, which is exactly how
`.kct/install-metadata.json` went undiscovered before (repo#165):

```bash
find . -maxdepth 4 -name "install-metadata.json" \
  -not -path "*/node_modules/*" -not -path "*/.venv/*" 2>/dev/null
```

`-maxdepth 4` reaches every known tool root (`.loom/`, `.anvil/`, `.kct/` at
depth 2, and the two-levels-deeper `.claude/skills/*/` at depth 4) and any
future tool that follows the same shallow layout, without needing a doc edit
when one is added.

**Deduplicate `.agents/skills/<tool>/` mirrors — one install, one row.** The
sweep also returns `.agents/skills/<tool>/install-metadata.json` wherever a
dual-surface install (Repo Skills, squad) mirrors its receipt into `.agents/`.
Both files describe the *same* install: per the contract, `.agents/` carries a
second C5 copy from the same emitter and deliberately **no** C6
`.install-local.json` sidecar. So:

- Both `.claude/skills/<tool>/install-metadata.json` and
  `.agents/skills/<tool>/install-metadata.json` present → evaluate the
  `.claude/` copy as primary and report the tool once; ignore the `.agents/`
  mirror.
- Only `.agents/skills/<tool>/install-metadata.json` present (an
  Antigravity/Codex-only install) → treat it as the C5 mirror it is. Read
  `version` and `commit` from it, and **never** emit the repo#96 `sidecar
  missing — re-run installer?` row for it. The sidecar is absent by design.
  Apply any tool-specific target rule below, including the squad rule, then
  use the GitHub check in step 2 when a target is known.

Key names vary by tool (`version` vs `loom_version` / `anvil_version` /
`kct_version`, `source` vs `loom_source` / `anvil_source`) — read whichever
variant is present. Each file gives: installed version, installed commit,
install date, and (for the "prefer local source clone" fast path) the path of
the local source clone it was installed from — **except kicad-tools**, whose
shape differs; see below.

**The metadata layout and the source-resolution order are normative in the
[tool-package installer contract][contract]** — requirements **C5** (tracked
metadata: `version`, `commit`, `layout_version`, never a path or timestamp) and
**C6** (the gitignored `.install-local.json` sidecar, and the sidecar → legacy
inline → unknown resolution order, including the repo#96 "sidecar deleted by a
pull" signature and the exact suggestion to append). Read C6 before implementing
this step; do not re-derive the rules from what a given tool happens to do.

When running from a linked worktree (which never has the gitignored sidecar),
also check the primary checkout's sidecar — `git rev-parse --git-common-dir`
locates it — before treating the source as unknown.

Two things are *this command's* behavior rather than the contract's, so they
stay here: an unresolved source means **skip to the GitHub check in step 2**
(not an error), and the repo#96 signature gets its own distinct report row —
see step 3.

[contract]: https://github.com/2AMLogic/repo/blob/main/INSTALLER-CONTRACT.md

**kicad-tools does not conform to C5/C6 — resolve its shape directly instead
of via the sidecar ladder.** `.kct/install-metadata.json` carries `kct_version`
/ `kct_commit` (not `version` / `commit`), and it never writes a sidecar: it
always records `source_mode` (`"path"` or `"git"`) and `source_ref` inline in
the tracked file.

- `source_mode: "path"` — `source_ref` **is** the local source clone path; use
  it directly as `<source>` in step 2, no sidecar lookup needed.
- `source_mode: "git"` (kicad-tools' default) — there is no local clone at all;
  `source_ref` is a `<git-url>@<tag-or-rev>` string, not a path. This is the
  normal/default install shape, not a degraded case — treat it exactly like
  "source unknown" above and skip straight to the GitHub check in step 2. Never
  report it as a missing/broken source repo.

**Loom.** Look for a local clone in C6 order: read the single path in
`.loom/loom-source-path`, then try the legacy inline source, then the primary
checkout's `.loom/loom-source-path` in a linked worktree. Skip missing paths
and use the first usable clone for step 2. Keep track of any sidecar whose
recorded directory is missing for the report in step 3.

If these lookups yield no clone, read `loom_source_remote` from the tracked
`.loom/install-metadata.json`. Parse the GitHub remote (for example,
`https://github.com/<owner>/<repo>.git` or `git@github.com:<owner>/<repo>`).
Require the host to be `github.com` and the path to be a valid `owner/repo`
after stripping an optional trailing `.git`. Verify the
candidate with `gh api repos/<owner>/<repo> --jq .full_name`. Use the
returned `owner/repo` for step 2's GitHub version-file lookup and for
`/repo:followups` routing. If the field is absent, the URL is invalid or
non-GitHub, or verification fails to return a valid slug, leave the target
`UNKNOWN`. Commit drift stays unknown without a clone.

Known family members: Loom (`.loom/`), Anvil (`.anvil/`), Repo Skills
(`.claude/skills/repo/`), squad (`.claude/skills/squad/`), kicad-tools, and
anything else that follows the same metadata pattern. Report any metadata file
found even if the tool is unrecognized. An `.agents/skills/<tool>/` mirror of
a tool already reported is not a second tool (see the dedup rule above).

**squad installs from a release, not a source clone — the sidecar `source` can
be a non-git directory.** squad conforms to C5/C6 (tracked
`.claude/skills/squad/install-metadata.json` with `layout_version: 2`,
gitignored `.install-local.json` sidecar), but its sidecar `source` points at
the release install (`<SQUAD_HOME>/current`), which has no `.git` and no
`origin` remote. Apply the **release-path rule** when the sidecar `source`
resolves to a directory with no git remote or the only receipt is the
`.agents/skills/squad/` mirror, provided the selected `install-metadata.json`
names `package: @rjwalters/squad`.

- Use a valid recorded GitHub repository URL. If the `repository` key is
  absent, use the known-package map (`@rjwalters/squad` → `2AMLogic/squad`)
  and label that target as inferred. Keep the explicit mapping because a
  renamed package keeps its original npm scope.
- Take step 2's GitHub version-file fallback with the resolved slug. Report
  commit drift as unknown because there is no source clone.
- A present but invalid or non-GitHub URL, a missing package name, or an
  unrecognized package leaves the target `UNKNOWN`. Apply the `sidecar missing`
  row only to the Claude receipt when C6's signature applies.

**A tool's top-level `version` can be a partial claim — read the per-component
fields too where the tool records them.** `install-anvil.sh` deliberately
declines to overwrite consumer-modified skill bodies (its documented `--force`
skip) while still stamping the installer-run version into `anvil_version`. The
result is a tree at a mix of versions whose top-level field names only one of
them — reported as a clean `current` by a version-only comparison, over a tree
hundreds of files behind (anvil#1320: a 0.10.1 → 0.11.6 upgrade where 467 files
differed and the manifest read `0.11.6`).

For `.anvil/install-metadata.json` specifically, three more fields decide this:

- `skipped_overrides` — skills the last run declined to overwrite. Non-empty
  means the tree is **not** uniformly at `anvil_version`.
- `skill_versions` — per skill, the version of the run that last *actually*
  installed that skill's body (anvil#633). This is how far behind each frozen
  skill is. A pre-#633 manifest has no such block: record those skills as
  frozen at an **unknown** version, never as `anvil_version`. Borrowing the
  top-level number there would re-introduce the exact false `current` this
  check exists to remove.
- `skill_hashes` — the as-installed content hash per skill; the installer's own
  input for deciding modified-vs-unmodified. Not needed for the report, but it
  is what makes the skip decision above reproducible.

**Read those three fields directly out of the tracked manifest — that is the
primary path, and it always works.** The data is in the manifest, so the check
needs neither a source clone nor a remote fetch.

**Optional fast path, only when the script is actually present.** Anvil ships
an anvil-owned reader that performs the same parse (no jq, writes nothing), but
it postdates most installs — it landed in anvil#1324, so a clone or install
older than that will not have it. Gate on its existence; never assume it:

```bash
if [[ -x "<source>/scripts/check-install-staleness.sh" ]]; then
  <source>/scripts/check-install-staleness.sh <this-repo>          # human report
  <source>/scripts/check-install-staleness.sh <this-repo> --json   # machine-readable
  # exit 0 = uniformly current, 1 = N skill(s) frozen behind, 2 = could not evaluate
fi
```

Its absence — including when `<source>` itself never resolved (the
`source unknown` path above) — is **not** a "could not evaluate": fall back to
the direct manifest read, which is unconditional. Carry the frozen count and
the per-skill frozen versions into step 2 as a third drift dimension alongside
version drift and commit drift.

**Detect dev installs before comparing versions.** `install.sh --dev .`
**symlinks** a tool's files directly into `.claude/` instead of copying them —
the installed surface *is* the source clone, so stamped-version comparison is
meaningless by construction: it cannot be stale, and it cannot become stale by
the source moving ahead, because the "installed" files and the source files
are the same inode. Detect this per tool, checking both signals (either one is
sufficient — don't require both):

- **Flag**: read `dev` (or the tool's equivalent field) from the metadata
  file, e.g. Repo Skills' `install-metadata.json` carries `"dev": true`.
- **Structural fallback**, for metadata predating the flag: test whether the
  tool's primary installed file is a symlink, `[[ -L <path> ]]` — e.g. one of
  the paths in the metadata's own `commands`/`installed_files` list. This is
  the same check `resync-installed.sh` already uses to recognize a dev
  destination and skip overwriting it (`scripts/repo/resync-installed.sh:317`,
  `... symlinked (dev-mode install) ...`).

A tool flagged dev by either check is **dev-mode** for the rest of this
command: it skips the STALE/current comparison in step 2, gets its own report
status in step 3, and is never offered an update in step 4.

### 2. Determine the latest version of each

**Dev-mode tools (step 1) skip this comparison entirely** — do not run the
stamped-version-vs-latest check below for them. Instead, check only whether
the **source clone itself** is behind its own remote — that's the one
meaningful staleness a dev install can have, since the install *is* the
source:

```bash
git -C <source> fetch origin --quiet
git -C <source> log --oneline HEAD..origin/HEAD | wc -l    # source clone itself behind?
```

A non-zero count is reported in step 3 as the *source clone* being behind
(fixed with a plain `git -C <source> pull` on that clone) — never as the
*install* being STALE, and never as grounds to offer step 4's update flow.

For every non-dev tool, prefer the local source clone recorded in the
metadata:

```bash
git -C <source> fetch origin --quiet
git -C <source> log --oneline HEAD..origin/HEAD | wc -l    # source clone itself behind?
# Version at origin: VERSION file, package.json, or pyproject.toml on origin/HEAD
git -C <source> show origin/HEAD:VERSION 2>/dev/null
# How far the INSTALLED commit is behind the source's origin/HEAD
git -C <source> log --oneline <installed-commit>..origin/HEAD | wc -l
```

**Verify the slug the remote gives you before using it — a repo move leaves
the old URL redirecting, and nothing else in this step notices.** The
`<owner>/<repo>` the version check (and any issue filing in `/repo:followups`)
reads on the local-clone path comes from that clone's `origin` remote. When
the upstream repo has moved owners, the old remote URL still works — `git fetch` succeeds
through the redirect — so the check would silently compare and file against
the stale owner forever. After reading the slug off the remote, ask the API
what it resolves to:

```bash
gh api repos/<owner>/<repo> --jq .full_name
```

When the returned `full_name` is a different `owner/name` than the slug read
off the remote, use the returned `full_name` for the version check and any
issue filing, and add a report row naming the fix — e.g.
`source clone remote is stale — git -C <source> remote set-url origin <new-url>`.
Report only: this command does not rewrite the consumer's source-clone remote
itself.

**Record three numbers per non-dev tool, not one — version drift, commit
drift, and (for a tool that records per-component versions) its
frozen-component count (step 1).** Version equality alone systematically
under-reports staleness: upstream routinely merges a day of work without
bumping VERSION, so a tool
whose stamped version equals the VERSION at `origin/HEAD` can still be dozens
of commits behind the code that will eventually ship under that same version
number. In a real run that reported two tools `current`, one was 24 and the
other 7 commits behind, and the misleading `current` stood for a whole working
day until upstream happened to cut a release (repo#291). So carry all three
into step 3:

1. **Version drift** — the metadata's installed `version` vs the VERSION at
   `origin/HEAD` (the comparison already shown above).
2. **Commit drift** — `git -C <source> log --oneline <installed-commit>..origin/HEAD | wc -l`,
   where `<installed-commit>` is the metadata's `commit` field. That field is
   tracked, per-tool, install-time metadata required by the [contract][contract]
   (**C5**), so it is already available from step 1 — no new metadata is needed.
   Use the tool's key variant where it differs (`kct_commit` for kicad-tools,
   `loom_commit` / `anvil_commit` for legacy inline shapes).
3. **Frozen-component drift** — the count of per-component entries the tool
   itself records as not-at-the-stamped-version. Today only Anvil reports this
   (`skipped_overrides` + `skill_versions`, step 1); every other family member
   (Loom, Repo Skills, kicad-tools) has no per-component surface, so its frozen
   count is structurally `0`, **not** `unknown` — this dimension never widens
   the "could not evaluate" surface for a tool that simply does not have it.
   This dimension needs **no source clone and no remote fetch** — it is a
   self-consistency check on the tracked manifest, so it is computable for
   every Anvil install including the `source unknown` / `source_mode: "git"`
   cases where both dimensions above come back unknown. It is also the one
   dimension the GitHub fallback below does not lose.

**Commit drift is only computable when both inputs exist.** It needs a local
source clone *and* a recorded installed commit that the clone can actually
resolve. Record the distance as **unknown** — and report the tool on the
version comparison alone — whenever any of these holds:

- the source clone is missing, or was never resolved (the `source_mode: "git"`
  and "source unknown" paths in step 1), so the GitHub fallback below is the
  only comparison available;
- the metadata predates the `commit` field, or the field is empty;
- the clone cannot resolve the recorded commit (upstream force-pushed or
  rebased it away).

Verify resolvability before measuring, rather than trusting `wc -l` on a failed
`git log`:

```bash
git -C <source> cat-file -e <installed-commit>^{commit} 2>/dev/null \
  || echo "installed commit not in source clone — commit drift unknown"
```

Never report an uncomputable distance as `0 commits behind`, and never drop the
caveat silently: a bare `current` that was never actually checked against the
source HEAD is the exact failure this comparison exists to remove.

If the source clone no longer exists, fall back to the GitHub API — **read the
version file on the default branch first, tags/releases only as a last
resort.** Tags routinely lag the version file by a wide margin (observed on
`2AMLogic/loom`: latest tag `v0.18.0` against `VERSION` `0.18.121` at
`origin/HEAD` — 121 patch versions of drift) because installers read
`VERSION` / `package.json` / `pyproject.toml`, never tags, so a tags-first
comparison would confidently report a version dozens of releases stale as
"latest."

1. **Preferred: the version file at `origin/HEAD` via the Contents API** — try
   the same file list step 2's local-clone path already checks, in order,
   stopping at the first that resolves:

   ```bash
   gh api repos/<owner>/<repo>/contents/VERSION --jq .content 2>/dev/null | base64 -d
   # or, if VERSION doesn't exist in that repo:
   gh api repos/<owner>/<repo>/contents/package.json --jq .content 2>/dev/null | base64 -d
   gh api repos/<owner>/<repo>/contents/pyproject.toml --jq .content 2>/dev/null | base64 -d
   ```

2. **Last resort, only if none of those files exist: tags or the latest
   release** — `gh api repos/<owner>/<repo>/tags --jq '.[0].name'` or the
   latest release. Tags are **not authoritative** on this path: if the tag is
   *older* than the tool's installed version, that means the tag lags, not
   that the install is ahead. Report that case as `UNKNOWN` — never `STALE` —
   since a naive string/semver comparison against a lagging tag would falsely
   flag an up-to-date install as behind.
3. **If neither works**, mark the tool UNKNOWN rather than guessing.

**Commit drift stays unknown on this path.** There is no local source clone to
diff against `<installed-commit>`, so this fallback only ever produces the
version-drift number — never attempt to compute or report a commit-drift
count here (see the "Commit drift is only computable" rule above, which
already lists "the source clone is missing" as one of the unknown cases).

**Frozen-component drift does not stay unknown on this path** — it reads the
tracked manifest, not the clone, so keep computing and reporting it here. It is
the only one of the three dimensions that survives a missing source clone
intact.

### 3. Report

```
TOOL PACKAGES
=============
| Tool        | Installed        | Latest  | Status      |
|-------------|------------------|---------|-------------|
| loom        | 0.9.1 (Jun 4)    | 0.10.6  | STALE       |
| anvil       | 0.11.6 (Jul 1)   | 0.11.6  | current, but 14 skill(s) frozen behind (memo 0.10.1, deck 0.10.1, …) |
| other-tool  | 1.2.0 (commit abc1234) | 1.2.0 | current, but 24 commits behind source HEAD |
| repo-skills | 0.8.0 (Aug 9)    | —       | dev (symlinked to /Users/you/GitHub/repo) |
| kicad-tools | 2.3.0 (May 20)   | ?       | source repo missing — clone it? |
| some-tool   | 1.2.0 (Jun 30)   | ?       | sidecar missing — re-run installer? |
```

**A non-dev tool gets one of four statuses, not two.** Version equality by
itself is not "current" — resolve the status from *all three* numbers step 2
recorded, in this precedence order:

| Version vs `origin/HEAD` | Frozen components (step 2.3) | Installed commit vs `origin/HEAD` | Status |
|--------------------------|------------------------------|-----------------------------------|--------|
| behind | not consulted | not consulted — version drift already decides it | `STALE` |
| equal | N > 0 | M > 0 commits behind (still computed) | `current, but N skill(s) frozen behind (<name> <ver>, …); also M commits behind source HEAD` |
| equal | N > 0 | 0 or not computable | `current, but N skill(s) frozen behind (<name> <ver>, …)` |
| equal | 0 | 0 commits behind | `current` |
| equal | 0 | N > 0 commits behind | `current, but N commits behind source HEAD` |
| equal | 0 | not computable (step 2) | `current (commit drift unknown — <why>)` |

**Never report a bare `current` for a tool with a non-zero frozen count.** That
is the failure anvil#1320 reported: the released version genuinely matches, so
every version-only and commit-only check says `current`, while the tree's actual
*content* sits at an older release — the version marker answering confidently
and wrongly, over a tree 467 files behind. It ranks **above** commit drift in the
precedence table because it is a strictly larger, already-confirmed gap: commit
drift is unreleased work the install has not yet taken, frozen components are
*released* work the install explicitly declined. Name the frozen components and
their versions inline (truncate with `…` past three) so the operator can see the
scale without re-reading the manifest; a component whose version is unrecorded
(pre-anvil#633 manifest, step 1) is named with `unknown` rather than the
top-level number.

**Release-path installs (squad).** For a local release directory, use
`current (commit drift unknown — source is a release install, not a source clone)`
when versions match. For a mirror-only receipt, use `no source clone` as the
reason commit drift is unknown. Use the resolved slug for the GitHub
version-file fallback and label the target as inferred when it came from
the known-package map.

A frozen count of zero is a real `0`, not an `unknown` — the manifest's
`skipped_overrides` is authoritative and requires no remote lookup — so this row
never degrades into the "could not evaluate" wording the commit-drift row needs.
For a tool family member with no per-component surface at all (Loom, Repo
Skills, kicad-tools today), the count is `0` by construction and this row simply
never fires; do not invent a per-component check for a tool that records none.

The `N commits behind source HEAD` row is what the *earlier* (repo#291)
distinction exists for. It is **not** a claim that the install is broken — the
released version really does match — it says the
source has merged work that has not been cut into a release yet, which the
operator can take right now (step 4) because the installers are idempotent.
Reporting it as a plain `current` is what hid 24 unreleased commits for a full
working day (repo#291), and it is why "is this tool even included in the check?"
was a reasonable question to ask of a report that *had* included it.

When the commit distance is non-zero, put the installed short SHA in the
`Installed` cell (`1.2.0 (commit abc1234)`) instead of the install date, so the
operator can run the `git -C <source> log` range themselves without re-reading
the metadata file. `STALE` rows do not need a commit count appended: the version
bump is already the actionable signal there. The `<why>` in the unknown row is
the specific reason from step 2 (`no source clone`, `no recorded commit`,
`commit not in source clone`) — never an unqualified `current`.

The last two rows are **different** failure modes, so report them distinctly:
`source repo missing` means the recorded source clone path no longer exists on
disk, while `sidecar missing` is the signature check above (installed here once,
but the machine-local pointer is gone — typically deleted by pulling an
untracking commit, repo#96). It never applies to an `.agents/skills/<tool>/`
receipt on its own: a mirror has no sidecar by design (step 1), and a tool
seen only through its mirror reports `commit drift unknown — no source clone`.
For Loom, report `source repo missing` for a stale
`.loom/loom-source-path` and tell the user to refresh that sidecar with the
current clone path. If the sidecar is absent and C6's signature applies, append
C6's missing-sidecar suggestion. Include the applicable diagnostic alongside
the version result even when the GitHub lookup succeeds. On the metadata
fallback, include `commit drift unknown — no source clone` for every result.

**A dev-mode tool (step 1) always gets its own `dev (symlinked to <source>)`
status row — never `current`, never `STALE`, and never the commit-drift or
frozen-component statuses above.** The four-status table is the *non-dev* path
only: a dev install has no stamped copy to be behind its source, so its source
clone's own distance from
its remote is reported inside the `dev (…)` row (below), not as
`current, but N commits behind source HEAD`. `current` would only be a
coincidence for a symlinked install (the files are the source, not a copy that
happens to match it), and reporting it that way hides from the operator that
this install is not an ordinary copy. Leave `Latest` as `—`: there is no
"latest for this install" to compare against, only the source clone's own
position relative to its remote. If step 2 found the source clone itself
behind its remote, fold that into the same row instead of a separate STALE
row, e.g.:

```
| repo-skills | 0.8.0 (Aug 9)    | —       | dev (symlinked; source clone 3 commits behind origin) |
```

That is actionable (`git -C <source> pull`) without implying the *install*
needs — or can receive — an update.

Where a changelog exists in the source repo, summarize what changed between
the installed and latest versions for non-dev tools.

### 4. Update (with confirmation)

**Never offer a dev-mode tool (step 1/3) an update here — not even when its
source clone reports behind in step 3.** There is nothing to update: the
installed files already are the source clone. Running an installer/updater
over a dev install anyway would replace its symlinks with rendered copies,
silently ending the live-editing setup `--dev` exists to provide, with no
signal to the operator that it happened — exactly the harm this whole check
exists to prevent. If the report showed the source clone behind its remote,
the fix is a plain `git -C <source> pull` on that clone, run by the operator
directly — outside this update flow, not through it.

**Commit drift is offered on exactly the same terms as version drift.** A tool
reported `current, but N commits behind source HEAD` (step 3) goes into the same
confirmation prompt as a `STALE` one, with its distance shown, and is updated
only if the user approves it. The update mechanism does not care which signal
triggered it: the resync/installer paths below are idempotent and re-runnable
(Safety Rule 2) and they install whatever is at the source clone's
`origin/HEAD` — which *is* the unreleased work the commit-drift row is
reporting. Two things do not change: it is never auto-applied just because an
unchanged version number makes it look like a no-op (Safety Rule 1 applies
unchanged — it is a real code change), and a tool whose commit drift came back
**unknown** is never offered an update on that basis, because nothing was
actually compared.

**Frozen components are the one status an ordinary re-run does NOT fix, so
report the trade-off instead of quietly escalating.** A skill lands in
`skipped_overrides` precisely because the consumer edited it; the installer's
default is to preserve that edit, and re-running the installer without
`--force` skips it again and reports the identical status next pass. Only
`<source>/scripts/install-anvil.sh --force <this-repo>` overwrites it — and `--force` is
**global, not per-skill**: it overwrites *every* consumer-modified skill body
plus the lib override assets, with no undo. So for a tool reported
`current, but N skill(s) frozen behind`:

- Offer the plain (non-`--force`) re-run only if the status line also
  reports commit drift (`; also M commits behind source HEAD`) — that still upgrades the unmodified components, and leaves the
  frozen ones exactly where they were.
- Never add `--force` on your own initiative, and never treat a frozen count as
  license to escalate. Surface the choice explicitly, with the per-skill frozen
  versions from step 3 and the preview command, and let the operator decide
  which local edits they are willing to lose:

  ```bash
  # Preview exactly what --force would overwrite, per frozen skill:
  diff -ru <source>/anvil/skills/<name> <this-repo>/.anvil/skills/<name>
  ```

- A frozen component the operator intends to keep edited is a legitimate steady
  state, not a defect. Say so rather than re-reporting it as an action item
  every pass: the value of the row is that the gap is *visible*, not that it
  must be closed. It belongs in the report unconditionally, but in the
  confirmation prompt only as information unless the operator asks for
  `--force`.

#### Select the landing checkout before anything is previewed, applied or staged

The tool's updater, the footprint snapshot and the commit must all run in
**one checkout**, and which checkout that is depends on the branch
`<this-repo>` is on, on push protection and on `--branch`. Decide it here,
once, **before the first `--dry-run`**, and run the rest of step 4 and all of
step 5 against the result — `$LAND`. Deciding after the update had run is
what let an explicit `--branch` from a feature checkout commit on the
feature branch (the flag only fed the protection detector, and the detector
was consulted only when the current branch *was* the default), and what
stranded the updater's changes in `<this-repo>` while the commit went to a
worktree (repo#1404).

Detect whether `<this-repo>`'s own default branch is push-protected,
mirroring `.loom/scripts/land-resync-commit.sh`'s
`default_branch_requires_pr()` exactly — same fail-closed-on-error /
fail-open-when-undetectable split, same `PROTECTION_SOURCE` side effect
(lines 598–625 as of commit `082176e`). Reuse the *pattern* here; this
command does not source that script:

```bash
DEFAULT=$(git -C <this-repo> symbolic-ref --quiet --short refs/remotes/origin/HEAD | sed 's#^origin/##')
DEFAULT=${DEFAULT:-main}
CUR=$(git -C <this-repo> symbolic-ref --short HEAD)

# Try the rulesets API, fall back to legacy branch protection, and treat
# ANY API failure or unparseable answer as protected — never assume
# unprotected on ambiguity. {owner}/{repo} here is gh's own placeholder for
# *this* repo's `origin` remote (the consumer being updated) — resolved
# from cwd, exactly like step 1's tool discovery. Do NOT substitute the
# tool-source-repo slug step 2's version check reads; that is a different
# repo answering a different question.
#
# Records WHY in PROTECTION_SOURCE at each protected return, so step 5's
# report can name the reason instead of just "protected" (same side effect,
# same strings as the mirrored function).
PROTECTION_SOURCE=""
default_branch_requires_pr() {
  if [ "$FORCE_BRANCH" = "1" ]; then
    PROTECTION_SOURCE="--branch forced the branch + PR path (detection skipped)"
    return 0
  fi
  # Fail OPEN in the two cases where detection cannot run *at all*, exactly
  # as the mirrored function does — a Gitea forge, or no `gh` on PATH.
  # This is deliberate, not an oversight: these are the scenarios `--branch`
  # exists for, and failing closed here would both diverge silently from
  # land-resync-commit.sh and make the flag redundant (every non-GitHub repo
  # would take the branch + PR path whether or not it needed one).
  case "$(printf '%s' "${LOOM_FORGE_TYPE:-}" | tr '[:upper:]' '[:lower:]')" in
    gitea) return 1 ;;                         # fail open — pass --branch if it does need a PR
  esac
  command -v gh >/dev/null 2>&1 || return 1    # fail open — same reason
  # From here on the forge *was* asked, so an unhelpful answer fails CLOSED.
  local rule_types
  if ! rule_types="$(cd <this-repo> && gh api "repos/{owner}/{repo}/rules/branches/$DEFAULT" --jq '.[].type' 2>/dev/null)"; then
    PROTECTION_SOURCE="rules API call failed — assumed protected (fail closed)"
    return 0
  fi
  if grep -qvE '^[A-Za-z0-9_]*$' <<< "$rule_types"; then
    PROTECTION_SOURCE="rules API answer unparseable — assumed protected (fail closed)"
    return 0
  fi
  if grep -qxE 'pull_request|required_status_checks' <<< "$rule_types"; then
    PROTECTION_SOURCE="ruleset rule(s): $(grep -xE 'pull_request|required_status_checks' <<< "$rule_types" | tr '\n' ' ' | sed 's/ $//')"
    return 0
  fi
  local legacy
  legacy="$(cd <this-repo> && gh api "repos/{owner}/{repo}/branches/$DEFAULT/protection" \
    --jq '[.required_pull_request_reviews, .required_status_checks] | map(select(. != null)) | length' 2>/dev/null || true)"
  if [[ "$legacy" =~ ^[0-9]+$ && "$legacy" -gt 0 ]]; then
    PROTECTION_SOURCE="legacy branch protection (PR reviews / status checks required)"
    return 0
  fi
  return 1   # the forge definitively answered "no rules"
}
```

`FORCE_BRANCH=1` is what `--branch` sets — the escape hatch for exactly the
two fail-open cases above, where the detection cannot run at all (a
non-GitHub remote with no `gh api` to answer it, or a Gitea forge). On
those remotes the detector reports "unprotected" because it has no evidence
either way, so `--branch` is how the operator supplies that evidence by
hand and forces the branch + PR path.

Now choose the checkout, in this priority order: `--branch` wins from
**either** branch; a feature checkout keeps its ordinary path only when the
flag is absent; an ordinary default-branch call still gets the protection
check; and `--no-commit` / `--stage-only` (`NO_COMMIT=1`) lands nothing, so
it selects nothing:

```bash
# The one checkout the preview, apply, staging and commit ALL run in.
LAND="<this-repo>"
if [ "${NO_COMMIT:-0}" = "1" ]; then
  LAND_SHAPE="uncommitted"        # --no-commit / --stage-only: nothing is landed
elif [ "${FORCE_BRANCH:-0}" = "1" ]; then
  default_branch_requires_pr      # FORCE_BRANCH short-circuits it: "protected", with PROTECTION_SOURCE set
  LAND_SHAPE="tooling"            # --branch wins from EITHER branch
elif [ "$CUR" != "$DEFAULT" ]; then
  LAND_SHAPE="feature"            # on a feature branch, no --branch: commit right here
elif default_branch_requires_pr; then
  LAND_SHAPE="tooling"            # on the default branch, and it is protected
else
  LAND_SHAPE="default"            # on the default branch, unprotected: land on it
fi

if [ "$LAND_SHAPE" = "tooling" ]; then
  WANT_BRANCH="tooling/update-<tool>-<new>"   # requested name; may be rewritten below
  git -C <this-repo> fetch origin "$DEFAULT" --quiet
  if [ -x <this-repo>/.loom/scripts/worktree.sh ] && [ -n "${ISSUE_NUMBER:-}" ]; then
    # A Loom-managed repo, and this run is already attached to a real issue
    # number: use the repo's own worktree helper — never a bare
    # `git worktree add` — it is what writes the `.loom-managed` sentinel
    # that authorizes later cleanup. Do not invent an issue number to
    # unlock this arm; the ordinary ad hoc invocation has none.
    #
    # Ask for JSON and take the path the helper REPORTS. Its directory is
    # not always `.loom/worktrees/issue-$ISSUE_NUMBER`: under an external
    # worktree root (`worktree.root`, LOOM_WORKTREE_ROOT) it is namespaced
    # as `.loom/worktrees/<repo-basename>/issue-$ISSUE_NUMBER`, and a path
    # reconstructed from the number does not exist (repo#1404).
    #
    # NOTE: worktree.sh ALWAYS rewrites a custom branch argument to
    # `feature/<arg>` (BRANCH_NAME="feature/$CUSTOM_BRANCH", and it prints
    # "Custom branch '…' resolved to '…' (feature/ prefix applied)"), so the
    # branch this creates is `feature/tooling/update-<tool>-<new>`, NOT the
    # name passed in — read the real one below, never $WANT_BRANCH.
    if ! WT_JSON="$(<this-repo>/.loom/scripts/worktree.sh --json "$ISSUE_NUMBER" "$WANT_BRANCH")"; then
      echo "ERROR: worktree.sh could not prepare the tooling worktree for issue $ISSUE_NUMBER — stopping before any update." >&2
      exit 1
    fi
    WT="$(printf '%s\n' "$WT_JSON" | jq -r '.worktreePath // empty' 2>/dev/null)"
  else
    # No issue number in scope (the normal case for an ad hoc
    # /repo:update-tools run): a plain worktree following the same
    # conventions the helper would use — off origin/$DEFAULT, not off
    # local $DEFAULT, under .loom/worktrees/ when this is a Loom-managed
    # repo, otherwise a sibling scratch directory. `git worktree add -b`
    # takes the name literally — no prefix is applied on this path.
    WT_ROOT="<this-repo>/.loom/worktrees"; [ -d "<this-repo>/.loom" ] || WT_ROOT="/tmp"
    WT="$WT_ROOT/tooling-update-<tool>-<new>"
    git -C <this-repo> worktree add -b "$WANT_BRANCH" "$WT" "origin/$DEFAULT" \
      || { echo "ERROR: could not create the tooling worktree $WT — stopping before any update." >&2; exit 1; }
  fi
  # Either arm: $WT must be an existing checkout that is its own repo root.
  # `git -C` on any other existing directory under <this-repo> walks UP into
  # <this-repo>, and the commit would land on whatever branch it is on — the
  # very thing the tooling shape exists to avoid.
  if [ ! -d "$WT" ] || [ "$(cd "$WT" && pwd -P)" != "$(git -C "$WT" rev-parse --show-toplevel 2>/dev/null)" ]; then
    echo "ERROR: no usable tooling worktree at '$WT' — stopping before any update." >&2
    exit 1
  fi
  # The two paths above end up with differently-shaped branch names
  # (`feature/tooling/update-…` vs. `tooling/update-…`). Never reuse
  # $WANT_BRANCH for the push or the PR — ask the worktree what it is
  # actually on, which also covers worktree.sh's "directory already exists"
  # fast path (it reuses that worktree's current branch, typically
  # `feature/issue-$ISSUE_NUMBER`, and creates nothing new):
  BRANCH="$(git -C "$WT" symbolic-ref --short HEAD)"
  LAND="$WT"
fi
```

The four shapes, and what each means for the rest of the run:

- **`uncommitted`** — `--no-commit` / `--stage-only`. Nothing is landed, so
  there is nothing to select: the update is applied in `<this-repo>` and step 5
  is skipped, exactly as before.
- **`feature`** — on a feature branch, and no `--branch`. The update is applied
  and committed right there, on the current branch.
- **`tooling`** — the default branch is protected, or `--branch` was passed from
  any checkout. The update is applied and committed on a `tooling/…` branch in
  a fresh worktree off `origin/$DEFAULT`; `$CUR` and local `$DEFAULT` are never
  touched. On the managed arm `$WT` is whatever `worktreePath` the helper
  **reports**, and a failed or unusable answer stops the run *before* any
  update is applied.
- **`default`** — on the default branch, unprotected, and no `--branch`. The
  update is applied and committed in `<this-repo>` and landed on `$DEFAULT` by
  fast-forward.

If the block stopped with an `ERROR:` line, report it and do not run the
update: nothing has been applied or committed yet.

For each non-dev tool the user approves — whether it was reported `STALE`
(version drift) or `current, but N commits behind source HEAD` (commit drift) —
update the source clone first, then run that tool's own update mechanism **in
the landing checkout `$LAND`**. Never hand-copy files:

```bash
git -C <source> pull --ff-only
# Every row below targets $LAND — the landing checkout selected above. The
# resync rows resolve their target from cwd (see below), so enter the landing
# checkout first; the installer rows take it as their positional target.
cd "$LAND"
# C7 resync tools — Loom (<tool-root> = .loom) and Repo Skills (<tool-root> =
# .claude/skills/repo); the same two commands drive either:
"$LAND/<tool-root>/scripts/resync-installed.sh" --dry-run    # preview drift (exit 2 = drift found)
"$LAND/<tool-root>/scripts/resync-installed.sh"              # apply once confirmed
# Loom's alternative when run from a linked worktree or on a host with a Loom
# daemon (see below): "$LAND/.loom/scripts/resync-installed.sh" --output <dir>
# Installer-only tools — the landing checkout is the positional target:
# Anvil:       <source>/scripts/install-anvil.sh "$LAND"
# kicad-tools: <source>/scripts/install-kct.sh "$LAND"
# squad:       <source>/scripts/release-install.sh                      # in the source clone, builds the release
#              bash <SQUAD_HOME>/current/install.sh [--no-codex] [--no-link] "$LAND"
#              (squad ships no C7 resync-installed.sh)
# Unknown tools: look for <tool-root>/scripts/resync-installed.sh first (contract
#                C7); failing that, install.sh / scripts/install-*.sh in the source
```

**squad's update is two commands, and its source is a release install.** Run
`scripts/release-install.sh` in the squad source clone first (do not `git pull`
`<SQUAD_HOME>/current`, which is not a clone), then the installer from
`<SQUAD_HOME>/current`. If the installer exits `1` with `differs from its
installed copy`, report the tool as a **legacy (pre-receipt) install needing
manual adoption** — squad's installer cannot upgrade a pre-receipt install
(e.g. v0.1.0) until it is adopted — and point the operator at the upstream
migration issue in `2AMLogic/squad`. Do not report it as a generic failure,
and do not retry or force it.

**Prefer a tool's C7 resync over its installer.** [Contract][contract] C7 gives
every conforming tool the same consumer-side entry point —
`<tool-root>/scripts/resync-installed.sh`, with `--dry-run` / `--quiet` and the
same exit codes (`0` in sync, `2` drift found, `1` error) — so the same two
commands drive any tool that ships one. Run `--dry-run` first, report it, then
apply. Loom and Repo Skills ship one today; Anvil and kicad-tools do not, so
their rows re-run the installer (see the verified note below).

**The resync rows resolve their target from cwd, not from an argument.** Note
the path: a resync script lives in the **target** repo's tool root, not in the
source clone, unlike every other row above. That `<this-repo>/` prefix documents
**which copy of the script to run**, not a target argument the script consumes —
the asymmetry with the sibling rows is deliberate. In every other row the
trailing `<this-repo>` is a positional argument that **selects** the repo the
installer acts on. So do **not** "fix" a resync row to look like its siblings by
appending a bare target path: Loom's script rejects a positional with exit `1`
(its arg loop matches only `--dry-run`/`-n`, `--quiet`/`-q`, `--allow-worktree`,
`--output <dir>`, `--base <ref>`, `--help`/`-h`), and so does Repo Skills' (which takes an explicit `--target
<path>` instead) — in both cases with an error that does not obviously point back
to the cause.

What guarantees cwd is the **landing checkout** at this point is the
`cd "$LAND"` at the top of the update block: `/repo:update-tools` starts in
`<this-repo>`'s working directory, the selection block may hand it a worktree
instead, and nothing later in step 4 changes cwd again — the source clone is
only ever reached through `git -C <source> …`, never a `cd`. Any future
refactor that moves these lines must preserve that invariant, or they will
silently resync whichever repo cwd happens to be — on the `tooling` shape,
`<this-repo>` instead of the worktree, so the update never reaches the
checkout that will be committed.

- **Loom** resolves its target via `git rev-parse --git-common-dir`, which points
  at the **primary** checkout even from a linked worktree — so running it from a
  worktree writes to the main checkout. It re-stamps `loom_version` /
  `loom_commit` / `last_resync` into `.loom/install-metadata.json` on a
  successful non-dry-run. `<source>/install.sh --quick -y <this-repo>` is **not**
  an update command for it: Loom's installer refuses a non-interactive reinstall
  over an existing `.loom/` and exits with an error, which is the only situation
  this step ever runs in.

  **Prefer `--output <dir>`** whenever the update is landing on a branch or
  worktree, or the host runs a Loom daemon. It creates a disposable detached
  worktree at `<dir>` (which must not exist yet), resyncs into that, and never
  touches the primary checkout — safe mid-sweep, from the primary or any linked
  worktree. The staged commit is based on the **invoking checkout's HEAD**
  (`--base <ref>` overrides) — on the `tooling` shape, invoke it from `$LAND`,
  which makes that base `$BRANCH`. To land it: run the `git add` /
  `git commit` / `git push` sequence the script prints from `<dir>`, then
  `git worktree remove <dir>`; the commit fast-forwards onto the branch you
  ran it from. With `--base`, the script points at
  `git cherry-pick <sha>` instead.
  `--allow-worktree` is the **fallback** for when you deliberately mean to write
  the primary checkout from a linked worktree; it is unsafe while the fleet is
  live, and it writes `.loom/install-metadata.json` there too, not on your
  branch.
- **Repo Skills** resolves its target via `git rev-parse --show-toplevel`, so
  writes land in the worktree you are standing in; there is no `--allow-worktree`
  because there is nothing to escape. It re-stamps `version` / `commit` into the
  tracked `install-metadata.json` and `last_resync` into the gitignored sidecar
  (the C5/C6 split), and resolves its source clone with the same sidecar → legacy
  inline order documented in step 1.

#### A `layout_version` bump needs the installer re-run, not resync

**Resync only refreshes file contents at their existing destinations — it
cannot move a file to a new destination or rewire a new hook.** C5's tracked
metadata carries `layout_version` alongside `version`/`commit` for exactly
this reason: content and placement/wiring drift independently, and only the
former is resync's job. `resync-installed.sh` says so itself when it hits
this case: "only refreshes file contents. Re-run install.sh to pick up moved
destinations or changed wiring." So before trusting a `0`/`2` resync exit
code as sufficient, compare the installed `layout_version` against the
source's: if the source has bumped it, resync alone is not enough — the
installer has to run so it can move files, add new surfaces, and rewire
hooks. This is a separate trigger from "resync cannot resolve the drift"
below; check `layout_version` first.

**That installer re-run is not automatically the destructive path — its
safety differs per tool, and "fallback" should not be read as "destructive"
across the board:**

- **Repo Skills**: safe/idempotent. Verified going 0.10.0 → 0.11.2 across a
  `layout_version` bump (1 → 2) — the re-run added the new
  `.agents/skills/repo/` surface and respected existing hook wiring, with no
  uninstall step and no confirmation flag needed.
- **Anvil** and **kicad-tools**: already verified safe/idempotent (issue
  #135, below), independent of `layout_version` — a second installer run
  succeeds cleanly with no duplication.
- **Loom**: the one tool here where the installer re-run is *not* the plain
  path — its installer refuses a non-interactive reinstall over an existing
  `.loom/` and exits with an error instead, so a Loom `layout_version` bump
  falls back to resync (which will warn it cannot fully resolve the drift)
  rather than to a bare installer re-run. `--confirm-reinstall` (below) is
  Loom's genuinely destructive path — it is a different action from "the
  installer re-run" that Repo Skills, Anvil, and kicad-tools all perform
  safely, and the two must not be conflated under one "fallback" label.

#### Between the dry-run and the apply: flag repo-local modifications

**A `would update` path that upstream never touched is a repo-local
modification about to be destroyed — diff the dry-run against upstream before
applying.** A resync rewrites managed files wholesale, so any repo-local patch
to one of them is silently reverted. That has already eaten the same
`.loom/roles/guide.md` patch three times in this repo, and the third time the
only thing that caught it was a session memory note — nothing in this flow
(repo#405). The signal was in the dry-run output every time, and reading it
costs one `git diff --name-only` per candidate file:

1. **Capture the dry-run's `would update` set.** Exit `2` means drift was
   found; the preview lines have the shape `  would update <rel>` (alongside
   `would create` and `would remove`). Only `would update` can destroy local
   content — a `would create` has nothing to overwrite yet.

   ```bash
   ( cd "$LAND" && "$LAND/.loom/scripts/resync-installed.sh" --dry-run ) \
     | sed -n 's/^[[:space:]]*would update[[:space:]]*//p' \
     > /tmp/update-tools-would-update.txt
   ```

   Redirecting to a file already disables the script's ANSI colors, so the
   captured lines are plain paths; strip escapes yourself if you teed the run
   through a TTY.

2. **Map each `<rel>` back to a path in the source clone.** The two trees
   mirror each other, but the prefix is per tool and is documented in that
   tool's own resync script header — do not guess it:
   - **Loom** — `<rel>` is relative to `defaults/`: installed `roles/guide.md`
     <- `defaults/roles/guide.md`, installed `scripts/x.sh` <-
     `defaults/scripts/x.sh`.
   - **Repo Skills** — the header comment table in
     `scripts/repo/resync-installed.sh` gives the mapping, e.g. installed
     `.claude/commands/repo/<cmd>.md` <- `commands/repo/<cmd>.md`.

3. **Ask whether upstream actually changed that file** across the
   installed→HEAD range. `<installed-commit>` is the metadata `commit` field
   from step 1 (`loom_commit` for Loom's legacy inline shape), and the source
   clone was already brought to `origin/HEAD` by the `git -C <source> pull
   --ff-only` at the top of this step:

   ```bash
   git -C <source> diff --name-only <installed-commit>..origin/HEAD -- <source-path>
   ```

4. **Empty output means LOCAL MODIFICATION.** Upstream has not touched that
   file since the installed commit, yet the resync still wants to rewrite it —
   the only way both can be true is that the *installed* copy diverged
   locally. **Non-empty output is an ordinary upstream update**: leave it in
   the normal `would update` list and do not flag it. This is the distinction
   the whole check turns on; a genuine upstream change must never be reported
   as a local modification, or the flag becomes noise the operator learns to
   click through.

**A large `blocked` count right after an update-tools commit is usually a
subject mismatch, not real local edits.** If the dry-run reports most Loom files
as blocked (local-divergence guard, needs `--force`) and the last Loom update in
this repo was committed as `chore(tooling): update loom …` (the subject earlier
versions of this command prescribed), the guard failed to recognize that commit
as a resync, so it read every file in it as a local fix. The upstream-diff check
above tells the two apart: a genuinely modified file has no upstream change.
Future Loom updates use the recognized subject (step 5); see
rjwalters/loom#12618 for the content-based guard.

Report the flagged set as its own block **before** the confirmation prompt,
naming what would be lost:

```
LOCAL MODIFICATIONS — will be overwritten by resync
===================================================
  roles/guide.md   (upstream unchanged since <installed-commit>)
```

```bash
# Per flagged file, show exactly what the resync would destroy — the source
# copy that would be written vs the installed copy that would go away. The
# installed path is the resync's own destination for that <rel> (for Loom,
# $LAND/.loom/<rel>; for Repo Skills, the header table's destination):
git diff --no-index -- <source>/<source-path> "$LAND/<installed-path>"
```

**The confirmation prompt must list these files by name and offer three
choices for the affected tool**, not a bare yes/no:

- **apply and re-patch** — run the resync, then re-apply the local
  modification immediately (recipe below) and confirm in step 5 that it
  survived;
- **skip this tool** — leave it stale for this run and keep the local patch;
- **abort** — stop the whole update run.

Never fold a flagged tool into a blanket "update all?" confirmation: the
operator cannot consent to losing a patch they were never shown.

**Former recurring case in this repo — `.loom/roles/guide.md` (resolved).**
Through Loom 0.18.121 this file carried a repo-local
`preflight_refresh_docs_pr_exclude()` block (repo#280, restored by repo#391 and
again at the 0.18.121 resync) that upstream's `defaults/roles/guide.md` lacked,
and every resync stripped it. loom#6627 landed in Loom 0.18.130: upstream now
ships the equivalent `refresh_docs_pr_exclude_from_origin()` (same behavior,
different contract — it reads and rewrites `GUIDE_DOCS_PR_EXCLUDE` in place
instead of taking a positional argument), and
`commands/repo/tests/test-work-log-docs-pr-self-loop.sh` targets that name.
**Do not re-apply the old patch from history** — it would duplicate upstream's
logic. A flagged `roles/guide.md` from this point on means a *new* local
divergence and should be investigated, not re-patched. The recipe it replaces
is kept here only as the shape to use for any future genuine local patch:

```bash
git log --oneline -- .loom/roles/guide.md          # find <last-restoring-commit>
git show <last-restoring-commit> -- .loom/roles/guide.md | git apply
bash commands/repo/tests/test-work-log-docs-pr-self-loop.sh   # must pass again
```

**Two blind spots, so an empty flagged set is not proof nothing will be lost:**

- A file that upstream changed **and** carries a repo-local patch has a
  non-empty diff, so it is reported as an ordinary update. Step 5's
  net-negative-lines cross-check is the backstop for that case.
- `would remove` lines (a payload file retired upstream) delete the installed
  copy outright rather than rewriting it. If such a file holds repo-local
  content, save it before applying — the diff check above says nothing about
  it.

For **Loom specifically**, `--confirm-reinstall` is the **destructive
fallback**, used only when resync cannot resolve the drift (including a
`layout_version` bump — see above, since Loom's plain installer re-run is not
available as a middle option the way it is for the other three tools):

```bash
# Destructive — uninstalls the existing Loom payload before writing the new version.
# Inventory and back up project-owned Loom hooks, scripts, and agent configuration first.
<source>/install.sh --quick -y --confirm-reinstall <this-repo>
```

Confirm that separately with the user; do not escalate to it just because a
resync pass exited non-zero — see the re-run caveat first. This flag, and the
uninstall-then-reinstall it performs, is what "destructive" refers to
throughout this doc — it is **not** a description of the plain installer
re-run that Repo Skills, Anvil, and kicad-tools perform for a `layout_version`
bump (above), which is a normal, non-destructive, idempotent update for those
three.

**Anvil and kicad-tools rows verified correct as written (issue #135) — do not
re-investigate.** Unlike Loom, neither installer refuses a non-interactive
reinstall over an existing install, so `<source>/scripts/install-anvil.sh
<this-repo>` and `<source>/scripts/install-kct.sh <this-repo>` both succeed on
a second run and need no resync-equivalent or destructive-fallback split:

- **Anvil** (`2AMLogic/anvil` `scripts/install-anvil.sh`, checked at `8302890`):
  Stage 3's "active-install guard" only sets `UPGRADE=true` when `.anvil/`
  already exists and proceeds — no exit, no confirmation gate bypassed by
  `-y`. The installer's own `--help` text tells consumers to "re-run
  `install-anvil.sh .` from the anvil checkout" to upgrade.
- **kicad-tools** (`2AMLogic/kicad-tools` `scripts/install-kct.sh`, checked at
  `87561cf`): the header comment states outright "Re-running the installer is
  the upgrade/idempotency path: a second run with the same args adds no
  duplicate CLAUDE.md block and no duplicate dependency" — Stage 5 explicitly
  no-ops when the dependency is already present and up to date.

**Re-run caveat: `resync-installed.sh` syncs itself.** The script is part of the
`.loom/scripts/` payload it updates, so the copy that starts the run is the
*old* one. A stale copy carrying a bug can die partway through (observed going
0.16.0 → 0.18.0: `line 509: verb_past: unbound variable`) after it has already
written the newer script to disk. Re-running it once is expected to pick up the
freshly-synced copy and complete cleanly (in that case, 70 further files
updated). Treat a single failed pass as "retry once", not as a broken update or
a reason to reach for `--confirm-reinstall`.

If the source clone has local modifications or `--ff-only` fails, report it
and skip that tool rather than resolving on your own.

After updating, re-read each metadata file to confirm the new version and show
a summary of what changed (`git status --short`).

### 5. Land the update (default)

A confirmed tool bump is a safe, reversible, version-controlled change (the
installer/updater is idempotent and re-runnable), so by default `update-tools`
**commits it and lands it on the default branch** rather than stopping at an
uncommitted diff. It **never** pushes the default branch — pushing is
outward-facing and stays a separate, explicit action (Safety Rule 5). The one
narrow exception is the `tooling/…` branch the `tooling` landing shape uses
when the default branch turns out to be PR-protected, or `--branch` was
passed: pushing *that* branch (never the default branch itself) to open a PR
is the only way to land anything there at all, and even then only on explicit
operator confirmation. Pass `--no-commit` (alias
`--stage-only`) to skip this step and leave the working-tree changes
uncommitted for manual review instead (the old behavior).

Land each tool's bump as its own commit, **in the landing checkout `$LAND`
that step 4 selected**. On the `tooling` shape that is the worktree step 4
created — the updater already ran there, so there is nothing to re-run and
nothing to move, and `<this-repo>`'s own branch (`$DEFAULT`, or the feature
branch the run started on) is never written to. On every other shape `$LAND`
is `<this-repo>` itself:

1. **Isolate the installer's footprint.** Snapshot `$LAND`'s working tree
   *before* running the installer so a pre-existing dirty tree is never folded
   into the update commit. **Use a literal, spelled-out scratch path — never a
   `$(mktemp)`-assigned shell variable — as the `>` redirect target.** In a
   Loom-managed repo the destructive-write guard denies a write whose target
   is an unexpanded shell variable outright, because it cannot statically
   resolve where the write lands (fail-closed, #4921/#4178); a literal path
   sidesteps that ambiguity entirely, so do not "clean this back up" into
   `$pre`/`$post`/`$changed` variables for readability. Prefer the session's
   own scratchpad directory when the agent has one; otherwise spell out a
   `/tmp/...` path directly:

   ```bash
   git -C "$LAND" status --porcelain | sed 's/^...//' | sort > /tmp/update-tools-pre.txt
   # ... run the tool's installer (step 4, above) ...
   git -C "$LAND" status --porcelain | sed 's/^...//' | sort > /tmp/update-tools-post.txt
   # Paths the installer actually changed = post minus pre:
   comm -13 /tmp/update-tools-pre.txt /tmp/update-tools-post.txt > /tmp/update-tools-changed.txt
   # Stage ONLY those paths — never `git add -A`:
   git -C "$LAND" add -- $(cat /tmp/update-tools-changed.txt)
   ```

   Stage **only** those paths — the block's last line — never
   `git add -A`. If `/tmp/update-tools-changed.txt` is empty the installer was
   a no-op (that `add` then stages nothing) — report "already current" and
   skip the commit for that tool.

   **This recipe is unchanged whether step 4 ran a resync or a full installer
   re-run for a `layout_version` bump** — `post − pre` captures whatever the
   installer actually touched either way, moved/new/rewired files included; a
   real Repo Skills `layout_version` re-run staged 39 files this way with no
   change to the recipe itself.

2. **Cross-check the flagged set before committing.** Staging is the last point
   at which a dropped repo-local patch is still cheap to recover, so show the
   per-file diffstat and the net line delta of everything the installer
   touched:

   ```bash
   git -C "$LAND" diff --stat --cached -- $(cat /tmp/update-tools-changed.txt)
   # Net line delta per changed file (added - removed), most-negative first —
   # a resync that dropped a local patch shows up as a large negative number:
   git -C "$LAND" diff --numstat --cached -- $(cat /tmp/update-tools-changed.txt) \
     | awk '{printf "%+d\t%s\n", $(1) - $(2), $(3)}' | sort -n
   ```

   **Any file from step 4's `LOCAL MODIFICATIONS` set whose net delta is
   negative must be called out by name in the landing summary** — e.g.
   `roles/guide.md: -81 lines — flagged local modification was overwritten;
   re-apply before committing`. Never let it land silently. If the operator
   chose *apply and re-patch*, re-apply the patch **now**, before the commit,
   and re-run the two commands above until that file is no longer
   net-negative; if the patch will not re-apply cleanly, stop and report
   rather than committing the loss.

   A net-negative file that was **not** in the flagged set is normally a
   genuine upstream trim — mention it in the summary, but it needs no action.
   If step 4 flagged nothing, say so explicitly ("no repo-local modifications
   flagged") so the absence is a reported result rather than an unasked
   question.

3. **Commit + land on the checkout step 4 selected — without ever committing
   straight to the default branch.**

   A confirmed bump is safe to fast-forward-merge into *local* `$DEFAULT` on an
   unprotected repo (the `default` shape, unchanged below). But when
   `<this-repo>`'s default branch carries a PR-required ruleset or legacy
   branch protection, that local merge is a dead end: the resulting commit
   cannot be pushed straight to `$DEFAULT`, and the only way out by hand is to
   cherry-pick it onto a fresh branch off `origin/$DEFAULT`, open a PR, and
   reset local `$DEFAULT` afterwards (repo#530). That is why step 4 selected
   the checkout *before* the update ran: on the `tooling` shape the updater,
   the footprint snapshot and the commit all happen in the worktree, so
   neither local `$DEFAULT` nor the feature branch the run started on is ever
   written to. Exactly one of the three blocks below fires, keyed on
   `$LAND_SHAPE`:

   ```bash
   MSG="chore(tooling): update <tool> <old>→<new>"
   # Commit-drift update (version identical on both sides): <old>→<new> would
   # read "0.9.0→0.9.0" and say nothing. Use the installed commits instead:
   #   chore(tooling): update <tool> 0.9.0 (abc1234→def5678)
   #
   # Loom is the exception — use its own recognized subject (see below):
   #   MSG="chore(loom): resync installed Loom to v<new>"
   ```

   **Loom's commit subject is not negotiable.** Loom's
   `resync-installed.sh` local-divergence guard trusts an installed file only
   when its last commit subject matches `RESYNC_COMMIT_SUBJECT_RE`, and the
   generic `chore(tooling): update …` subject does not match. Commit a Loom
   update with a subject that does, and every other tool keeps the generic one:

   | Tool | `$MSG` |
   |------|--------|
   | Loom | `chore(loom): resync installed Loom to v<new>` |
   | Repo Skills, Anvil, kicad-tools | `chore(tooling): update <tool> <old>→<new>` |

   `<new>` must be a plain `X.Y.Z` — the regex is end-anchored, so nothing but
   an optional ` (#N)` may follow it. This also covers the commit-drift case:
   if Loom's version is identical on both sides, still emit the `v<new>` form,
   because the regex has no sha form. (Companion issue proposing a
   content-based guard: rjwalters/loom#12618.)

   **Shape `default` — unprotected, and on the default branch — the original
   flow, unchanged:**

   ```bash
   if [ "$LAND_SHAPE" = "default" ]; then
     # On the default branch, and it takes a plain push: commit on a
     # short-lived branch, then fast-forward merge it in — lands on the
     # default branch without a straight-to-main commit.
     tmp="tooling/update-<tool>-<new>"
     git -C "$LAND" checkout -b "$tmp"
     git -C "$LAND" commit -m "$MSG"
     git -C "$LAND" checkout "$DEFAULT"
     git -C "$LAND" merge --ff-only "$tmp"
     git -C "$LAND" branch -d "$tmp"
   fi
   ```

   **Shape `feature` — on a feature branch, and no `--branch` was passed:**

   ```bash
   if [ "$LAND_SHAPE" = "feature" ]; then
     # Commit here and report where it landed — do NOT switch branches
     # mid-session and disturb the user's working state.
     git -C "$LAND" commit -m "$MSG"
     echo "Landed the update on '$CUR' (not '$DEFAULT') — you are on a feature branch."
   fi
   ```

   An explicit `--branch` never reaches this block: step 4 routed it to the
   `tooling` shape whatever the current branch is (repo#1404).

   **Shape `tooling` — the default branch is protected, or `--branch` forced
   it from either branch:**

   ```bash
   if [ "$LAND_SHAPE" = "tooling" ]; then
     git -C "$LAND" commit -m "$MSG"
     echo "Landed on '$BRANCH' in $LAND instead of '$CUR' ($PROTECTION_SOURCE)."
   fi
   ```

   Fast-forward-merging into local `$DEFAULT` here would be worse than useless
   — the commit would exist only where the operator cannot push it, and
   recovering means exactly the manual cherry-pick-and-reset repo#530
   describes. Skipping straight to a branch avoids ever creating that
   unpushable commit.

   **Pushing the `tooling/…` branch and opening the PR happens only on
   explicit operator confirmation — never automatically:**

   ```bash
   # $BRANCH here is the name re-derived from $WT in step 4 — the actual local
   # branch — so this pushes the right refspec on both worktree paths. Using
   # the requested `tooling/update-…` name on the worktree.sh path would fail
   # with `src refspec … does not match any`, since the branch there is
   # `feature/tooling/update-…`.
   git -C "$WT" push -u origin "$BRANCH"
   gh pr create --head "$BRANCH" --base "$DEFAULT" --title "$MSG" \
     --body "Automated tool bump via /repo:update-tools (Safety Rule 5 carve-out)."
   ```

   This is a **narrow carve-out of Safety Rule 5** ("never push"), scoped to
   the `tooling/…` branch alone, confirmed by the operator each time — not a
   repeal of the rule. Rule 5's prohibition on pushing `$DEFAULT` itself is
   unchanged: nothing in this path ever pushes `$DEFAULT`, protected or not.

4. **Report** the resulting commit (`git -C "$LAND" log --oneline -1`), the
   flagged-set outcome from item 2, which `$LAND_SHAPE` was taken and why
   (`default` / `feature` / `tooling` — on `tooling`, quote
   `$PROTECTION_SOURCE` as the detector set it, e.g. "ruleset rule(s):
   pull_request", and name `$BRANCH`, the branch actually landed on, which
   the `worktree.sh` path `feature/`-prefixes), and — for the two shapes that
   stop at a local commit (`default`, `feature`) — a reminder that it has
   **not** been pushed (run `git push` explicitly to share it). The `tooling`
   shape's PR, once opened, is already shared; report its URL instead of a
   push reminder.

## Safety Rules

1. **Never update without confirmation** — show installed → latest per tool
   first, including commit-drift tools, whose prompt shows installed commit →
   source `origin/HEAD` rather than a version bump. The same prompt must name
   every repo-local modification the resync would overwrite (step 4's
   `LOCAL MODIFICATIONS` block) — an operator cannot consent to losing a patch
   they were never shown. **Never pass `install-anvil.sh --force` on your own
   initiative** to close a frozen-component row (step 4): it is global, not
   per-skill, and has no undo — report the trade-off and the `diff -ru` preview
   and let the operator choose
2. **Always use the tool's own installer or update mechanism** — where a tool
   ships a dedicated non-destructive updater (e.g. Loom's
   `.loom/scripts/resync-installed.sh`), prefer it over re-running the
   installer for ordinary content drift. A `layout_version` bump needs the
   installer re-run regardless (step 4) — that re-run is a safe, idempotent
   update for Repo Skills, Anvil, and kicad-tools; only Loom's
   `--confirm-reinstall` flag is the genuinely destructive fallback, so
   "installer re-run" and "destructive" are not synonyms across tools. Either
   way, never hand-copy files — the installer/updater owns the write
   footprint and marker blocks, and hand-copying breaks reinstall idempotency
3. **Never resolve source-repo git problems silently** (diverged clone, dirty
   tree) — report and skip
4. **Land the update, don't just stage it** — by default commit the installer's
   changes and land them on the default branch with a per-tool
   `chore(tooling): update <tool> <old>→<new>` message (Loom instead uses
   `chore(loom): resync installed Loom to v<new>`, the subject its resync guard
   recognizes — see step 5). Stage **only** the paths
   the installer actually changed — never fold a pre-existing dirty working tree
   into the update commit. `--no-commit` / `--stage-only` restores the old
   leave-it-uncommitted-for-review behavior.
5. **Never push** — landing on the local default branch is reversible; pushing is
   outward-facing and stays a separate, explicit action the user runs themselves.
   **This has one narrow, explicit carve-out**, not a repeal: when step 4's
   landing-checkout selection finds `<this-repo>`'s own default branch is
   PR-protected (or `--branch` forces that path, from any branch), landing on
   *local* `$DEFAULT` is not just
   "also outward-facing" — it is actively unpushable, because the operator
   would still have to push it and the ruleset would reject that push exactly
   as it would reject this command doing so. In that case, and only that case,
   the update is applied there and step 5 commits on a
   `tooling/update-<tool>-<new>` branch instead
   (`feature/tooling/update-<tool>-<new>` when `worktree.sh` created it — it
   prefixes custom branch names) and may
   push *that branch* (never `$DEFAULT`) to open a PR, still gated on explicit
   operator confirmation each time. Every other rule above, and this rule's
   prohibition on pushing `$DEFAULT` itself, are unchanged.
