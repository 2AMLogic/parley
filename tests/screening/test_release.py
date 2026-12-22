"""The release check: nothing passes unscreened, unresolved, edited since screening or unapplied."""

import shutil

import numpy as np
import pytest
import soundfile as sf

from schema.check import check_manifests
from screening.apply import apply_release
from screening.release import check_release
from screening.screen import screen_session
from screening.state import (
    CLEARED,
    DROPPED,
    EXCLUDED,
    MASKED,
    NO_PICKUP,
    load_state,
    save_state,
    state_path,
)
from tests.screening.support import (
    DEFAULT_SEGMENTS,
    PICKUP,
    build,
    changed,
    kept,
    read_audio,
    read_json,
    resolve,
    session,
    settle,
    write_fills,
    write_json,
    write_release,
)

NO_SESSION = "candidate: lists no session; a release needs at least one"
HELD = (
    "SE0001/SG0001/audio#0: a mask of T0001 0.5–2.5 is no longer carried by a flag; settle it "
    "as masked or cleared"
)


def check(tmp_path, fills=True, candidate="candidate"):
    return check_release(
        tmp_path / candidate,
        tmp_path / "originals",
        tmp_path / "state",
        (tmp_path / "fills") if fills else None,
    )


def field_problems(problems):
    """The reason each problem about a text field gives, without the field's name."""
    return {problem.split(": ", 1)[1] for problem in problems if "/SG" in problem}


class TestPasses:
    def test_a_clean_candidate_passes(self, tmp_path):
        write_fills(tmp_path, {"SE0001": kept()})
        _, _, _, problems = build(tmp_path, session(), decide=lambda state: resolve(state, CLEARED))

        assert problems == []
        assert check(tmp_path) == []

    def test_a_candidate_passes_after_rescreening_and_applying_every_decision(self, tmp_path):
        write_fills(tmp_path, {"SE0001": kept()})
        record = session()
        _, _, _, _ = build(
            tmp_path, record, decide=lambda state: resolve(state, MASKED, partner=NO_PICKUP)
        )
        assert check(tmp_path) == []

        edited = changed(
            record,
            (
                ("segments", 0, "transcript", "text"),
                "Hi, I'm Ethan Salazar. My number is 555-0164.",
            ),
            (
                ("segments", 0, "translation", "text"),
                "Hola, soy Ethan Salazar. Mi número es el 555-0164.",
            ),
        )
        write_json(tmp_path / "originals" / "sessions" / "SE0001.json", edited)
        assert field_problems(check(tmp_path)) == {"changed since screening; screen it again"}

        previous = load_state(tmp_path / "state" / "SE0001.json")
        save_state(screen_session(edited, kept(), previous), tmp_path / "state" / "SE0001.json")
        assert field_problems(check(tmp_path)) == {"open flag (phone)", HELD.split(": ", 1)[1]}

        save_state(
            resolve(load_state(tmp_path / "state" / "SE0001.json"), MASKED, partner=NO_PICKUP),
            tmp_path / "state" / "SE0001.json",
        )
        assert apply_release(tmp_path / "originals", tmp_path / "state", tmp_path / "rebuilt") == []

        assert check(tmp_path, candidate="rebuilt") == []

    def test_a_masked_and_a_dropped_segment_pass(self, tmp_path):
        write_fills(tmp_path, {"SE0001": kept()})
        record = changed(
            session(),
            (("segments", 2, "transcript", "text"), "Great. Ask for Marcus Thornton on Monday."),
        )

        def decide(state):
            resolve(state, MASKED, partner=PICKUP, flags=state.flags_of("SG0001"))
            resolve(state, DROPPED, partner=NO_PICKUP, flags=state.flags_of("SG0003"))

        _, _, _, _ = build(tmp_path, record, decide=decide)

        assert check(tmp_path) == []


class TestFails:
    def test_an_open_flag_blocks_the_release(self, tmp_path):
        write_fills(tmp_path, {"SE0001": kept()})

        _, _, _, _ = build(tmp_path, session())

        problems = check(tmp_path)
        assert problems == [
            "SE0001/SG0001/transcript#0: open flag (phone)",
            "SE0001/SG0001/translation#0: open flag (phone)",
        ]

    def test_a_missing_screen_blocks_the_release(self, tmp_path):
        originals = write_release(tmp_path / "originals", [session()])

        assert apply_release(originals, tmp_path / "state", tmp_path / "candidate") == []
        assert check(tmp_path, fills=False) == ["SE0001: not screened"]

    def test_an_edit_after_screening_blocks_the_release(self, tmp_path):
        write_fills(tmp_path, {"SE0001": kept()})
        record = session()
        _, _, _, _ = build(tmp_path, record, decide=lambda state: resolve(state, CLEARED))
        edited = changed(
            record,
            (
                ("segments", 1, "translation", "text"),
                "Thanks. Your prescription is ready at 555-0169.",
            ),
        )
        write_json(tmp_path / "originals" / "sessions" / "SE0001.json", edited)

        problems = check(tmp_path)

        assert problems[0] == "SE0001/SG0002.translation: changed since screening; screen it again"
        assert problems[1].startswith("candidate/SE0001: $.segments[1].translation.text")

    def test_a_mask_without_the_other_track_blocks_the_release(self, tmp_path):
        write_fills(tmp_path, {"SE0001": kept()})
        _, _, _, _ = build(tmp_path, session(), decide=lambda state: resolve(state, MASKED))

        problems = check(tmp_path)

        assert [problem.rsplit(": ", 1)[1] for problem in problems] == [
            "masked, but where the speech sits on the other track is unknown"
        ] * 2

    def test_names_without_the_saved_fill_block_the_release(self, tmp_path):
        _, _, _, _ = build(
            tmp_path, session(), kept_record=None, decide=lambda state: resolve(state, CLEARED)
        )

        problems = check(tmp_path, fills=False)

        assert problems == ["SE0001: names were not screened: the saved fill is unavailable"]

    def test_a_changed_fill_blocks_the_release(self, tmp_path):
        write_fills(tmp_path, {"SE0001": kept(seed=4)})
        _, _, _, _ = build(tmp_path, session(), decide=lambda state: resolve(state, CLEARED))

        assert check(tmp_path) == [
            "SE0001: the saved fill changed since screening; screen it again"
        ]
        assert check(tmp_path, fills=False) == []


class TestCandidateMustShowIt:
    def test_text_put_back_into_the_candidate_blocks_the_release(self, tmp_path):
        write_fills(tmp_path, {"SE0001": kept()})
        record = session()
        _, _, candidate, _ = build(
            tmp_path, record, decide=lambda state: resolve(state, MASKED, partner=NO_PICKUP)
        )
        unmasked = read_json(candidate / "sessions" / "SE0001.json")
        unmasked["segments"][0]["transcript"]["text"] = record["segments"][0]["transcript"]["text"]
        write_json(candidate / "sessions" / "SE0001.json", unmasked)

        problems = check(tmp_path)

        assert problems == [
            "candidate/SE0001: $.segments[0].transcript.text differs from the screened output"
        ]

    def test_audio_put_back_into_the_candidate_blocks_the_release(self, tmp_path):
        write_fills(tmp_path, {"SE0001": kept()})
        _, _, candidate, _ = build(
            tmp_path, session(), decide=lambda state: resolve(state, MASKED, partner=NO_PICKUP)
        )
        original_audio = read_audio(tmp_path / "originals" / "audio" / "SE0001" / "T0001.flac")
        sf.write(
            str(candidate / "audio" / "SE0001" / "T0001.flac"),
            original_audio[0],
            original_audio[1],
            subtype="PCM_16",
        )

        problems = check(tmp_path)

        assert problems == ["candidate/audio/SE0001/T0001.flac: differs from the screened audio"]

    def test_a_dropped_segment_put_back_blocks_the_release(self, tmp_path):
        write_fills(tmp_path, {"SE0001": kept()})
        record = session()
        _, _, candidate, _ = build(
            tmp_path, record, decide=lambda state: resolve(state, DROPPED, partner=NO_PICKUP)
        )
        write_json(candidate / "sessions" / "SE0001.json", record)

        problems = check(tmp_path)

        assert problems == [
            "candidate/SE0001: $.segments (3 items where the screened output has 2) differs from "
            "the screened output"
        ]

    def test_an_excluded_session_left_in_blocks_the_release(self, tmp_path):
        write_fills(tmp_path, {"SE0001": kept()})
        record = session()
        _, _, candidate, _ = build(tmp_path, record, decide=lambda state: resolve(state, EXCLUDED))
        assert check(tmp_path) == [NO_SESSION]

        write_json(candidate / "sessions" / "SE0001.json", record)
        manifest = read_json(candidate / "manifest.json")
        manifest["items"].append(
            {
                "id": "SE0001",
                "path": "sessions/SE0001.json",
                "split": "train",
                "licence": "CC-BY-4.0",
                "provenance": ["human:S0001", "human:S0002"],
            }
        )
        write_json(candidate / "manifest.json", manifest)

        problems = check(tmp_path)

        assert (
            "candidate/SE0001: personal data was confirmed here, so the session must be left out"
            in problems
        )
        assert any("sessions/SE0001.json" in problem for problem in problems)

    def test_a_session_that_was_never_screened_cannot_be_in_the_candidate(self, tmp_path):
        write_fills(tmp_path, {"SE0001": kept()})
        _, _, candidate, _ = build(
            tmp_path, session(), decide=lambda state: resolve(state, CLEARED)
        )
        stranger = changed(session("SE0002"), (("scenario_id",), "lost-property"))
        write_json(candidate / "sessions" / "SE0002.json", stranger)
        manifest = read_json(candidate / "manifest.json")
        manifest["items"].append(
            {
                "id": "SE0002",
                "path": "sessions/SE0002.json",
                "split": "train",
                "licence": "CC-BY-4.0",
                "provenance": ["human:S0001", "human:S0002"],
            }
        )
        write_json(candidate / "manifest.json", manifest)

        problems = check(tmp_path)

        assert problems == ["candidate/SE0002: is not among the screened sessions"]

    def test_a_candidate_without_a_manifest_fails(self, tmp_path):
        write_fills(tmp_path, {"SE0001": kept()})
        build(tmp_path, session(), decide=lambda state: resolve(state, CLEARED))

        assert check(tmp_path, candidate="nowhere")[0].startswith("candidate: ")


class TestSeveralSessions:
    def test_each_session_is_checked_on_its_own(self, tmp_path):
        clean, flagged = session(), changed(session("SE0002"), (("scenario_id",), "lost-property"))
        originals = write_release(tmp_path / "originals", [clean, flagged])
        write_fills(tmp_path, {"SE0001": kept(), "SE0002": kept("lost-property")})
        states = tmp_path / "state"
        save_state(resolve(screen_session(clean, kept()), CLEARED), state_path(states, "SE0001"))
        save_state(screen_session(flagged, kept("lost-property")), state_path(states, "SE0002"))
        apply_release(originals, states, tmp_path / "candidate")

        problems = check(tmp_path)

        assert problems == [
            "SE0002/SG0001/transcript#0: open flag (phone)",
            "SE0002/SG0001/translation#0: open flag (phone)",
        ]


def test_unaligned_names_mask_the_entire_counterpart_in_each_language(tmp_path):
    record = changed(
        session(),
        (("segments", 0, "transcript", "text"), "Ask for Ivy or milo."),
        (("segments", 0, "translation", "text"), "Busca a ivy o Milo."),
    )
    assert [(f.field, f.category) for f in screen_session(record, kept()).flags] == [
        ("transcript", "name"),
        ("translation", "name"),
    ]
    _, _, candidate, problems = build(
        tmp_path, record, decide=lambda s: resolve(s, MASKED, partner=PICKUP)
    )
    assert problems == [] and check(tmp_path, fills=False) == []
    path = candidate / "sessions/SE0001.json"
    result = read_json(path)
    seg = result["segments"][0]
    assert seg["transcript"]["text"] == seg["translation"]["text"] == "[redacted]"
    seg["transcript"]["text"] = "Ask for [redacted] or milo."
    write_json(path, result)
    assert any("transcript.text differs" in why for why in check(tmp_path, fills=False))


@pytest.mark.parametrize("disposition", [MASKED, DROPPED])
@pytest.mark.parametrize("partner", [(7, 8), (2, 7), 5.0, -1.0])
def test_partner_span_must_fit_the_actual_recording(tmp_path, disposition, partner):
    originals, states, candidate, _ = build(
        tmp_path, session(), decide=lambda s: resolve(s, CLEARED)
    )
    state = load_state(states / "SE0001.json")
    save_state(resolve(state, disposition, partner=partner), states / "SE0001.json")
    # The metadata claims a longer recording. The audio file still ends at 6.5s.
    path = originals / "sessions/SE0001.json"
    record = read_json(path)
    record["tracks"][1]["duration"] = 10
    write_json(path, record)
    for problems in (
        apply_release(originals, states, tmp_path / "rebuild"),
        check_release(candidate, originals, states),
    ):
        assert any("T0002.wav" in why and "outside the recorded audio" in why for why in problems)


def test_rebuild_rejects_an_existing_destination_and_check_finds_unlisted_files(tmp_path):
    sessions = [session(), session("SE0002")]
    originals = write_release(tmp_path / "originals", sessions)
    states = tmp_path / "state"
    for record in sessions:
        save_state(
            resolve(screen_session(record, kept()), CLEARED), state_path(states, record["id"])
        )
    candidate = tmp_path / "candidate"
    assert apply_release(originals, states, candidate) == []
    manifest = read_json(originals / "manifest.json")
    manifest["items"].pop()
    write_json(originals / "manifest.json", manifest)
    assert "fresh directory" in apply_release(originals, states, candidate)[0]
    write_json(candidate / "manifest.json", manifest)
    assert set(check_release(candidate, originals, states)) == {
        f"candidate/{path}: unlisted release file"
        for path in ("sessions/SE0002.json", "audio/SE0002/T0001.flac", "audio/SE0002/T0002.wav")
    }
    fresh = tmp_path / "fresh"
    assert apply_release(originals, states, fresh) == []
    assert check_release(fresh, originals, states) == []


def test_dropping_the_last_segment_reports_no_publishable_session(tmp_path):
    originals, states, candidate, problems = build(
        tmp_path,
        session(specs=DEFAULT_SEGMENTS[:1]),
        decide=lambda s: resolve(s, DROPPED, partner=PICKUP),
    )
    nothing = "SE0001: dropping every segment leaves no publishable session"
    assert problems == [
        nothing,
        f"{candidate}: no session is left to publish; a release needs at least one",
    ]
    assert not (candidate / "sessions/SE0001.json").exists()
    assert not (candidate / "audio").exists()
    assert check_release(candidate, originals, states) == [NO_SESSION, nothing]


def rebuilt(tmp_path, name):
    """Apply and check a fresh copy named ``name``; the problems of each."""
    originals, states, candidate = (tmp_path / part for part in ("originals", "state", name))
    return apply_release(originals, states, candidate), check_release(candidate, originals, states)


def rescreened(tmp_path, edited):
    """Screen ``edited``, already written over the session record, on top of its review record."""
    path = tmp_path / "state" / "SE0001.json"
    return save_state(screen_session(edited, kept(), load_state(path)), path)


def silent(tmp_path, name, track, interval):
    """Whether ``interval`` of ``track`` is silent in the copy ``name``, and loud as recorded."""
    out, rate = read_audio(tmp_path / name / "audio" / "SE0001" / track)
    orig, _ = read_audio(tmp_path / "originals" / "audio" / "SE0001" / track)
    first, last = int(interval[0] * rate), int(interval[1] * rate)
    assert np.count_nonzero(orig[first:last])
    return not np.count_nonzero(out[first:last])


class TestEditedAfterADecision:
    """The recording keeps the speech a reviewer masked, whatever is done to the record."""

    MOVES = {
        "removed": lambda r: changed(r, (("segments",), r["segments"][1:])),
        "retimed": lambda r: changed(
            r, (("segments", 0, "start"), 2.6), (("segments", 0, "end"), 3.4)
        ),
        "on the other track": lambda r: changed(
            r, (("segments", 0, "track"), "T0002"), (("segments", 0, "speaker"), "S0002")
        ),
    }

    def edited(self, tmp_path, move):
        record = session()
        originals, _, _, problems = build(
            tmp_path, record, decide=lambda state: resolve(state, MASKED, partner=PICKUP)
        )
        assert problems == [] and check(tmp_path, fills=False) == []
        edited = self.MOVES[move](record)
        write_json(originals / "sessions" / "SE0001.json", edited)
        return edited

    @pytest.mark.parametrize("move", MOVES)
    def test_a_segment_that_is_not_where_it_was_screened_blocks_until_screened_again(
        self, tmp_path, move
    ):
        self.edited(tmp_path, move)
        what = "removed" if move == "removed" else "moved"
        stale = f"SE0001/SG0001: {what} since screening; screen it again"

        applied, checked = rebuilt(tmp_path, "stale")

        assert stale in applied and stale in checked
        assert not (tmp_path / "stale" / "audio").exists()
        assert stale in check(tmp_path, fills=False)

    @pytest.mark.parametrize("move", MOVES)
    def test_a_screen_holds_the_mask_and_the_release_waits_for_a_reviewer(self, tmp_path, move):
        rescreened(tmp_path, self.edited(tmp_path, move))

        applied, checked = rebuilt(tmp_path, "held")

        assert HELD in applied and HELD in checked
        assert not (tmp_path / "held" / "audio").exists()

    @pytest.mark.parametrize("move", MOVES)
    def test_a_mask_at_the_new_place_does_not_settle_the_speech_at_the_old_one(
        self, tmp_path, move
    ):
        path = rescreened(tmp_path, self.edited(tmp_path, move))
        save_state(resolve(load_state(path), MASKED, partner=NO_PICKUP), path)

        applied, checked = rebuilt(tmp_path, "held")

        assert HELD in applied and HELD in checked

    @pytest.mark.parametrize("move", MOVES)
    def test_settled_as_a_mask_the_speech_is_silent_and_the_copy_passes(self, tmp_path, move):
        path = rescreened(tmp_path, self.edited(tmp_path, move))
        state = resolve(load_state(path), CLEARED)
        save_state(settle(state, MASKED), path)

        assert rebuilt(tmp_path, "settled") == ([], [])

        assert silent(tmp_path, "settled", "T0001.flac", (0.5, 2.5))
        assert silent(tmp_path, "settled", "T0002.wav", (0.5 + PICKUP, 2.5 + PICKUP))
        assert check_manifests([tmp_path / "settled" / "manifest.json"]).problems == []
        shutil.copyfile(
            tmp_path / "originals" / "audio" / "SE0001" / "T0001.flac",
            tmp_path / "settled" / "audio" / "SE0001" / "T0001.flac",
        )
        assert check_release(tmp_path / "settled", tmp_path / "originals", tmp_path / "state") == [
            "candidate/audio/SE0001/T0001.flac: differs from the screened audio"
        ]

    def test_cleared_by_a_reviewer_the_copy_passes_with_the_audio_as_recorded(self, tmp_path):
        path = rescreened(tmp_path, self.edited(tmp_path, "removed"))
        save_state(settle(load_state(path), CLEARED), path)

        assert rebuilt(tmp_path, "cleared") == ([], [])

        assert not silent(tmp_path, "cleared", "T0001.flac", (0.5, 2.5))

    def test_a_mask_settled_without_the_other_track_stays_unresolved(self, tmp_path):
        record = session()
        originals, _, _, _ = build(tmp_path, record, decide=lambda state: resolve(state, MASKED))
        edited = self.MOVES["removed"](record)
        write_json(originals / "sessions" / "SE0001.json", edited)
        path = rescreened(tmp_path, edited)
        save_state(settle(load_state(path), MASKED), path)
        unknown = (
            "SE0001/SG0001/audio#0: masked, but where the speech sits on the other track is unknown"
        )

        applied, checked = rebuilt(tmp_path, "unknown")
        assert unknown in applied and unknown in checked

        save_state(settle(load_state(path), MASKED, partner=(7, 8)), path)
        applied, checked = rebuilt(tmp_path, "outside")
        outside = [why for why in checked if "outside the recorded audio" in why]
        assert len(outside) == 1 and outside[0].startswith("SE0001/SG0001/audio#0: ")
        assert outside[0] in applied

    def test_an_edit_that_takes_the_match_out_of_the_text_does_not_take_out_the_mask(
        self, tmp_path
    ):
        record = session()
        originals, _, _, _ = build(
            tmp_path, record, decide=lambda state: resolve(state, MASKED, partner=PICKUP)
        )
        edited = changed(
            record,
            (("segments", 0, "transcript", "text"), "Hi, I'm Ethan Salazar. Call me."),
            (("segments", 0, "translation", "text"), "Hola, soy Ethan Salazar. Llámame."),
        )
        write_json(originals / "sessions" / "SE0001.json", edited)
        path = rescreened(tmp_path, edited)
        assert load_state(path).flags == []

        applied, checked = rebuilt(tmp_path, "held")
        assert HELD in applied and checked == [NO_SESSION, HELD]

        save_state(settle(load_state(path), MASKED), path)
        assert rebuilt(tmp_path, "settled") == ([], [])
        assert silent(tmp_path, "settled", "T0001.flac", (0.5, 2.5))

    def test_a_wider_segment_masked_again_covers_the_speech(self, tmp_path):
        record = session()
        originals, _, _, _ = build(
            tmp_path, record, decide=lambda state: resolve(state, MASKED, partner=PICKUP)
        )
        edited = changed(record, (("segments", 0, "start"), 0.25), (("segments", 0, "end"), 2.75))
        write_json(originals / "sessions" / "SE0001.json", edited)
        path = rescreened(tmp_path, edited)
        save_state(resolve(load_state(path), MASKED, partner=PICKUP), path)

        assert rebuilt(tmp_path, "covered") == ([], [])

        assert silent(tmp_path, "covered", "T0001.flac", (0.25, 2.75))

    @pytest.mark.parametrize("replacement", [NO_PICKUP, (2.0, 3.5), 2.0])
    @pytest.mark.parametrize("decision", [MASKED, DROPPED])
    def test_wider_segment_must_also_cover_the_reviewed_pickup(
        self, tmp_path, replacement, decision
    ):
        record = session()
        originals, _, _, _ = build(
            tmp_path, record, decide=lambda state: resolve(state, MASKED, partner=PICKUP)
        )
        edited = changed(record, (("segments", 0, "start"), 0.25), (("segments", 0, "end"), 2.75))
        write_json(originals / "sessions" / "SE0001.json", edited)
        path = rescreened(tmp_path, edited)
        save_state(resolve(load_state(path), decision, partner=(0.75, 3.25)), path)
        assert rebuilt(tmp_path, "covered") == ([], [])
        assert silent(tmp_path, "covered", "T0002.wav", (1.0, 3.0))

        # A later review changes the replacement pickup after another screen.
        rescreened(tmp_path, edited)
        save_state(resolve(load_state(path), decision, partner=replacement), path)
        applied, checked = rebuilt(tmp_path, "partial")
        assert HELD in applied and HELD in checked

        save_state(settle(load_state(path), MASKED), path)
        assert rebuilt(tmp_path, "settled") == ([], [])
        assert silent(tmp_path, "settled", "T0002.wav", (1.0, 3.0))

    def test_a_record_that_kept_no_intervals_must_be_screened_again(self, tmp_path):
        record = session()
        _, states, _, _ = build(
            tmp_path, record, decide=lambda state: resolve(state, MASKED, partner=PICKUP)
        )
        path = states / "SE0001.json"
        old = read_json(path)
        del old["places"], old["holds"]
        write_json(path, {**old, "version": 2})

        applied, checked = rebuilt(tmp_path, "old")
        stale = (
            "SE0001/SG0001: its track and interval were not recorded when it was screened; "
            "screen it again"
        )
        assert stale in applied and stale in checked

        rescreened(tmp_path, record)
        save_state(resolve(load_state(path), MASKED, partner=PICKUP), path)
        applied, checked = rebuilt(tmp_path, "again")
        assert any("no recorded interval" in problem for problem in applied)
        assert any("no recorded interval" in problem for problem in checked)

        save_state(settle(load_state(path), CLEARED), path)
        assert rebuilt(tmp_path, "reconciled") == ([], [])


class TestNoValidRelease:
    def test_a_copy_without_a_session_is_not_a_release(self, tmp_path):
        _, states, candidate, _ = build(
            tmp_path, session(), decide=lambda state: resolve(state, EXCLUDED)
        )

        assert check(tmp_path, fills=False) == [NO_SESSION]
        assert load_state(states / "SE0001.json").excluded is not None
        assert check_manifests([candidate / "manifest.json"]).problems

    def test_a_drop_that_empties_a_track_blocks_the_release(self, tmp_path):
        emptied = (
            {**DEFAULT_SEGMENTS[0], "track": "T0002", "language": "es", "start": 0.0, "end": 5.5},
            DEFAULT_SEGMENTS[2],
        )
        originals, states, candidate, _ = build(
            tmp_path,
            session(specs=emptied, durations=(6.0, 5.5)),
            decide=lambda state: resolve(state, DROPPED, partner=NO_PICKUP),
        )

        assert check_release(candidate, originals, states) == [
            NO_SESSION,
            "SE0001: the drops leave no audio on track T0002, so no valid session is left to "
            "publish",
        ]
        assert load_state(states / "SE0001.json").dropped() == {"SG0001"}

    def test_a_copy_cut_at_a_fraction_of_a_sample_is_a_valid_dataset_and_passes(self, tmp_path):
        specs = (
            {**DEFAULT_SEGMENTS[0], "start": 0.5, "end": 1.501},
            {**DEFAULT_SEGMENTS[2], "id": "SG0002", "start": 2.0, "end": 3.011},
            {**DEFAULT_SEGMENTS[2], "start": 3.011, "end": 4.0},
        )
        originals, states, candidate, problems = build(
            tmp_path,
            session(specs=specs, rates=(44100, 48000)),
            decide=lambda state: resolve(state, DROPPED, partner=PICKUP),
        )

        assert problems == [] and check_release(candidate, originals, states) == []
        assert check_manifests([candidate / "manifest.json"]).problems == []
        new = read_json(candidate / "sessions" / "SE0001.json")
        assert new["segments"][0]["end"] == new["segments"][1]["start"] == 2.009
