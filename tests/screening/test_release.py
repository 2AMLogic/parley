"""The release check: nothing passes unscreened, unresolved, edited since screening or unapplied."""

import pytest
import soundfile as sf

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
    write_fills,
    write_json,
    write_release,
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
        assert field_problems(check(tmp_path)) == {"open flag (phone)"}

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
        assert check(tmp_path) == []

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
    assert problems == ["SE0001: dropping every segment leaves no publishable session"]
    assert not (candidate / "sessions/SE0001.json").exists()
    assert not (candidate / "audio").exists()
    assert check_release(candidate, originals, states) == problems
