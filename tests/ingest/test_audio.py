"""A track is decoded as it was uploaded, and its copy is one channel at 16 kHz."""

import errno
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from threading import Event

import numpy as np
import pytest
import soundfile as sf

from ingest import audio
from tests.ingest.support import killed, no_hard_links, open_files_stay, permissions, umask

HARD_LINKS = pytest.mark.parametrize("hard_links", [True, False], ids=["links", "no links"])
# Whether the store removes a file that is open. Linux and macOS do, and Windows does not.
OPEN_FILES = pytest.mark.parametrize(
    "removable", [True, False], ids=["open files can be removed", "open files stay"]
)
# A process that takes a lock file and keeps it until it is killed.
HOLDING = """
import sys, time
from pathlib import Path
from ingest import audio

with audio.exclusive(Path(sys.argv[1])):
    print("held", flush=True)
    time.sleep(600)
"""


def tone(frequency, rate, seconds=1.0, level=0.5):
    return level * np.sin(2 * np.pi * frequency * np.arange(round(seconds * rate)) / rate)


def rms(samples):
    return float(np.sqrt(np.mean(np.square(samples))))


class TestDecode:
    def test_it_reads_every_channel_at_the_uploaded_rate(self, tmp_path):
        stereo = np.stack([tone(440, 44100), tone(880, 44100)], axis=1)
        sf.write(tmp_path / "upload.wav", stereo, 44100, subtype="PCM_16")

        decoded = audio.decode(tmp_path / "upload.wav")

        assert (decoded.rate, decoded.samples.shape) == (44100, (44100, 2))
        assert decoded.samples == pytest.approx(stereo, abs=1 / 32768)

    def test_a_file_that_is_not_audio_is_an_error(self, tmp_path):
        (tmp_path / "upload.wav").write_text("not audio", encoding="utf-8")

        with pytest.raises(audio.AudioError, match="cannot be decoded"):
            audio.decode(tmp_path / "upload.wav")

    def test_a_file_with_no_samples_is_an_error(self, tmp_path):
        sf.write(tmp_path / "upload.wav", np.zeros(0), 16000)

        with pytest.raises(audio.AudioError, match="holds no audio"):
            audio.decode(tmp_path / "upload.wav")

    def test_a_sample_that_is_not_a_number_is_an_error(self, tmp_path):
        sf.write(tmp_path / "upload.wav", np.array([0.0, np.nan, 0.1]), 16000, subtype="FLOAT")

        with pytest.raises(audio.AudioError, match="not finite"):
            audio.decode(tmp_path / "upload.wav")


class TestNormalise:
    def test_two_channels_become_their_mean(self):
        stereo = np.stack([np.full(10, 0.5), np.full(10, -0.1)], axis=1)

        assert audio.downmix(stereo) == pytest.approx(np.full(10, 0.2))

    @pytest.mark.parametrize("rate", [8000, 22050, 44100, 48000])
    def test_a_tone_keeps_its_level_and_length_at_16_khz(self, rate):
        copy = audio.resample(tone(1000, rate, seconds=2.0), rate)

        assert copy.size == 32000
        assert rms(copy[1600:-1600]) == pytest.approx(0.5 / np.sqrt(2), rel=0.01)

    def test_sound_above_8_khz_is_removed_rather_than_folded_back(self):
        copy = audio.resample(tone(10000, 48000, seconds=2.0), 48000)

        assert rms(copy[1600:-1600]) < 0.005

    def test_16_khz_is_left_as_it_is(self):
        samples = tone(1000, 16000)

        assert audio.resample(samples, 16000) is samples


class TestWriteFlac:
    def test_it_writes_16_bit_flac_and_holds_full_scale(self, tmp_path):
        samples = np.array([0.0, 0.25, -0.25, 1.5, -1.5])

        audio.write_flac(tmp_path / "copy.flac", samples)

        info = sf.info(tmp_path / "copy.flac")
        assert (info.format, info.subtype, info.channels, info.samplerate) == (
            "FLAC",
            "PCM_16",
            1,
            16000,
        )
        written, _ = sf.read(tmp_path / "copy.flac", dtype="int16")
        assert written.tolist() == [0, 8192, -8192, 32767, -32768]


class TestStoreOriginal:
    def test_the_copy_is_the_same_bytes(self, tmp_path):
        (tmp_path / "upload.wav").write_bytes(b"any bytes at all")

        digest = audio.store_original(tmp_path / "upload.wav", tmp_path / "kept" / "original.wav")

        assert (tmp_path / "kept" / "original.wav").read_bytes() == b"any bytes at all"
        assert digest == audio.sha256(tmp_path / "upload.wav")

    def test_storing_it_again_is_allowed(self, tmp_path):
        (tmp_path / "upload.wav").write_bytes(b"any bytes at all")
        first = audio.store_original(tmp_path / "upload.wav", tmp_path / "original.wav")

        assert audio.store_original(tmp_path / "upload.wav", tmp_path / "original.wav") == first

    def test_a_different_file_does_not_replace_it(self, tmp_path):
        (tmp_path / "original.wav").write_bytes(b"the first upload")
        (tmp_path / "upload.wav").write_bytes(b"another upload")

        with pytest.raises(audio.AudioError, match="already holds a different original"):
            audio.store_original(tmp_path / "upload.wav", tmp_path / "original.wav")
        assert (tmp_path / "original.wav").read_bytes() == b"the first upload"

    def test_reuse_compares_the_stored_file_to_the_digest_it_would_return(
        self, tmp_path, monkeypatch
    ):
        source = tmp_path / "upload.wav"
        destination = tmp_path / "original.wav"
        sf.write(source, [0.1, -0.1], 16000)
        sf.write(destination, [0.2, -0.2], 16000)
        stored = destination.read_bytes()
        real_hash = audio.sha256

        def replace_after_hash(path):
            digest = real_hash(path)
            if path == source:
                source.write_bytes(stored)
            return digest

        monkeypatch.setattr(audio, "sha256", replace_after_hash)
        with pytest.raises(audio.AudioError, match="already holds a different original"):
            audio.store_original(source, destination)
        assert destination.read_bytes() == stored

    def test_one_in_another_container_is_a_different_original(self, tmp_path):
        (tmp_path / "kept").mkdir()
        (tmp_path / "kept" / "original.flac").write_bytes(b"the first upload")
        (tmp_path / "upload.wav").write_bytes(b"another upload")

        with pytest.raises(audio.AudioError, match=r"original\.flac: already holds a different"):
            audio.store_original(tmp_path / "upload.wav", tmp_path / "kept" / "original.wav")
        assert [path.name for path in (tmp_path / "kept").iterdir()] == ["original.flac"]

    def test_a_store_without_hard_links_keeps_the_original_too(self, tmp_path, monkeypatch):
        no_hard_links(monkeypatch)
        (tmp_path / "upload.wav").write_bytes(b"any bytes at all")
        destination = tmp_path / "kept" / "original.wav"

        digest = audio.store_original(tmp_path / "upload.wav", destination)

        assert destination.read_bytes() == b"any bytes at all"
        assert digest == audio.sha256(tmp_path / "upload.wav")
        assert list(destination.parent.iterdir()) == [destination]
        assert audio.store_original(tmp_path / "upload.wav", destination) == digest

    def test_without_hard_links_a_file_that_got_there_first_is_not_replaced(
        self, tmp_path, monkeypatch
    ):
        # A writer that holds no lock puts its file there as this run goes to put its own.
        (tmp_path / "upload.wav").write_bytes(b"one upload")
        destination = tmp_path / "kept" / "original.wav"
        no_hard_links(monkeypatch)
        rename = audio._rename_noreplace

        def get_there_first(copy, target):
            target.write_bytes(b"another upload")
            rename(copy, target)

        monkeypatch.setattr(audio, "_rename_noreplace", get_there_first)
        with pytest.raises(audio.AudioError, match="already holds a different original"):
            audio.store_original(tmp_path / "upload.wav", destination)
        assert destination.read_bytes() == b"another upload"
        assert list(destination.parent.iterdir()) == [destination]

    def test_identical_writer_can_reuse_an_original_being_published_without_links(
        self, tmp_path, monkeypatch
    ):
        no_hard_links(monkeypatch)
        source = tmp_path / "upload.wav"
        source.write_bytes(b"one upload")
        destination = tmp_path / "kept" / "original.wav"
        publishing, resume = Event(), Event()
        rename = audio._rename_noreplace
        lock = audio.lock_descriptor

        def pause_before_publish(copy, target):
            publishing.set()
            assert resume.wait(10)
            return rename(copy, target)

        def resume_when_contender_reaches_lock(descriptor, **how):
            if publishing.is_set():
                resume.set()
            return lock(descriptor, **how)

        monkeypatch.setattr(audio, "_rename_noreplace", pause_before_publish)
        monkeypatch.setattr(audio, "lock_descriptor", resume_when_contender_reaches_lock)
        with ThreadPoolExecutor(max_workers=1) as pool:
            first = pool.submit(audio.store_original, source, destination)
            try:
                assert publishing.wait(10)
                second = audio.store_original(source, destination)
            finally:
                resume.set()
            assert first.result() == second == audio.sha256(destination)
        assert destination.read_bytes() == source.read_bytes()
        assert list(destination.parent.iterdir()) == [destination]

    @pytest.mark.parametrize(
        ("error", "exception", "message"),
        [
            (errno.EIO, OSError, os.strerror(errno.EIO)),
            (errno.EOPNOTSUPP, audio.AudioError, "needs hard links or an atomic rename"),
        ],
    )
    def test_without_hard_links_a_copy_that_cannot_be_moved_leaves_the_track_free(
        self, tmp_path, monkeypatch, error, exception, message
    ):
        no_hard_links(monkeypatch)
        (tmp_path / "upload.wav").write_bytes(b"any bytes at all")
        destination = tmp_path / "kept" / "original.wav"

        def fail_for_the_original(source, target):
            raise OSError(error, os.strerror(error), target)

        with monkeypatch.context() as patch:
            patch.setattr(audio, "_rename_noreplace", fail_for_the_original)
            with pytest.raises(exception, match=message):
                audio.store_original(tmp_path / "upload.wav", destination)
        assert list(destination.parent.iterdir()) == []

        digest = audio.store_original(tmp_path / "upload.wav", destination)
        assert digest == audio.sha256(destination) == audio.sha256(tmp_path / "upload.wav")

    @HARD_LINKS
    @pytest.mark.parametrize("mask", [0o027, 0o002], ids=["umask 027", "umask 002"])
    def test_the_original_has_the_permissions_of_any_new_file(
        self, tmp_path, monkeypatch, mask, hard_links
    ):
        if not hard_links:
            no_hard_links(monkeypatch)
        (tmp_path / "upload.wav").write_bytes(b"any bytes at all")
        destination = tmp_path / "kept" / "original.wav"

        with umask(mask):
            audio.store_original(tmp_path / "upload.wav", destination)
            (tmp_path / "new").write_bytes(b"made the usual way")

        assert permissions(destination) == permissions(tmp_path / "new") == 0o666 & ~mask

    @HARD_LINKS
    @pytest.mark.parametrize("extension", [".wav", ".flac"])
    @pytest.mark.parametrize("step", ["check_original", "shutil.copyfile"])
    @pytest.mark.parametrize("other", [b"another upload", b"one upload"], ids=["differs", "same"])
    def test_a_result_is_the_stored_original_when_two_runs_store_at_once(
        self, tmp_path, monkeypatch, step, other, extension, hard_links
    ):
        # A second run stores its upload while the first is at ``step``: after the first has
        # found the track free, or as it starts to copy.
        if not hard_links:
            no_hard_links(monkeypatch)
        (tmp_path / "first.wav").write_bytes(b"one upload")
        (tmp_path / "second.wav").write_bytes(other)
        destination = tmp_path / "kept" / "original.wav"
        second_destination = destination.with_suffix(extension)
        reusable = other == b"one upload" and destination == second_destination
        returned = {}

        def store(name):
            path = destination if name == "first.wav" else second_destination
            returned[name] = audio.store_original(tmp_path / name, path)

        owner, _, attribute = step.rpartition(".")
        target = getattr(audio, owner) if owner else audio
        real = getattr(target, attribute)
        overlapped = []

        def overlapping(*args):
            if overlapped:
                return real(*args)
            overlapped.append(True)
            if owner:  # the other run gets in before this step
                store("second.wav")
                return real(*args)
            real(*args)  # the other run gets in after it
            store("second.wav")
            return None

        monkeypatch.setattr(target, attribute, overlapping)
        if reusable:
            store("first.wav")
        else:
            with pytest.raises(audio.AudioError, match="already holds a different original"):
                store("first.wav")

        assert returned.keys() == ({"first.wav", "second.wav"} if reusable else {"second.wav"})
        assert set(returned.values()) == {audio.sha256(second_destination)}
        assert second_destination.read_bytes() == other
        assert list(destination.parent.iterdir()) == [second_destination]


class TestExclusive:
    """One run at a time is inside a lock, and a run that died is not counted as one."""

    @OPEN_FILES
    def test_the_lock_file_is_there_only_while_the_lock_is_held(
        self, tmp_path, monkeypatch, removable
    ):
        if not removable:
            open_files_stay(monkeypatch)
        lock = tmp_path / ".original.lock"

        with audio.exclusive(lock):
            assert lock.exists()
        assert not lock.exists()

    @OPEN_FILES
    def test_a_run_waits_for_the_one_before_it(self, tmp_path, monkeypatch, removable):
        if not removable:
            open_files_stay(monkeypatch)
        lock = tmp_path / ".original.lock"
        take = audio.lock_descriptor
        waiting = Event()
        turns = []

        def notice_a_wait(descriptor, **how):
            taken = take(descriptor, **how)
            if not taken:
                waiting.set()
            return taken

        def second():
            with audio.exclusive(lock, wait=30):
                turns.append("second")

        monkeypatch.setattr(audio, "lock_descriptor", notice_a_wait)
        with ThreadPoolExecutor(max_workers=1) as pool:
            with audio.exclusive(lock):
                waiter = pool.submit(second)
                assert waiting.wait(10)
                turns.append("first")
            waiter.result(30)
        assert turns == ["first", "second"]
        assert not lock.exists()

    def test_a_run_that_does_not_get_its_turn_in_time_says_so(self, tmp_path):
        lock = tmp_path / ".original.lock"

        with audio.exclusive(lock):
            with (
                pytest.raises(audio.AudioError, match=r"\.original\.lock: another ingest still"),
                audio.exclusive(lock, wait=0.05),
            ):
                pass
            assert lock.exists()  # the refused run left the holder's lock alone
            with (
                pytest.raises(audio.AudioError, match="another ingest still"),
                audio.exclusive(lock, wait=0),
            ):
                pass
        assert not lock.exists()

    @OPEN_FILES
    def test_a_file_left_behind_holds_nothing(self, tmp_path, monkeypatch, removable):
        if not removable:
            open_files_stay(monkeypatch)
        lock = tmp_path / ".original.lock"
        lock.write_bytes(b"")

        with audio.exclusive(lock, wait=0):
            assert lock.exists()
        assert not lock.exists()

    @OPEN_FILES
    def test_a_run_letting_go_leaves_the_lock_file_of_the_next_run(
        self, tmp_path, monkeypatch, removable
    ):
        # The next run takes the lock in the moment the first closes its file, before the
        # first is done letting go. What the first does then must not remove the next one's
        # file: a third run would make a new one and be inside at the same time.
        if not removable:
            open_files_stay(monkeypatch)
        lock = tmp_path / ".original.lock"
        close = os.close
        following = ExitStack()
        got_in = []

        def next_run_gets_in(descriptor):
            close(descriptor)
            if not got_in:
                got_in.append(True)
                following.enter_context(audio.exclusive(lock, wait=0))

        with following:
            with audio.exclusive(lock):
                monkeypatch.setattr(os, "close", next_run_gets_in)
            assert got_in
            assert lock.exists()
            with (
                pytest.raises(audio.AudioError, match="another ingest still"),
                audio.exclusive(lock, wait=0),
            ):
                pass
            assert lock.exists()
        assert not lock.exists()

    @OPEN_FILES
    def test_a_lock_let_go_while_another_run_looks_at_it_is_free(
        self, tmp_path, monkeypatch, removable
    ):
        # A run finds the lock held and gives up. The holder lets go while that run still has
        # the lock file open, which is when a store that keeps open files will not remove it.
        if not removable:
            open_files_stay(monkeypatch)
        lock = tmp_path / ".original.lock"
        take = audio.lock_descriptor
        holder = ExitStack()

        def let_go_during_the_look(descriptor, **how):
            taken = take(descriptor, **how)
            if not taken:
                holder.close()
            return taken

        with holder:
            holder.enter_context(audio.exclusive(lock))
            monkeypatch.setattr(audio, "lock_descriptor", let_go_during_the_look)
            with (
                pytest.raises(audio.AudioError, match="another ingest still"),
                audio.exclusive(lock, wait=0),
            ):
                pass

        with audio.exclusive(lock, wait=0):  # whatever is there holds nothing
            pass
        assert not lock.exists()

    @pytest.mark.parametrize("how", ["SIGTERM", "SIGKILL"])
    def test_the_lock_of_a_killed_process_ends_with_it(self, tmp_path, how):
        lock = tmp_path / ".original.lock"
        killed(HOLDING, lock, how=how)
        assert lock.exists()  # the process had no chance to remove it

        with audio.exclusive(lock, wait=0):
            pass
        assert not lock.exists()

    def test_a_lock_on_a_file_that_lost_its_name_is_not_the_lock(self, tmp_path, monkeypatch):
        # The run before this one removes the lock file as it lets go, after this run opened
        # it. Locking that file keeps no one out: the next run makes a new one.
        lock = tmp_path / ".original.lock"
        take = audio.lock_descriptor
        taken = []

        def removed_before_it_is_locked(descriptor, **how):
            if not taken:
                lock.unlink()
            taken.append(descriptor)
            return take(descriptor, **how)

        monkeypatch.setattr(audio, "lock_descriptor", removed_before_it_is_locked)
        with audio.exclusive(lock, wait=5):
            assert len(taken) == 2
            with (
                pytest.raises(audio.AudioError, match="another ingest still"),
                audio.exclusive(lock, wait=0),
            ):
                pass
        assert not lock.exists()

    @pytest.mark.parametrize("error", [errno.ENOSYS, errno.ENOLCK, errno.EOPNOTSUPP])
    def test_a_store_that_cannot_lock_a_file_is_an_error(self, tmp_path, monkeypatch, error):
        (tmp_path / "upload.wav").write_bytes(b"any bytes at all")
        destination = tmp_path / "kept" / "original.wav"

        def no_locks(descriptor, **how):
            raise OSError(error, os.strerror(error))

        with monkeypatch.context() as patch:
            patch.setattr(audio, "lock_descriptor", no_locks)
            with pytest.raises(
                audio.AudioError, match=r"\.original\.lock: the store needs file locks"
            ):
                audio.store_original(tmp_path / "upload.wav", destination)
        # Nothing of the upload is kept. The lock file stays, and it holds nothing.
        assert [path.name for path in destination.parent.iterdir()] == [".original.lock"]

        digest = audio.store_original(tmp_path / "upload.wav", destination)
        assert digest == audio.sha256(destination)
        assert list(destination.parent.iterdir()) == [destination]

    def test_an_error_that_is_not_about_locks_is_passed_on(self, tmp_path, monkeypatch):
        def fail(descriptor, **how):
            raise OSError(errno.EIO, os.strerror(errno.EIO))

        monkeypatch.setattr(audio, "lock_descriptor", fail)
        with (
            pytest.raises(OSError, match=os.strerror(errno.EIO)),
            audio.exclusive(tmp_path / "lock"),
        ):
            pass
