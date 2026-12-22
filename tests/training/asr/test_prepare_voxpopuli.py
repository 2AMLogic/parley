"""VoxPopuli: rows are cut out of recordings, and no outside model's output is kept."""

import tarfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread

import pytest
import soundfile as sf

from tests.training.asr.support import run_main, write_audio, write_gzip
from training.asr.corpus import read_list
from training.asr.prepare import common, voxpopuli

SESSION = "20131009-0900-PLENARY-8"
HEADER = (
    "id_|paragraph_id|session_id|speaker_id|original_text|normed_text|decoded|start_time|end_time"
    "|cer|wer|vad|split|gender"
)


def line(id_, split, text, vad, session=SESSION, speaker="96922"):
    return (
        f"{id_}|p|{session}|{speaker}|{text}|normed text|an outside model's transcript|0.0|1.0"
        f"|1.0|1.0|{vad}|{split}|female\n"
    )


def annotations(path, *lines):
    return write_gzip(path, HEADER + "\n" + "".join(lines))


def cut_row(id_, vad, text="Hola.", session=SESSION, speaker="96922"):
    return {
        "id_": id_,
        "session_id": session,
        "speaker_id": speaker,
        "original_text": text,
        "vad": vad,
        "split": "train",
    }


@pytest.fixture
def http_responses():
    requests = []
    responses = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(self.headers.get("Range"))
            status, headers, body = responses.pop(0)
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, str(value))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/file", responses, requests
        finally:
            server.shutdown()
            thread.join()


class TestAnnotations:
    def test_only_the_human_columns_are_kept(self, tmp_path):
        path = annotations(tmp_path / "asr_es.tsv.gz", line("0", "train", "Hola.", "[[1.0, 2.0]]"))

        found = voxpopuli.read_annotations(path)

        assert found == [cut_row("0", "[[1.0, 2.0]]")]

    def test_a_missing_column_is_an_error(self, tmp_path):
        path = write_gzip(tmp_path / "asr_es.tsv.gz", "id_|session_id\n")

        with pytest.raises(ValueError, match="'speaker_id'"):
            voxpopuli.read_annotations(path)


class TestSelect:
    def test_only_the_named_splits_are_taken_in_file_order(self):
        rows = [{"split": "dev"}, {"split": "train"}, {"split": "invalid"}, {"split": "train"}]

        assert voxpopuli.select(rows, ["train", "dev"]) == [
            {"split": "train"},
            {"split": "train"},
            {"split": "dev"},
        ]

    def test_a_limit_applies_to_each_split(self):
        rows = [{"split": "train", "n": 1}, {"split": "train", "n": 2}, {"split": "train", "n": 3}]

        assert voxpopuli.select(rows, ["train"], limit=2) == rows[:2]


def test_sessions_are_grouped_by_year():
    rows = [
        {"session_id": SESSION},
        {"session_id": SESSION},
        {"session_id": "20090113-0900-PLENARY-18"},
    ]

    assert voxpopuli.sessions(rows) == {
        "2009": ["20090113-0900-PLENARY-18"],
        "2013": [SESSION],
    }


class TestCutSession:
    def recording(self, tmp_path, seconds=10.0):
        return write_audio(tmp_path / "raw" / "2013" / f"{SESSION}_original.ogg", seconds)

    def cut(self, tmp_path, rows):
        cut = voxpopuli.cut_session(self.recording(tmp_path), rows, tmp_path / "out")
        return cut, voxpopuli.collect(cut, tmp_path)[0]

    def test_the_pieces_named_by_the_vad_are_joined(self, tmp_path):
        cut, utterance = self.cut(tmp_path, [cut_row("0", "[[1.0, 2.0], [3.0, 4.5]]")])

        assert [path.name for _, path in cut] == [f"{SESSION}-0.ogg"]
        assert utterance.seconds == pytest.approx(2.5, abs=0.15)

    def test_a_piece_is_cut_as_ogg_vorbis(self, tmp_path):
        cut, _ = self.cut(tmp_path, [cut_row("0", "[[1.0, 2.0]]")])

        info = sf.info(str(cut[0][1]))
        assert (info.format, info.samplerate, info.channels) == ("OGG", 16000, 1)

    def test_a_piece_running_past_the_end_is_clamped(self, tmp_path):
        recording = write_audio(tmp_path / "raw" / "2013" / f"{SESSION}_original.ogg", 3.0)
        cut = voxpopuli.cut_session(recording, [cut_row("0", "[[2.0, 9.0]]")], tmp_path / "out")

        utterance = voxpopuli.collect(cut, tmp_path)[0]
        assert utterance.seconds == pytest.approx(1.0, abs=0.15)

    def test_an_utterance_carries_its_text_and_speaker(self, tmp_path):
        cut, utterance = self.cut(tmp_path, [cut_row("7", "[[1.0, 2.0]]", "Pues sí.", speaker="9")])

        assert utterance.id == f"{SESSION}-7"
        assert utterance.audio == f"out/{SESSION}-7.ogg"
        assert (utterance.text, utterance.speaker) == ("Pues sí.", "9")

    @pytest.mark.parametrize("readable_prefix", [False, True])
    def test_an_incomplete_cut_is_replaced(self, tmp_path, readable_prefix):
        path = tmp_path / "out" / f"{SESSION}-0.ogg"
        write_audio(path, 0.25)
        if not readable_prefix:
            path.write_bytes(b"")

        cut, _ = self.cut(tmp_path, [cut_row("0", "[[1.0, 2.0]]")])

        assert cut[0][1] == path
        assert sf.info(path).frames == 16000

    def test_an_interrupted_encoder_does_not_publish_a_cut(self, tmp_path, monkeypatch):
        recording = self.recording(tmp_path)
        rows = [cut_row("0", "[[1.0, 2.0]]")]
        out = tmp_path / "out"

        def interrupt(path, *args, **kwargs):
            Path(path).write_bytes(b"partial audio")
            raise OSError("interrupted")

        with monkeypatch.context() as patch:
            patch.setattr(voxpopuli.sf, "write", interrupt)
            with pytest.raises(OSError, match="interrupted"):
                voxpopuli.cut_session(recording, rows, out)
        assert not (out / f"{SESSION}-0.ogg").exists()
        cut = voxpopuli.cut_session(recording, rows, out)
        assert sf.info(cut[0][1]).frames == 16000

    def test_a_piece_already_cut_is_left_alone(self, tmp_path, monkeypatch):
        recording = self.recording(tmp_path)
        rows = [cut_row("0", "[[1.0, 2.0]]")]
        first = voxpopuli.cut_session(recording, rows, tmp_path / "out")[0][1]
        before = first.stat().st_mtime_ns
        monkeypatch.setattr(voxpopuli.sf, "write", lambda *a, **k: pytest.fail("rewrote it"))

        second = voxpopuli.cut_session(recording, rows, tmp_path / "out")[0][1]

        assert second == first
        assert first.stat().st_mtime_ns == before


class TestMain:
    def prepare(self, tmp_path, *lines, recording_seconds=10.0):
        annotations(tmp_path / "voxpopuli" / "annotations" / "asr_es.tsv.gz", *lines)
        return write_audio(
            tmp_path / "voxpopuli" / "raw_audios" / "2013" / f"{SESSION}_original.ogg",
            recording_seconds,
        )

    def test_each_split_gets_its_list_and_the_recordings_are_removed(self, tmp_path, capsys):
        recording = self.prepare(
            tmp_path,
            line("0", "train", "Señor Presidente.", "[[1.0, 2.0], [3.0, 4.5]]"),
            line("1", "train", "Ni más.", "[[5.0, 7.0]]", speaker="4711"),
            line("0", "test", "Adiós.", "[[8.0, 9.0]]", speaker="4711"),
            line("0", "invalid", "Never used.", "[[9.5, 9.9]]"),
        )

        code = run_main(voxpopuli, "--root", tmp_path, "--lang", "es", "--workers", "2")

        assert code == 0
        train = read_list(tmp_path / "voxpopuli" / "es" / "train.jsonl")
        test = read_list(tmp_path / "voxpopuli" / "es" / "test.jsonl")
        assert [utterance.text for utterance in train] == ["Señor Presidente.", "Ni más."]
        assert [utterance.text for utterance in test] == ["Adiós."]
        assert all((tmp_path / utterance.audio).is_file() for utterance in train + test)
        assert not (tmp_path / "voxpopuli" / "es" / "invalid.jsonl").exists()
        assert not recording.exists()
        assert "warning: 1 speakers appear in both train-test" in capsys.readouterr().out

    @pytest.mark.parametrize("resource", ["annotations", "archive"])
    @pytest.mark.parametrize("legacy_cache", [False, True])
    def test_short_download_recovers(
        self, tmp_path, monkeypatch, http_responses, resource, legacy_cache
    ):
        url, responses, requests = http_responses
        root = tmp_path / "data"
        recording = self.prepare(root, line("0", "train", "Hola.", "[[1.0, 2.0]]"))
        if resource == "annotations":
            cache = root / "voxpopuli/annotations/asr_es.tsv.gz"
            monkeypatch.setattr(voxpopuli, "ANNOTATIONS", url)
        else:
            cache = root / "voxpopuli/archives/original_2013.tar"
            cache.parent.mkdir()
            with tarfile.open(cache, "w") as tar:
                tar.add(recording, arcname=f"original/2013/{recording.name}")
            recording.unlink()
            monkeypatch.setattr(voxpopuli, "RECORDINGS", url)
        data = cache.read_bytes()
        length = len(data)
        split = length // 3
        args = ("--root", root, "--lang", "es", "--download", "--keep-archives")

        if legacy_cache:
            cache.write_bytes(data[:split])
            responses.append((200, {"Content-Length": length}, data))
            expected_requests = [None]
        else:
            cache.unlink()
            responses.append((200, {"Content-Length": length}, data[:split]))
            with pytest.raises(EOFError, match="received"):
                run_main(voxpopuli, *args)
            assert not cache.exists()
            assert cache.with_suffix(cache.suffix + ".part").read_bytes() == data[:split]
            responses.append(
                (
                    206,
                    {
                        "Content-Range": f"bytes {split}-{length - 1}/{length}",
                        "Content-Length": length - split,
                    },
                    data[split:],
                )
            )
            expected_requests = [None, f"bytes={split}-"]

        assert run_main(voxpopuli, *args) == 0
        assert requests == expected_requests
        assert cache.read_bytes() == data
        assert [row.text for row in read_list(root / "voxpopuli/es/train.jsonl")] == ["Hola."]

    def test_raw_recordings_stay_when_asked(self, tmp_path):
        recording = self.prepare(tmp_path, line("0", "train", "Hola.", "[[1.0, 2.0]]"))

        assert run_main(voxpopuli, "--root", tmp_path, "--lang", "es", "--keep-raw") == 0
        assert recording.exists()

    def test_retry_restores_an_incomplete_raw_recording(self, tmp_path):
        recording = self.prepare(tmp_path, line("0", "train", "Hola.", "[[1.0, 2.0]]"))
        archive = tmp_path / "archives/original_2013.tar"
        archive.parent.mkdir()
        with tarfile.open(archive, "w") as tar:
            tar.add(recording, arcname=f"original/2013/{recording.name}")
        # A prefix with a readable header can still be shorter than the archived recording.
        recording.write_bytes(recording.read_bytes()[: recording.stat().st_size // 2])

        assert (
            run_main(
                voxpopuli,
                "--root",
                tmp_path,
                "--lang",
                "es",
                "--archives",
                archive.parent,
                "--keep-raw",
            )
            == 0
        )
        assert sf.info(recording).frames == 160000
        assert read_list(tmp_path / "voxpopuli/es/train.jsonl")[0].seconds == 1.0

    def test_a_limit_takes_the_first_rows_of_each_split(self, tmp_path):
        self.prepare(
            tmp_path,
            line("0", "train", "Uno.", "[[1.0, 2.0]]"),
            line("1", "train", "Dos.", "[[3.0, 4.0]]"),
        )

        args = ("--root", tmp_path, "--lang", "es", "--splits", "train", "--keep-raw")
        home = tmp_path / "voxpopuli/es"
        assert run_main(voxpopuli, *args) == 0
        full = (home / "train.jsonl").read_bytes()
        assert run_main(voxpopuli, *args, "--limit", "1") == 0

        found = read_list(home / "samples/1/train.jsonl")
        assert [utterance.text for utterance in found] == ["Uno."]
        assert (home / "train.jsonl").read_bytes() == full

    def test_a_missing_recording_without_download_is_reported(self, tmp_path, capsys):
        self.prepare(tmp_path, line("0", "train", "Hola.", "[[1.0, 2.0]]"))
        (tmp_path / "voxpopuli" / "raw_audios" / "2013" / f"{SESSION}_original.ogg").unlink()

        code = run_main(voxpopuli, "--root", tmp_path, "--lang", "es")

        assert code == 2
        assert "2013 recordings" in capsys.readouterr().err

    def test_nothing_selected_is_reported(self, tmp_path, capsys):
        annotations(tmp_path / "voxpopuli" / "annotations" / "asr_es.tsv.gz")

        code = run_main(voxpopuli, "--root", tmp_path, "--lang", "es")

        assert code == 2
        assert "no rows" in capsys.readouterr().err


def test_short_resumed_response_stays_partial(tmp_path, http_responses):
    url, responses, requests = http_responses
    cache = tmp_path / "file"
    part = tmp_path / "file.part"
    part.write_bytes(b"abc")
    responses.append((206, {"Content-Range": "bytes 3-8/9"}, b"def"))
    with pytest.raises(EOFError, match="received 6 of 9"):
        common.fetch(url, cache)
    assert not cache.exists()
    assert part.read_bytes() == b"abcdef"

    # A server that ignores the next Range sends the entire object.
    responses.append((200, {"Content-Length": 9}, b"abcdefghi"))
    assert common.fetch(url, cache).read_bytes() == b"abcdefghi"
    assert requests == ["bytes=3-", "bytes=6-"]


@pytest.mark.parametrize(
    "status,headers",
    [
        (206, {"Content-Range": "bytes 2-8/9"}),
        (206, {"Content-Range": "bytes 3-8/9", "Content-Length": 2}),
        (416, {}),
    ],
)
def test_unusable_range_restarts_from_zero(tmp_path, http_responses, status, headers):
    url, responses, requests = http_responses
    (tmp_path / "file.part").write_bytes(b"abc")
    responses.extend([(status, headers, b""), (200, {}, b"abcdefghi")])

    assert common.fetch(url, tmp_path / "file").read_bytes() == b"abcdefghi"
    assert requests == ["bytes=3-", None]
