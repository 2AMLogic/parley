"""Batches are packed by seconds of audio, and utterances of a similar length travel together."""

import random

import pytest

from tests.training.asr.test_corpus import utterance
from training.asr.batches import evaluation_batches, select, training_batches


def lengths(count):
    return [utterance(n, seconds=1.0 + n % 38 * 0.5) for n in range(count)]


def waste(rows, batches):
    real = sum(rows[index].seconds for batch in batches for index in batch)
    padded = sum(max(rows[index].seconds for index in batch) * len(batch) for batch in batches)
    return (padded - real) / real


class TestSelect:
    def test_utterances_outside_the_limits_are_dropped(self):
        rows = [utterance(1, 0.5), utterance(2, 5.0), utterance(3, 60.0)]

        kept, dropped = select(rows, min_seconds=1.0, max_seconds=30.0)

        assert kept == [rows[1]]
        assert dropped == [rows[0], rows[2]]

    def test_nothing_is_dropped_inside_the_limits(self):
        rows = lengths(20)

        kept, dropped = select(rows, min_seconds=1.0, max_seconds=30.0)

        assert kept == rows
        assert dropped == []


class TestTrainingBatches:
    def test_every_utterance_is_in_exactly_one_batch(self):
        rows = lengths(233)

        batches = training_batches(rows, seed=1, batch_seconds=20)

        assert sorted(index for batch in batches for index in batch) == list(range(len(rows)))

    def test_no_batch_exceeds_its_seconds(self):
        rows = lengths(233)

        batches = training_batches(rows, seed=1, batch_seconds=20)

        assert all(sum(rows[i].seconds for i in batch) <= 20 for batch in batches)

    def test_the_same_seed_gives_the_same_batches(self):
        rows = lengths(100)

        assert training_batches(rows, seed=3, batch_seconds=20) == training_batches(
            rows, seed=3, batch_seconds=20
        )

    def test_another_seed_gives_another_order(self):
        rows = lengths(100)

        assert training_batches(rows, seed=3, batch_seconds=20) != training_batches(
            rows, seed=4, batch_seconds=20
        )

    def test_padding_stays_a_small_share_of_the_compute(self):
        rows = [utterance(n, seconds=1.0 + n % 30) for n in range(60)] * 3

        batches = training_batches(rows, seed=0, batch_seconds=30)

        assert waste(rows, batches) < 0.15

    def test_sorting_costs_less_padding_than_dealing_in_order(self):
        rows = [utterance(n, seconds=1.0 + n % 30) for n in range(60)] * 3
        order = list(range(len(rows)))
        random.Random(0).shuffle(order)
        naive = []
        batch, filled = [], 0.0
        for index in order:
            if batch and filled + rows[index].seconds > 30:
                naive.append(batch)
                batch, filled = [], 0.0
            batch.append(index)
            filled += rows[index].seconds
        naive.append(batch)

        assert waste(rows, training_batches(rows, seed=0, batch_seconds=30)) < waste(rows, naive)

    def test_an_utterance_longer_than_a_batch_is_refused(self):
        rows = [utterance(1, 1.0), utterance(2, 25.0)]

        with pytest.raises(ValueError, match="25"):
            training_batches(rows, seed=1, batch_seconds=20)


class TestEvaluationBatches:
    def test_every_utterance_is_in_exactly_one_batch(self):
        rows = lengths(77)

        batches = evaluation_batches(rows, batch_seconds=100)

        assert sorted(i for batch in batches for i in batch) == list(range(77))

    def test_no_batch_exceeds_its_seconds(self):
        rows = lengths(77)

        batches = evaluation_batches(rows, batch_seconds=100)

        assert all(sum(rows[i].seconds for i in batch) <= 100 for batch in batches)

    def test_a_long_utterance_is_alone_and_not_refused(self):
        rows = [utterance(1, 1.0), utterance(2, 150.0)]

        batches = evaluation_batches(rows, batch_seconds=100)

        assert [list(batch) for batch in batches] == [[0], [1]]

    def test_the_result_does_not_depend_on_a_seed(self):
        rows = lengths(20)

        assert evaluation_batches(rows, 20) == evaluation_batches(rows, 20)
