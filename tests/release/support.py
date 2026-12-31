"""The committed example with generated audio, screened, and the arguments the build takes."""

import contextlib
import io
import shutil
import subprocess
from pathlib import Path

from release.__main__ import main
from screening.screen import screen_release
from tests.screening.support import (
    kept,
    read_json,
    samples,
    session,
    write_audio,
    write_fills,
    write_json,
    write_release,
)
from tests.sources.support import write_register

REPO = Path(__file__).resolve().parents[2]
EXAMPLE = REPO / "schema" / "examples" / "release"
SESSION = "sessions/SE0001.json"
REFERENCE = {"status": "reviewed", "by": "R0008"}
OUT = "release"


def example(root, *, test_split=False, rates=None):
    """Write the example release under ``root/originals``, its tracks given generated audio.

    With ``test_split``, its one session is in the test split, its texts fit to be references.
    ``rates`` writes a track at another sample rate than its record says, for the same length;
    each is by track id. Returns ``(originals, state, fills)``: the first is written, with a saved
    fill beside it, and the other two are where screening goes.
    """
    originals = Path(root) / "originals"
    shutil.copytree(EXAMPLE, originals)
    record = read_json(originals / SESSION)
    for track in record["tracks"]:
        rate = (rates or {}).get(track["id"], track["sample_rate"])
        data = samples(record, track["id"])
        if rate != track["sample_rate"]:
            data = data[: int(track["duration"] * rate)]
        write_audio(originals / track["audio"], data, rate)
    if test_split:
        _to_test_split(originals)
    fill = kept()
    fill["card"] = read_json(originals / SESSION)["scenario_id"]
    write_json(Path(root) / "fills" / "SE0001.json", fill)
    return originals, Path(root) / "state", Path(root) / "fills"


def _to_test_split(originals):
    session = read_json(originals / SESSION)
    session["split"] = "test"
    for speaker in session["speakers"]:
        speaker["split"] = "test"
    first = session["segments"][0]
    first["transcript"]["provenance"] = ["human:R0007"]
    first["transcript"]["review"] = REFERENCE
    first["translation"]["review"] = REFERENCE
    write_json(originals / SESSION, session)
    for code in ("S0001", "S0002"):
        path = originals / "speakers" / f"{code}.json"
        write_json(path, read_json(path) | {"split": "test"})
    manifest = read_json(originals / "manifest.json")
    manifest["items"][0]["split"] = "test"
    write_json(originals / "manifest.json", manifest)


def screen(originals, state, fills):
    """Screen the example; its texts hold nothing the screen flags, so nothing is decided."""
    assert screen_release(originals, state, fills) == []


def withdrawn(root, codes=()):
    """A withdrawal list at ``root/withdrawn.txt`` naming ``codes``, one speaker code per line."""
    path = Path(root) / "withdrawn.txt"
    path.write_text("".join(f"{code}\n" for code in codes), encoding="utf-8")
    return path


def arguments(root, *, out=OUT, register=None, **options):
    """``(arguments, withdrawal list)``: the screened example under ``root``, into ``root/out``.

    ``register`` is the repository the build reads, ``REPO`` unless given. The other options go to
    ``example``.
    """
    originals, state, fills = example(root, **options)
    screen(originals, state, fills)
    return build_arguments(root, originals, state, fills, out=out, register=register)


def build_arguments(root, originals, state, fills, *, out=OUT, excluded=None, register=None):
    """``(arguments, withdrawal list)``: the screened ``originals`` built into ``root/out``."""
    if excluded is None:
        excluded = withdrawn(root)
    args = [
        "build",
        originals,
        "--state",
        state,
        "--fills",
        fills,
        "--excluded",
        excluded,
        "--out",
        Path(root) / out,
        "--root",
        register or REPO,
    ]
    return args, excluded


def flagged(root):
    """``(arguments, withdrawal list)`` for a screened release whose two phone flags are open."""
    originals = write_release(Path(root) / "originals", [session()])
    fills = write_fills(root, {"SE0001": kept()})
    state = Path(root) / "state"
    assert screen_release(originals, state, fills) == []
    return build_arguments(root, originals, state, fills)


def files(root):
    return sorted(
        path.relative_to(root).as_posix() for path in Path(root).rglob("*") if path.is_file()
    )


def leftovers(root):
    """The staging directories a build left under ``root``; a finished build leaves none."""
    return sorted(path.name for path in Path(root).glob(f".{OUT}.*"))


def register_root(root):
    """A repository root holding the tests' small register and the licence texts."""
    shutil.copytree(REPO / "LICENSES", Path(root) / "LICENSES")
    write_register(root)
    return Path(root)


def git(*args, root=None):
    """Run ``git`` with a test identity, in ``root`` or in a new repository; what it printed."""
    command = ["git", "-c", "user.name=Parley tests", "-c", "user.email=tests@example.invalid"]
    command += ["-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null"]
    command += ["-C", str(root)] if root is not None else []
    return subprocess.run(
        command + list(args), check=True, capture_output=True, text=True
    ).stdout.strip()


def repository(root, message="the test repository"):
    """A git repository at ``root`` with the tests' register and the licence texts, in one commit.

    ``message`` makes the commit another one: two of these built in one second hold the same
    commit otherwise, since their trees and times are the same.
    """
    register_root(root)
    git("init", "-q", "-b", "main", root=root)
    git("add", "-A", root=root)
    git("commit", "-q", "-m", message, root=root)
    return Path(root)


def remote(root, name="origin"):
    """A bare repository beside ``root`` that it pushes to and fetches from as ``name``."""
    path = Path(root).parent / f"{Path(root).name}-{name}.git"
    git("init", "-q", "--bare", "-b", "main", str(path))
    git("remote", "add", name, str(path), root=root)
    return path


def built(root, *, repo=None):
    """A release built from the example into ``root/out``: ``(repository, release, list)``.

    The build reads ``repo``, a git repository made by ``repository``, so that its pass record
    names a commit that a publish can tag.
    """
    repo = repo or repository(Path(root) / "repository")
    args, excluded = arguments(Path(root) / "data", register=repo)
    with contextlib.redirect_stdout(io.StringIO()):
        assert main([str(arg) for arg in args]) == 0
    return repo, Path(root) / "data" / OUT, excluded
