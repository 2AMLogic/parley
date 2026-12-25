"""Back-translation: our own model turns accepted monolingual text into synthetic pairs.

The manifest naming the monolingual text has to pass the licence gate, and only a checkpoint this
pipeline trained may be used (CLAUDE.md rule 3: no outside model's output enters the data). The
pairs come with a provenance record and a manifest that names the source for the gate to read.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import torch
import yaml

from training.mt import data, vocabulary
from training.mt.common import MtError, register_root, sha256_file, write_json
from training.mt.config import gate, load_documents
from training.mt.synthetic import MANIFEST_FILE, PAIRS_FILE, PROVENANCE_FILE
from training.mt.translate import Translator

LANGUAGES = ("en", "es")


def read_manifest(path: Path) -> dict[str, Any]:
    """The monolingual text a manifest describes: its source id, language and files."""
    documents = load_documents(path)
    gate(path, documents, register_root(path.parent))
    if len(documents) != 1 or not isinstance(documents[0][1], dict):
        raise MtError(f"{path} must hold exactly one YAML document")
    manifest = documents[0][1]
    source, language, files = (
        manifest.get("source"),
        manifest.get("language"),
        manifest.get("files"),
    )
    if not isinstance(source, str) or not source.strip():
        raise MtError(f"{path} must name the text's source id under 'source'")
    if language not in LANGUAGES:
        raise MtError(f"{path}: 'language' must be one of {', '.join(LANGUAGES)}, not {language!r}")
    if (
        not isinstance(files, list)
        or not files
        or not all(isinstance(f, str) and f.strip() for f in files)
    ):
        raise MtError(f"{path}: 'files' must list at least one text file, one sentence per line")
    return {
        "source": source,
        "language": language,
        "files": [path.parent / name for name in files],
    }


def backtranslate(
    checkpoint: Path,
    manifest_path: Path,
    out_dir: Path,
    *,
    device_name: str | None = None,
    batch_sentences: int = 32,
) -> dict[str, Any]:
    """Write ``pairs.tsv`` (synthetic, then original), its provenance and manifest.

    The checkpoint has to translate out of the text's language: the model reads the text as its
    source and writes the synthetic side, so the pairs train the reverse of the checkpoint's
    direction. Text longer than the model's token limit is left out: the model would translate
    only its start, and the pair would be misaligned.
    """
    manifest = read_manifest(manifest_path)
    device = torch.device(device_name or ("cuda" if torch.cuda.is_available() else "cpu"))
    translator = Translator.from_checkpoint(checkpoint, device)
    config = translator.config
    language = manifest["language"]
    if language != config.src:
        raise MtError(
            f"{checkpoint.name} translates {config.src} into {config.tgt}; back-translating "
            f"{language} text needs a model whose source language is {language}"
        )
    lines: list[str] = []
    inputs = []
    for file in manifest["files"]:
        text = [data.normalize(line) for line in file.read_text(encoding="utf-8").splitlines()]
        kept = [sentence for sentence in text if sentence]
        inputs.append(
            {"file": file.name, "sha256": sha256_file(file), "lines": len(text), "used": len(kept)}
        )
        lines.extend(kept)
    # One token over the limit is enough to tell a sentence that fits from one that is cut.
    encoded = vocabulary.encode(translator.tokenizer, lines, translator.max_tokens + 1)
    fitting = [
        sentence
        for sentence, ids in zip(lines, encoded, strict=True)
        if len(ids) <= translator.max_tokens
    ]
    # A translation may hold a tab or a newline, which would break the line it is written on.
    synthetic = [data.normalize(text) for text in translator(fitting, batch_sentences)]
    # The model's own synthetic pairs carry their generator's sources down the chain.
    earlier = translator.state["run"].get("synthetic", {}).get("trained_on", [])
    out_dir.mkdir(parents=True, exist_ok=True)
    pairs = out_dir / PAIRS_FILE
    pairs.write_text(
        "".join(
            f"{translation}\t{sentence}\n"
            for translation, sentence in zip(synthetic, fitting, strict=True)
        ),
        encoding="utf-8",
    )
    provenance: dict[str, Any] = {
        "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source": manifest["source"],
        "language": language,
        "synthetic_side": config.tgt,
        "inputs": inputs,
        "pairs": len(fitting),
        "dropped_truncated": len(lines) - len(fitting),
        "model": {
            "run": config.name,
            "checkpoint": checkpoint.name,
            "checkpoint_sha256": sha256_file(checkpoint),
            "trained_on": list(dict.fromkeys([*translator.sources, *earlier])),
        },
        "decoding": "greedy",
        "max_tokens": translator.max_tokens,
        "sha256": {PAIRS_FILE: sha256_file(pairs)},
    }
    write_json(out_dir / PROVENANCE_FILE, provenance)
    described = {
        "name": out_dir.name,
        "direction": f"{config.tgt}-{config.src}",
        "sources": [manifest["source"]],
        "model": {
            "run": config.name,
            "checkpoint_sha256": provenance["model"]["checkpoint_sha256"],
        },
        "files": {"pairs": PAIRS_FILE, "provenance": PROVENANCE_FILE},
    }
    (out_dir / MANIFEST_FILE).write_text(
        yaml.safe_dump(described, sort_keys=False), encoding="utf-8"
    )
    return provenance
