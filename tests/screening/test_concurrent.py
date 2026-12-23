"""Two commands that change one session's review record at once both keep what they recorded."""

import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from screening import __main__ as cli
from screening import screen as screen_module
from screening.__main__ import main
from screening.state import CLEARED, MASKED, NO_PICKUP, digest, load_state, locked
from tests.screening.support import (
    DEFAULT_SEGMENTS,
    changed,
    kept,
    session,
    write_fills,
    write_json,
    write_release,
)

ROOT = Path(__file__).resolve().parents[2]
FIRST = "SE0001/SG0001/transcript#0"
SECOND = "SE0001/SG0001/translation#0"
THIRD = "SE0001/SG0003/transcript#0"
FOURTH = "SE0001/SG0003/translation#0"
FOUR_FLAGS = (
    DEFAULT_SEGMENTS[0],
    DEFAULT_SEGMENTS[2]
    | {
        "text": "Great, call 555-0171 on Monday.",
        "translation": "Perfecto, llama al 555-0171 el lunes.",
    },
)
NEW_TEXT = "Gracias. Su receta está lista, llame al 555-0188."
EMAIL_INSTEAD = (
    ("segments", 0, "transcript", "text"),
    "Hi, I'm Ethan Salazar. Write to ethan.salazar@example.invalid if you need me.",
)


def run(*argv):
    return main([str(arg) for arg in argv])


def setup(tmp_path, record=None):
    """A screened release of one session; the paths the commands take."""
    originals = write_release(tmp_path / "originals", [record or session()])
    fills = write_fills(tmp_path, {"SE0001": kept()})
    state = tmp_path / "state"
    assert run("screen", originals, "--state", state, "--fills", fills) == 0
    return originals, fills, state


def decision(state, target, disposition, reviewer="R0007", *options):
    """A command that records one decision, to run later."""
    return lambda: run(
        "resolve", target, "--as", disposition, "--reviewer", reviewer, "--state", state, *options
    )


def rescreen(originals, fills, state):
    """A command that screens the release again, to run later."""
    return lambda: run("screen", originals, "--state", state, "--fills", fills)


def overlapped(monkeypatch, module, name, first, second):
    """Run ``first`` until it has read the record and not yet saved it, then ``second`` beside it.

    ``first`` stops on its return from ``module.name``, which it calls inside its update of the
    record. Returns both exit codes, and whether ``second`` finished while ``first`` stood there:
    if it did, it wrote a record that ``first`` goes on to replace with what it read before.
    """
    real = getattr(module, name)
    reached, resume = threading.Event(), threading.Event()

    def stopping(*args, **kwargs):
        result = real(*args, **kwargs)
        if threading.current_thread().name == "first":
            reached.set()
            resume.wait(30)
        return result

    monkeypatch.setattr(module, name, stopping)
    codes = {}

    def record(label, command):
        codes[label] = command()

    threads = [
        threading.Thread(name=label, target=record, args=(label, command))
        for label, command in (("first", first), ("second", second))
    ]
    threads[0].start()
    assert reached.wait(30)
    threads[1].start()
    threads[1].join(0.5)
    overtook = not threads[1].is_alive()
    resume.set()
    for thread in threads:
        thread.join(30)
    return codes["first"], codes["second"], overtook


class TestTwoDecisions:
    def test_two_reviewers_deciding_different_flags_both_keep_their_decisions(
        self, tmp_path, monkeypatch
    ):
        _, _, state = setup(tmp_path)

        outcome = overlapped(
            monkeypatch,
            cli,
            "load_state",
            decision(state, FIRST, "cleared", "R0007"),
            decision(state, SECOND, "masked", "R0008", "--partner-none"),
        )

        assert outcome == (0, 0, False)
        record = load_state(state / "SE0001.json")
        assert [(f.id, f.disposition, f.by) for f in record.flags] == [
            (FIRST, CLEARED, "R0007"),
            (SECOND, MASKED, "R0008"),
        ]
        assert record.partners["SG0001"].mode == NO_PICKUP

    def test_separate_commands_wait_for_the_lock_and_every_decision_is_kept(self, tmp_path):
        _, _, state = setup(tmp_path, session(specs=FOUR_FLAGS))
        flags = (FIRST, SECOND, THIRD, FOURTH)

        with locked(state / "SE0001.json"):
            commands = [
                subprocess.Popen(
                    [sys.executable, "-m", "screening", "resolve", flag]
                    + ["--as", "cleared", "--reviewer", f"R000{number}", "--state", str(state)],
                    cwd=ROOT,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                for number, flag in enumerate(flags, start=1)
            ]
            time.sleep(1.0)
            assert [command.poll() for command in commands] == [None] * 4
        finished = [command.communicate(timeout=120) for command in commands]

        assert [command.returncode for command in commands] == [0] * 4, finished
        assert [(f.id, f.disposition, f.by) for f in load_state(state / "SE0001.json").flags] == [
            (flag, CLEARED, f"R000{number}") for number, flag in enumerate(flags, start=1)
        ]


class TestADecisionAndAScreen:
    """A screen replaces the whole record, so it must not run over a decision made meanwhile."""

    def edited(self, tmp_path, *mutations):
        originals, fills, state = setup(tmp_path)
        edits = mutations or ((("segments", 1, "transcript", "text"), NEW_TEXT),)
        write_json(originals / "sessions" / "SE0001.json", changed(session(), *edits))
        return originals, fills, state

    def test_an_exclusion_recorded_while_a_screen_runs_survives_it(self, tmp_path, monkeypatch):
        originals, fills, state = self.edited(tmp_path)

        outcome = overlapped(
            monkeypatch,
            screen_module,
            "screen_session",
            rescreen(originals, fills, state),
            decision(state, "SE0001", "excluded"),
        )

        assert outcome == (0, 0, False)
        record = load_state(state / "SE0001.json")
        assert record.exclusion.by == "R0007"
        assert record.fields["SG0002"]["transcript"] == digest(NEW_TEXT)

    def test_a_screen_that_waits_for_an_exclusion_carries_it(self, tmp_path, monkeypatch):
        originals, fills, state = self.edited(tmp_path)

        outcome = overlapped(
            monkeypatch,
            cli,
            "load_state",
            decision(state, "SE0001", "excluded"),
            rescreen(originals, fills, state),
        )

        assert outcome == (0, 0, False)
        record = load_state(state / "SE0001.json")
        assert record.exclusion.by == "R0007"
        assert record.fields["SG0002"]["transcript"] == digest(NEW_TEXT)

    @pytest.mark.parametrize("screen_first", [True, False])
    def test_a_decision_on_a_flag_the_screen_keeps_is_kept_with_the_new_screen(
        self, tmp_path, monkeypatch, screen_first
    ):
        originals, fills, state = self.edited(tmp_path)
        screen, decide = rescreen(originals, fills, state), decision(state, FIRST, "cleared")
        held = (screen_module, "screen_session") if screen_first else (cli, "load_state")
        commands = (screen, decide) if screen_first else (decide, screen)

        outcome = overlapped(monkeypatch, *held, *commands)

        assert outcome == (0, 0, False)
        record = load_state(state / "SE0001.json")
        assert [(f.id, f.disposition) for f in record.flags_of("SG0001")] == [
            (FIRST, CLEARED),
            (SECOND, None),
        ]
        assert record.fields["SG0002"]["transcript"] == digest(NEW_TEXT)

    def test_a_decision_on_a_flag_the_running_screen_replaces_decides_nothing(
        self, tmp_path, monkeypatch, capsys
    ):
        originals, fills, state = self.edited(tmp_path, EMAIL_INSTEAD)

        outcome = overlapped(
            monkeypatch,
            screen_module,
            "screen_session",
            rescreen(originals, fills, state),
            decision(state, FIRST, "cleared"),
        )

        assert outcome == (0, 1, False)
        assert "list the flags again" in capsys.readouterr().err
        replacement = load_state(state / "SE0001.json").flags[0]
        assert (replacement.id, replacement.category, replacement.disposition) == (
            "SE0001/SG0001/transcript#1",
            "email",
            None,
        )
