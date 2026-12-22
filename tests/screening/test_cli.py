"""The command line screens a release, lists and resolves flags, applies decisions, checks it."""

import json

import pytest

from screening import state as state_module
from screening.__main__ import main
from screening.state import CLEARED, MASKED, NO_PICKUP, OFFSET, load_state, locked
from tests.screening.support import (
    DEFAULT_SEGMENTS,
    changed,
    kept,
    read_audio,
    read_json,
    session,
    write_fills,
    write_json,
    write_release,
)

FIRST = "SE0001/SG0001/transcript#0"
SECOND = "SE0001/SG0001/translation#0"
HELD = "SE0001/SG0001/audio#0"
PHONE = '"555-0164"'
REPLACEMENT = "SE0001/SG0001/transcript#1"
EMAIL = '"ethan.salazar@example.invalid"'
EMAIL_INSTEAD = (
    ("segments", 0, "transcript", "text"),
    "Hi, I'm Ethan Salazar. Write to ethan.salazar@example.invalid if you need me.",
)


def run(*argv):
    return main([str(arg) for arg in argv])


def setup(tmp_path):
    """A screened release with its flags open; the paths the commands take.

    Its second session has nothing to flag, so the release keeps a session whatever the first
    comes to.
    """
    quiet = session("SE0002", specs=DEFAULT_SEGMENTS[1:])
    originals = write_release(tmp_path / "originals", [session(), quiet])
    fills = write_fills(tmp_path, {"SE0001": kept(), "SE0002": kept()})
    state = tmp_path / "state"
    assert run("screen", originals, "--state", state, "--fills", fills) == 0
    return originals, fills, state


def decide(state, target, disposition, *options):
    return run(
        "resolve", target, "--as", disposition, "--reviewer", "R0007", "--state", state, *options
    )


class TestScreen:
    def test_screen_reports_each_session_and_writes_its_record(self, tmp_path, capsys):
        originals = write_release(
            tmp_path / "originals",
            [session(), changed(session("SE0002"), (("scenario_id",), "lost-property"))],
        )
        fills = write_fills(tmp_path, {"SE0001": kept()})

        assert run("screen", originals, "--state", tmp_path / "state", "--fills", fills) == 0

        assert capsys.readouterr().out.splitlines() == [
            "SE0001: 2 phones; names allowed from the saved fill",
            "SE0002: 2 phones, 2 names; names not screened: SE0002.json is not among the saved "
            "fills",
        ]
        assert (tmp_path / "state" / "SE0002.json").is_file()

    def test_screen_of_one_session_writes_one_record(self, tmp_path, capsys):
        originals = write_release(
            tmp_path / "originals",
            [session(), changed(session("SE0002"), (("scenario_id",), "lost-property"))],
        )

        assert run("screen", originals, "--state", tmp_path / "state", "--session", "SE0002") == 0

        assert not (tmp_path / "state" / "SE0001.json").exists()
        assert "SE0002: 2 phones, 2 names" in capsys.readouterr().out

    def test_a_release_that_cannot_be_read_fails(self, tmp_path, capsys):
        assert run("screen", tmp_path / "nowhere", "--state", tmp_path / "state") == 1

        assert "manifest.json: not found" in capsys.readouterr().err


class TestList:
    def test_list_shows_each_flag_its_text_and_its_disposition(self, tmp_path, capsys):
        originals, fills, state = setup(tmp_path)
        assert (
            run("resolve", FIRST, "--as", "cleared", "--reviewer", "R0007", "--state", state) == 0
        )
        capsys.readouterr()

        assert run("list", "--state", state, "--originals", originals) == 0

        lines = capsys.readouterr().out.splitlines()
        assert lines[0].startswith("SE0001  screened ") and lines[0].endswith(
            "2 flags, 1 unresolved flag"
        )
        assert lines[1] == f"  {FIRST}  phone     cleared   {PHONE}"
        assert lines[2] == f"  {SECOND}  phone     open      {PHONE}"

    def test_list_open_leaves_out_resolved_flags(self, tmp_path, capsys):
        originals, _, state = setup(tmp_path)
        run("resolve", FIRST, "--as", "cleared", "--reviewer", "R0007", "--state", state)
        run("resolve", SECOND, "--as", "masked", "--reviewer", "R0007", "--state", state)
        capsys.readouterr()

        assert run("list", "--state", state, "--originals", originals, "--open") == 0

        lines = capsys.readouterr().out.splitlines()
        assert len(lines) == 3 and lines[2].startswith("SE0002  screened ")
        assert lines[1] == (
            f"  {SECOND}  phone     masked    {PHONE}  "
            "[masked, but where the speech sits on the other track is unknown]"
        )

    def test_list_without_the_originals_shows_offsets(self, tmp_path, capsys):
        _, _, state = setup(tmp_path)
        capsys.readouterr()

        assert run("list", "--state", state) == 0

        assert f"  {FIRST}  phone     open      (characters " in capsys.readouterr().out

    def test_list_json_prints_the_records(self, tmp_path, capsys):
        _, _, state = setup(tmp_path)
        capsys.readouterr()

        assert run("list", "--state", state, "--json") == 0

        printed = json.loads(capsys.readouterr().out)
        assert printed["SE0001"]["flags"][0]["id"] == FIRST
        assert "555-0164" not in json.dumps(printed)

    def test_list_names_a_changed_text(self, tmp_path, capsys):
        originals, _, state = setup(tmp_path)
        capsys.readouterr()
        (originals / "sessions" / "SE0001.json").write_text(
            json.dumps(
                changed(session(), (("segments", 0, "transcript", "text"), "Something else."))
            ),
            encoding="utf-8",
        )

        assert run("list", "--state", state, "--originals", originals) == 0

        assert "(the text changed since screening)" in capsys.readouterr().out


class TestResolve:
    @pytest.mark.parametrize("disposition", ["cleared", "masked", "dropped", "excluded"])
    def test_each_disposition_is_recorded_with_the_reviewer_and_time(self, tmp_path, disposition):
        _, _, state = setup(tmp_path)
        partner = ["--partner-none"] if disposition in ("masked", "dropped") else []

        assert (
            run(
                "resolve",
                FIRST,
                "--as",
                disposition,
                "--reviewer",
                "R0007",
                "--state",
                state,
                *partner,
            )
            == 0
        )

        flag = load_state(state / "SE0001.json").flags[0]
        assert (flag.disposition, flag.by) == (disposition, "R0007")
        assert flag.at.endswith("Z")

    @pytest.mark.parametrize(
        ("option", "mode"),
        (
            (["--partner-none"], {"mode": "none"}),
            (["--partner-offset", "0.5"], {"mode": "offset", "offset": 0.5}),
            (
                ["--partner-interval", "1.25", "3.5"],
                {"mode": "interval", "start": 1.25, "end": 3.5},
            ),
        ),
    )
    def test_the_other_track_is_recorded_for_the_segment(self, tmp_path, option, mode):
        _, _, state = setup(tmp_path)
        argv = [
            "resolve",
            FIRST,
            "--as",
            "masked",
            "--reviewer",
            "R0007",
            "--state",
            state,
            *option,
        ]

        assert run(*argv) == 0

        partner = load_state(state / "SE0001.json").partners["SG0001"]
        assert {k: getattr(partner, k) for k in mode} == mode
        assert load_state(state / "SE0001.json").unresolved({}) == [
            (load_state(state / "SE0001.json").flags[1], "open flag (phone)")
        ]

    @pytest.mark.parametrize("legacy_flag", [True, False])
    def test_recording_exclusion_survives_rescreen_without_flags(
        self, tmp_path, capsys, legacy_flag
    ):
        originals, fills, state = setup(tmp_path)
        path = state / "SE0001.json"
        record = session()
        record["segments"] = record["segments"][1:]
        if legacy_flag:
            assert (
                run("resolve", FIRST, "--as", "excluded", "--reviewer", "R0007", "--state", state)
                == 0
            )
            # Version 1 kept the confirmation only on the matched flag.
            old = read_json(path)
            old.pop("exclusion")
            write_json(path, {**old, "version": 1})
        write_json(originals / "sessions/SE0001.json", record)
        assert run("screen", originals, "--state", state, "--fills", fills) == 0
        assert load_state(path).flags == []
        if not legacy_flag:
            assert (
                run(
                    "resolve", "SE0001", "--as", "excluded", "--reviewer", "R0007", "--state", state
                )
                == 0
            )
        exclusion = load_state(path).excluded
        assert exclusion.by == "R0007" and exclusion.at.endswith("Z")
        write_fills(tmp_path, {"SE0001": kept(seed=4)})
        assert run("screen", originals, "--state", state, "--fills", fills) == 0
        assert load_state(path).excluded == exclusion
        assert run("list", "--state", state) == 0
        assert "SE0001  excluded by R0007" in capsys.readouterr().out
        candidate = tmp_path / "candidate"
        assert run("apply", originals, "--state", state, "--out", candidate) == 0
        assert [item["id"] for item in read_json(candidate / "manifest.json")["items"]] == [
            "SE0002"
        ]
        assert not (candidate / "sessions" / "SE0001.json").exists()
        assert not (candidate / "audio" / "SE0001").exists()
        assert run("check", candidate, "--state", state, "--originals", originals) == 0

    def test_excluding_the_only_session_leaves_nothing_to_release(self, tmp_path, capsys):
        originals = write_release(tmp_path / "originals", [session()])
        state, candidate = tmp_path / "state", tmp_path / "candidate"
        assert run("screen", originals, "--state", state) == 0
        assert decide(state, "SE0001", "excluded") == 0
        capsys.readouterr()

        assert run("apply", originals, "--state", state, "--out", candidate) == 1
        assert "no session is left to publish" in capsys.readouterr().err
        assert run("check", candidate, "--state", state, "--originals", originals) == 1
        assert "candidate: lists no session" in capsys.readouterr().err
        assert load_state(state / "SE0001.json").excluded.by == "R0007"

    def test_list_open_reports_an_interval_outside_the_recording(self, tmp_path, capsys):
        originals, _, state = setup(tmp_path)
        assert (
            run(
                "resolve",
                FIRST,
                "--as",
                "masked",
                "--reviewer",
                "R0007",
                "--state",
                state,
                "--partner-interval",
                "7",
                "8",
            )
            == 0
        )
        assert run("list", "--open", "--state", state, "--originals", originals) == 0
        assert "outside the recorded audio" in capsys.readouterr().out

    def test_a_mask_without_the_other_track_says_so(self, tmp_path, capsys):
        _, _, state = setup(tmp_path)

        assert run("resolve", FIRST, "--as", "masked", "--reviewer", "R0007", "--state", state) == 0

        assert "stays unresolved" in capsys.readouterr().err

    def test_an_unknown_flag_fails(self, tmp_path, capsys):
        _, _, state = setup(tmp_path)

        assert (
            run(
                "resolve",
                "SE0001/SG0002/transcript#0",
                "--as",
                "cleared",
                "--reviewer",
                "R0007",
                "--state",
                state,
            )
            == 1
        )
        assert (
            run("resolve", "nonsense", "--as", "cleared", "--reviewer", "R0007", "--state", state)
            == 2
        )

        err = capsys.readouterr().err
        assert "no such flag" in err and "not a flag id" in err

    def test_a_session_without_a_record_fails_and_nothing_is_written(self, tmp_path, capsys):
        state = tmp_path / "state"

        assert decide(state, FIRST, "cleared") == 1

        assert "SE0001.json: cannot be read" in capsys.readouterr().err
        assert not state.exists()

    def test_a_record_another_command_is_changing_is_left_as_it_is(
        self, tmp_path, capsys, monkeypatch
    ):
        originals, fills, state = setup(tmp_path)
        before = (state / "SE0001.json").read_bytes()
        monkeypatch.setattr(state_module, "LOCK_WAIT", 0.1)
        capsys.readouterr()

        with locked(state / "SE0001.json"):
            assert decide(state, FIRST, "cleared") == 1
            assert run("screen", originals, "--state", state, "--fills", fills) == 1

        err = capsys.readouterr().err
        assert err.count("SE0001: another command is changing this review record") == 2
        assert (state / "SE0001.json").read_bytes() == before
        assert decide(state, FIRST, "cleared") == 0

    def test_a_bad_reviewer_or_partner_is_a_usage_error(self, tmp_path):
        _, _, state = setup(tmp_path)

        with pytest.raises(SystemExit) as caught:
            run("resolve", FIRST, "--as", "cleared", "--reviewer", "S0001", "--state", state)
        assert caught.value.code == 2
        assert (
            run(
                "resolve",
                FIRST,
                "--as",
                "cleared",
                "--reviewer",
                "R0007",
                "--state",
                state,
                "--partner-none",
            )
            == 1
        )
        assert (
            run(
                "resolve",
                FIRST,
                "--as",
                "masked",
                "--reviewer",
                "R0007",
                "--state",
                state,
                "--partner-interval",
                "3",
                "1",
            )
            == 1
        )


class TestStaleListing:
    """A reviewer listed the flags, then the text was corrected and screened again."""

    @pytest.mark.parametrize("version", [1, 2, 3, 4])
    def test_upgrade_never_reissues_a_disappeared_legacy_id(self, tmp_path, version):
        originals, fills, state = setup(tmp_path)
        record_path = originals / "sessions" / "SE0001.json"
        review_path = state / "SE0001.json"
        assert decide(state, SECOND, "cleared") == 0
        write_json(record_path, changed(session(), (("segments", 0, "transcript", "text"), "Hi.")))
        assert run("screen", originals, "--state", state, "--fills", fills) == 0

        # The old writer discarded the phone flag. Even v4 could have been upgraded
        # after that point, with a count only for the surviving translation flag.
        legacy = read_json(review_path)
        assert [f["id"] for f in legacy["flags"]] == [SECOND]
        if version < 4:
            del legacy["issued"]
        else:
            del legacy["issued"]["SG0001"]["transcript"]
        if version < 3:
            del legacy["places"], legacy["holds"]
        if version < 2:
            del legacy["exclusion"]
        legacy.pop("id_prefix", None)
        write_json(review_path, {**legacy, "version": version})

        # Persist the upgrade once while the field still has no matches.
        assert run("screen", originals, "--state", state, "--fills", fills) == 0
        write_json(record_path, changed(session(), EMAIL_INSTEAD))
        assert run("screen", originals, "--state", state, "--fills", fills) == 0
        email, translation = load_state(review_path).flags
        assert (translation.id, translation.disposition) == (SECOND, CLEARED)
        assert email.category == "email" and email.disposition is None
        before = review_path.read_bytes()
        assert decide(state, FIRST, "cleared") == 1
        assert review_path.read_bytes() == before
        assert decide(state, email.id, "cleared") == 0

        write_json(record_path, session())
        assert run("screen", originals, "--state", state, "--fills", fills) == 0
        assert load_state(review_path).flags[0].id not in (FIRST, email.id)

    def corrected(self, tmp_path, capsys):
        originals, fills, state = setup(tmp_path)
        capsys.readouterr()
        assert run("list", "--state", state, "--originals", originals) == 0
        assert f"  {FIRST}  phone     open      {PHONE}" in capsys.readouterr().out.splitlines()
        write_json(originals / "sessions" / "SE0001.json", changed(session(), EMAIL_INSTEAD))
        assert run("screen", originals, "--state", state, "--fills", fills) == 0
        capsys.readouterr()
        return originals, fills, state

    def test_the_match_that_took_its_place_has_another_id(self, tmp_path, capsys):
        originals, _, state = self.corrected(tmp_path, capsys)

        assert run("list", "--state", state, "--originals", originals) == 0

        lines = capsys.readouterr().out.splitlines()
        assert f"  {REPLACEMENT}  email     open      {EMAIL}" in lines
        assert not any(line.startswith(f"  {FIRST} ") for line in lines)

    @pytest.mark.parametrize("disposition", ["cleared", "masked", "dropped", "excluded"])
    def test_a_decision_by_the_old_id_decides_nothing(self, tmp_path, capsys, disposition):
        originals, fills, state = self.corrected(tmp_path, capsys)
        before = (state / "SE0001.json").read_bytes()

        assert decide(state, FIRST, disposition) == 1

        err = capsys.readouterr().err
        assert f"{FIRST}: no such flag" in err and "Nothing was decided" in err
        assert "list the flags again" in err
        assert (state / "SE0001.json").read_bytes() == before
        replacement = load_state(state / "SE0001.json").flags[0]
        assert (replacement.id, replacement.category) == (REPLACEMENT, "email")
        assert replacement.disposition is None
        candidate = tmp_path / "candidate"
        run("apply", originals, "--state", state, "--out", candidate)
        capsys.readouterr()
        assert (
            run("check", candidate, "--originals", originals, "--state", state, "--fills", fills)
            == 1
        )
        assert f"{REPLACEMENT}: open flag (email)" in capsys.readouterr().err

    def test_listed_again_the_new_match_is_decided_by_its_own_id(self, tmp_path, capsys):
        _, _, state = self.corrected(tmp_path, capsys)

        assert decide(state, REPLACEMENT, "cleared") == 0

        flag = load_state(state / "SE0001.json").flags[0]
        assert (flag.id, flag.disposition, flag.by) == (REPLACEMENT, CLEARED, "R0007")

    def test_an_id_no_screen_ever_gave_is_only_unknown(self, tmp_path, capsys):
        _, _, state = self.corrected(tmp_path, capsys)

        assert decide(state, "SE0001/SG0001/transcript#7", "cleared") == 1

        err = capsys.readouterr().err
        assert "no such flag" in err and "list the flags again" not in err


class TestHeldDecision:
    """A mask whose segment an edit removed is listed, and settled by its own id."""

    def held(self, tmp_path):
        originals, fills, state = setup(tmp_path)
        for flag in (FIRST, SECOND):
            assert decide(state, flag, "masked", "--partner-offset", "0.5") == 0
        record = session()
        write_json(
            originals / "sessions" / "SE0001.json",
            changed(record, (("segments",), record["segments"][1:])),
        )
        return originals, fills, state

    def rebuilt(self, tmp_path, originals, state, name):
        out = tmp_path / name
        return (
            run("apply", originals, "--state", state, "--out", out),
            run("check", out, "--originals", originals, "--state", state),
        )

    def test_list_names_a_segment_that_is_not_where_it_was_screened(self, tmp_path, capsys):
        originals, _, state = self.held(tmp_path)
        capsys.readouterr()

        assert run("list", "--state", state, "--originals", originals) == 0

        assert "  SE0001/SG0001: removed since screening; screen it again" in (
            capsys.readouterr().out.splitlines()
        )
        assert self.rebuilt(tmp_path, originals, state, "stale") == (1, 1)

    def test_a_screen_keeps_the_mask_and_list_shows_it_open(self, tmp_path, capsys):
        originals, fills, state = self.held(tmp_path)
        assert run("screen", originals, "--state", state, "--fills", fills) == 0
        capsys.readouterr()

        assert run("list", "--state", state, "--originals", originals, "--open") == 0

        lines = capsys.readouterr().out.splitlines()
        assert lines[0].endswith("0 flags, 0 unresolved flags, 1 unsettled held decision")
        assert lines[1] == f"  {HELD}  audio     open      a mask of T0001 0.5–2.5"
        assert self.rebuilt(tmp_path, originals, state, "held") == (1, 1)
        assert f"{HELD}: a mask of T0001 0.5–2.5 is no longer carried" in capsys.readouterr().err

    def test_settled_as_a_mask_it_is_silenced_and_the_release_passes(self, tmp_path, capsys):
        originals, fills, state = self.held(tmp_path)
        assert run("screen", originals, "--state", state, "--fills", fills) == 0

        assert decide(state, HELD, "masked") == 0

        hold = load_state(state / "SE0001.json").holds[0]
        assert (hold.disposition, hold.by, hold.partner.mode) == (MASKED, "R0007", OFFSET)
        assert self.rebuilt(tmp_path, originals, state, "settled") == (0, 0)
        out, rate = read_audio(tmp_path / "settled" / "audio" / "SE0001" / "T0001.flac")
        assert not out[int(0.5 * rate) : int(2.5 * rate)].any()
        capsys.readouterr()
        assert run("list", "--state", state, "--originals", originals) == 0
        assert f"  {HELD}  audio     masked    a mask of T0001 0.5–2.5" in capsys.readouterr().out

    def test_the_other_track_can_be_given_when_it_is_settled(self, tmp_path, capsys):
        originals, fills, state = self.held(tmp_path)
        assert run("screen", originals, "--state", state, "--fills", fills) == 0

        assert decide(state, HELD, "masked", "--partner-none") == 0

        assert load_state(state / "SE0001.json").holds[0].partner.mode == NO_PICKUP
        assert self.rebuilt(tmp_path, originals, state, "settled") == (0, 0)

    def test_cleared_it_no_longer_blocks(self, tmp_path):
        originals, fills, state = self.held(tmp_path)
        assert run("screen", originals, "--state", state, "--fills", fills) == 0

        assert decide(state, HELD, "cleared") == 0

        assert load_state(state / "SE0001.json").holds[0].disposition == CLEARED
        assert self.rebuilt(tmp_path, originals, state, "cleared") == (0, 0)

    def test_it_cannot_be_cut_and_an_unknown_one_is_refused(self, tmp_path, capsys):
        originals, fills, state = self.held(tmp_path)
        assert run("screen", originals, "--state", state, "--fills", fills) == 0
        capsys.readouterr()

        assert decide(state, HELD, "dropped", "--partner-none") == 1
        assert decide(state, "SE0001/SG0001/audio#1", "cleared") == 1
        assert decide(state, HELD, "cleared", "--partner-none") == 1

        err = capsys.readouterr().err
        assert "can be silenced but not cut" in err and "no such flag" in err
        assert load_state(state / "SE0001.json").holds[0].disposition is None

    def test_excluding_by_it_excludes_the_recording(self, tmp_path):
        originals, fills, state = self.held(tmp_path)
        assert run("screen", originals, "--state", state, "--fills", fills) == 0

        assert decide(state, HELD, "excluded") == 0

        assert load_state(state / "SE0001.json").excluded.by == "R0007"
        assert self.rebuilt(tmp_path, originals, state, "excluded") == (0, 0)
        assert not (tmp_path / "excluded" / "sessions" / "SE0001.json").exists()


class TestApplyAndCheck:
    def test_a_reviewed_release_passes_the_check(self, tmp_path, capsys):
        originals, fills, state = setup(tmp_path)
        for flag in (FIRST, SECOND):
            assert (
                run(
                    "resolve",
                    flag,
                    "--as",
                    "masked",
                    "--reviewer",
                    "R0007",
                    "--state",
                    state,
                    "--partner-offset",
                    "0.5",
                )
                == 0
            )

        assert run("apply", originals, "--state", state, "--out", tmp_path / "candidate") == 0
        assert (
            run(
                "check",
                tmp_path / "candidate",
                "--originals",
                originals,
                "--state",
                state,
                "--fills",
                fills,
            )
            == 0
        )

        out = capsys.readouterr().out
        assert "OK: release copy written to" in out
        assert "may be released" in out
        assert (
            read_json(tmp_path / "candidate" / "sessions" / "SE0001.json")["segments"][0][
                "transcript"
            ]["text"]
            == "[redacted]"
        )

    def test_the_check_fails_while_a_flag_is_open(self, tmp_path, capsys):
        originals, fills, state = setup(tmp_path)
        run("apply", originals, "--state", state, "--out", tmp_path / "candidate")

        assert (
            run(
                "check",
                tmp_path / "candidate",
                "--originals",
                originals,
                "--state",
                state,
                "--fills",
                fills,
            )
            == 1
        )

        err = capsys.readouterr().err
        assert f"{FIRST}: open flag (phone)" in err and "2 problems found" in err
