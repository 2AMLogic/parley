"""The order between recording a withdrawal and making a release public.

Both take a lock on the withdrawal list itself. A publish holds a shared lock from its last read
of the list until the Hub has answered the public commit request. ``record`` takes an exclusive
one. So a withdrawal is either on the list before that read, and stops the publish, or is
recorded after the request has ended. A program or editor that writes the list without the lock
is not ordered in this way.
"""

from __future__ import annotations

import fcntl
import os
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import IO

from release.gates import SPEAKER_CODE, excluded_codes


@contextmanager
def locked(path: Path, *, exclusive: bool = False) -> Iterator[IO[bytes]]:
    """The withdrawal list at ``path``, open and locked. It must already exist."""
    with Path(path).open("r+b" if exclusive else "rb") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
        yield handle


def record(path: Path, codes: Sequence[str]) -> list[str]:
    """Add ``codes`` to the list at ``path``, waiting for a public commit request in progress.

    Returns why nothing was added. A list that is missing or holds a bad line is left as it is.
    """
    if bad := [code for code in codes if not SPEAKER_CODE.fullmatch(code)]:
        return [f"{code!r} is not a speaker code" for code in bad]
    try:
        with locked(path, exclusive=True) as handle:
            listed, problems = excluded_codes(path)
            if problems:
                return problems
            new = [code for code in dict.fromkeys(codes) if code not in listed]
            if new:
                content = handle.read()
                if content and not content.endswith(b"\n"):
                    handle.write(b"\n")
                handle.write("".join(f"{code}\n" for code in new).encode())
                handle.flush()
                os.fsync(handle.fileno())
    except OSError as error:
        return [f"{path}: cannot record the withdrawal: {error}"]
    return []
