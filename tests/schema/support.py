"""The committed example release and failing fixture, and helpers that change a copy of them."""

import copy
import json
import shutil
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
EXAMPLE = REPO / "schema" / "examples" / "release"
TWO_SPLITS = REPO / "schema" / "fixtures" / "speaker-in-two-splits"


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write(root, relative, document):
    """Write ``document`` as JSON at ``relative`` under ``root``, creating its directories."""
    path = Path(root) / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def label(path):
    """The name the checker gives a file: relative to the working directory when it is inside it."""
    path = Path(path)
    if path.is_relative_to(Path.cwd()):
        return str(path.relative_to(Path.cwd()))
    return str(path)


def example(relative):
    return read(EXAMPLE / relative)


def release(root):
    """Copy the example release into ``root`` and return its manifest."""
    shutil.copytree(EXAMPLE, root)
    return Path(root) / "manifest.json"


def at(document, path):
    """The value at ``path``, a list of keys and indexes such as ``("speakers", 0, "code")``."""
    for step in path:
        document = document[step]
    return document


def changed(document, *mutations):
    """A copy of ``document`` with the ``(path, value)`` pairs in ``mutations`` written into it."""
    copied = copy.deepcopy(document)
    for path, value in mutations:
        at(copied, path[:-1])[path[-1]] = value
    return copied


def without(document, path, field):
    """A deep copy of ``document`` with ``field`` removed from the object at ``path``."""
    copied = copy.deepcopy(document)
    del at(copied, path)[field]
    return copied


def json_path(path):
    """The location of ``path`` in a document, as the checker writes it: ``$.items[0].split``."""
    return "$" + "".join(f"[{step}]" if isinstance(step, int) else f".{step}" for step in path)
