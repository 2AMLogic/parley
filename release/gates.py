"""The gates a built release passes before it may be published, each an existing check."""

from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import soundfile as sf

from schema.check import check_manifests
from screening.records import read_manifest, session_records
from screening.release import check_release
from sources.check import check as check_sources
from sources.check import source_problem
from sources.register import Register

SCHEMA = "schema"
SCREENING = "screening"
SOURCES = "sources"
WITHDRAWALS = "withdrawals"
AUDIO = "audio"
GATES = (SCHEMA, SCREENING, SOURCES, WITHDRAWALS, AUDIO)

MANIFEST = "manifest.json"
SPEAKER_CODE = re.compile(r"S[0-9]{4}")
SPEAKER_IN_TEXT = re.compile(rf"(?<!\w){SPEAKER_CODE.pattern}(?!\w)")
AUDIO_SUFFIXES = (".flac", ".wav")
CONTAINERS = {"flac": ("FLAC",), "wav": ("WAV", "WAVEX", "RF64")}
MILLISECOND = 0.001

Found = tuple[str, str]


def run(
    release: Path,
    *,
    originals: Path,
    state_dir: Path,
    fills_dir: Path | None,
    root: Path,
    register: Register | None,
    sources: Sequence[str],
    earlier: Sequence[Path],
    excluded: Path,
) -> list[Found]:
    """Every problem the gates find in the built ``release``, each with the gate that found it.

    Each gate runs whatever the others found. ``register`` is the register at ``root``, or
    ``None`` when it could not be read, which the sources gate reports.
    """
    found = (
        (SCHEMA, schema_problems(release, earlier)),
        (SCREENING, screening_problems(release, originals, state_dir, fills_dir)),
        (SOURCES, sources_problems(root, release, register, sources)),
        (WITHDRAWALS, withdrawals_problems(release, excluded)),
        (AUDIO, audio_problems(release)),
    )
    return [(gate, problem) for gate, problems in found for problem in problems]


def manifest_of(release: Path) -> Path:
    """The manifest of a release given by its directory; a file is the manifest itself."""
    release = Path(release)
    return release if release.is_file() else release / MANIFEST


def schema_problems(release: Path, earlier: Sequence[Path]) -> list[str]:
    """``schema.check.check_manifests`` on the release, together with each earlier published one.

    Checked together, a speaker cannot change split between releases, and two releases of one
    name and version must hold the same test set.
    """
    return check_manifests(
        [Path(release) / MANIFEST, *(manifest_of(one) for one in earlier)]
    ).problems


def screening_problems(
    release: Path, originals: Path, state_dir: Path, fills_dir: Path | None
) -> list[str]:
    """``screening.release.check_release``: nothing unscreened, unresolved or altered gets out."""
    return check_release(Path(release), Path(originals), Path(state_dir), fills_dir)


def sources_problems(
    root: Path,
    release: Path,
    register: Register | None,
    sources: Sequence[str],
) -> list[str]:
    """``sources.check`` over the repository and the release, then each source named for it.

    A release manifest cannot name a source, so the sources that apply to the release are
    judged one at a time with ``sources.check.source_problem``.
    """
    problems = check_sources(Path(root), [Path(release)]).problems
    if register is None:
        return problems
    return problems + [
        f"--source {ref}: {problem}"
        for ref in sources
        if (problem := source_problem(register, ref)) is not None
    ]


def excluded_codes(path: Path) -> tuple[list[str], list[str]]:
    """The speaker codes on the withdrawal list at ``path``, and why it or a line is unusable.

    A list holds one speaker code per line; blank lines are nothing, and an empty list withdraws
    nobody. Anything else on a line is reported, and the build fails on it: a mistyped code must
    not pass for a speaker who did not withdraw.
    """
    path = Path(path)
    if not path.exists():
        return [], [f"{path}: not found"]
    if not path.is_file():
        return [], [f"{path}: is not a file"]
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as error:
        return [], [f"{path}: cannot be read: {error}"]
    codes, problems = [], []
    for number, line in enumerate(lines, start=1):
        code = line.strip()
        if not code:
            continue
        if SPEAKER_CODE.fullmatch(code):
            codes.append(code)
        else:
            problems.append(f"{path}:{number}: {code!r} is not a speaker code")
    return codes, problems


def withdrawals_problems(release: Path, excluded: Path) -> list[str]:
    """Every file of ``release`` in which a speaker code on the withdrawal list appears.

    The list is compared with the whole release, not only with the sessions: the copy also
    carries a speaker record for a speaker whose sessions were all left out.
    """
    codes, problems = excluded_codes(excluded)
    if not codes:
        return problems
    return problems + withdrawn_in(speaker_index(release), codes)


def speaker_index(release: Path) -> tuple[dict[str, list[str]], list[str]]:
    """Each speaker code in ``release`` with the files it appears in, and what cannot be read.

    A release that does not change can be indexed once, so that comparing it with the
    withdrawal list afterwards takes no walk through its files.
    """
    release = Path(release)
    found: dict[str, list[str]] = {}
    problems = []
    for path in sorted(release.rglob("*")):
        if path.is_symlink() or not path.is_file() or path.suffix.lower() in AUDIO_SUFFIXES:
            continue
        where = path.relative_to(release).as_posix()
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError as error:
            problems.append(f"{where}: cannot be read: {error}")
            continue
        for code in sorted(set(SPEAKER_IN_TEXT.findall(f"{where}\n{text}"))):
            found.setdefault(code, []).append(where)
    return found, problems


def withdrawn_in(index: tuple[dict[str, list[str]], list[str]], codes: Sequence[str]) -> list[str]:
    """What stops a release with this ``speaker_index`` when ``codes`` have withdrawn."""
    found, unreadable = index
    present = sorted((where, code) for code in set(codes) for where in found.get(code, []))
    return [*unreadable, *(f"{code}: {where}" for where, code in present)]


def audio_problems(release: Path) -> list[str]:
    """That the audio each track names is there, and is the audio the track describes.

    The dataset check reads records alone, so it is here that a missing, unreadable, resampled,
    re-encoded or shortened track is caught.
    """
    manifest, problem = read_manifest(Path(release))
    if problem:
        return [problem]
    problems = []
    for _, record, problem in session_records(release, manifest):
        if problem:
            problems.append(problem)
            continue
        for track in record["tracks"]:
            problems.extend(_track_problems(release, track))
    return problems


def _track_problems(release: Path, track: dict[str, Any]) -> list[str]:
    path = Path(release) / track["audio"]
    if not path.is_file():
        return [f"{track['audio']}: not found"]
    try:
        with sf.SoundFile(str(path)) as handle:
            container, rate, channels, frames = (
                handle.format,
                handle.samplerate,
                handle.channels,
                handle.frames,
            )
    except RuntimeError as error:
        return [f"{track['audio']}: cannot be read: {error}"]
    codec = track.get("codec")
    if not isinstance(codec, str):
        return [f"{track['audio']}: its track does not say codec"]
    if container not in CONTAINERS.get(codec, ()):
        return [f"{track['audio']}: holds {container} audio, but its track says {codec}"]
    problems = []
    if rate != track["sample_rate"]:
        problems.append(
            f"{track['audio']}: {rate} samples per second, but its track says "
            f"{track['sample_rate']}"
        )
    said = track.get("channels")
    if said is None:
        problems.append(f"{track['audio']}: its track does not say channels")
    elif channels != said:
        problems.append(f"{track['audio']}: {channels} channels, but its track says {said}")
    length = frames / rate
    if abs(length - track["duration"]) > MILLISECOND:
        problems.append(
            f"{track['audio']}: lasts {length:.3f} s, but its track says {track['duration']} s"
        )
    return problems
