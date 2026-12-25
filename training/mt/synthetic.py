"""Synthetic pairs from back-translation: checked before a run may train on them.

A config names a ``backtranslate`` output directory under ``data.synthetic``. The text behind it
is monolingual, so it is not one of the config's ``sources`` and needs no fetch recipe. Its source
and every source behind the generating model must be accepted (CLAUDE.md rule 2), its pairs must
train the config's direction, and ``pairs.tsv`` must be the file its provenance record describes.
The pairs only ever join the training split.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from sources.check import source_problem
from training.mt.common import MtError, read_json, register_root, sha256_file
from training.mt.config import Config, load_documents, load_register_at

PAIRS_FILE = "pairs.tsv"
PROVENANCE_FILE = "provenance.json"
MANIFEST_FILE = "manifest.yml"


def load(config: Config) -> dict[str, Any] | None:
    """The record of the config's synthetic pairs, or ``None`` when it names none.

    ``MtError`` says why the pairs may not be trained on.
    """
    if config.data["synthetic"] is None:
        return None
    directory = Path(config.data["synthetic"])
    refused = f"the synthetic pairs in {directory} are refused"
    try:
        provenance = read_json(directory / PROVENANCE_FILE)
        documents = load_documents(directory / MANIFEST_FILE)
        digest = sha256_file(directory / PAIRS_FILE)
    except (OSError, ValueError) as error:
        raise MtError(f"{refused}: {error}") from None
    try:
        source = provenance["source"]
        model = provenance["model"]
        trained_on = list(model["trained_on"])
        record = {
            "run": model["run"],
            "checkpoint_sha256": model["checkpoint_sha256"],
            "pairs_sha256": provenance["sha256"][PAIRS_FILE],
        }
    except (KeyError, TypeError):
        raise MtError(f"{refused}: {PROVENANCE_FILE} is incomplete") from None
    if not trained_on:
        raise MtError(f"{refused}: {PROVENANCE_FILE} does not say what the model was trained on")

    root = register_root(config.path.parent if config.path is not None else Path.cwd())
    register = load_register_at(root)
    for what, ref in [
        ("their source", source),
        *(("the generating model's source", ref) for ref in trained_on),
    ]:
        problem = source_problem(register, ref)
        if problem is not None:
            raise MtError(f"{refused}: {what} {problem}")

    manifest = documents[0][1] if len(documents) == 1 else None
    if not isinstance(manifest, dict) or manifest.get("sources") != [source]:
        raise MtError(f"{refused}: {MANIFEST_FILE} must name the source {PROVENANCE_FILE} does")
    direction = config.raw["direction"]
    if manifest.get("direction") != direction:
        raise MtError(
            f"{refused}: their direction is {manifest.get('direction')!r}, "
            f"the config's is {direction!r}"
        )
    if digest != record["pairs_sha256"]:
        raise MtError(f"{refused}: {PAIRS_FILE} does not match the digest in {PROVENANCE_FILE}")
    if not isinstance(provenance.get("max_tokens"), int):
        raise MtError(
            f"{refused}: {PROVENANCE_FILE} records no token limit, so truncated input may be in "
            "them; run backtranslate again"
        )
    return {
        "source": source.strip(),
        "trained_on": trained_on,
        **record,
        "generator_max_tokens": provenance["max_tokens"],
        "generator_dropped_truncated": provenance.get("dropped_truncated", 0),
    }
