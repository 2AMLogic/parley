"""Word error rate counts substitutions, deletions and insertions over a whole corpus."""

import math

import pytest

from training.asr.wer import WerResult, errors, word_error_rate


class TestOneUtterance:
    def test_identical_texts_have_no_errors(self):
        assert errors("THE CAT SAT", "THE CAT SAT") == (0, 0, 0)

    def test_a_substituted_word(self):
        assert errors("THE CAT SAT", "THE DOG SAT") == (1, 0, 0)

    def test_a_deleted_word(self):
        assert errors("THE CAT SAT", "THE SAT") == (0, 1, 0)

    def test_an_inserted_word(self):
        assert errors("THE CAT", "THE BIG CAT") == (0, 0, 1)

    @pytest.mark.parametrize(
        ("reference", "hypothesis", "expected"),
        [
            ("THE CAT SAT", "A THE CAT", (0, 1, 1)),
            ("A B", "C A D", (1, 0, 1)),
        ],
    )
    def test_a_leading_insertion_counts_once(self, reference, hypothesis, expected):
        assert errors(reference, hypothesis) == expected

    def test_deletions_and_insertions_are_not_confused(self):
        # A match at each end of the changed region keeps the common prefix and suffix short.
        assert errors("X A B C", "A B C Y") == (0, 1, 1)
        assert errors("X A B C D", "A B Q") == (1, 2, 0)

    def test_substitution_and_deletion_together(self):
        assert errors("A B C D", "B C E") == (1, 1, 0)

    def test_an_empty_hypothesis_deletes_every_word(self):
        assert errors("A B C", "") == (0, 3, 0)

    def test_an_empty_reference_counts_insertions_only(self):
        assert errors("", "A B") == (0, 0, 2)

    def test_words_are_split_on_any_whitespace(self):
        assert errors("A\tB\nC", "A B  C") == (0, 0, 0)


class TestCorpus:
    def test_errors_are_summed_before_the_division(self):
        result = word_error_rate(["A B C", "D E"], ["A B C", "D"])

        assert (result.substitutions, result.deletions, result.insertions) == (0, 1, 0)
        assert result.words == 5
        assert result.wer == pytest.approx(0.2)

    def test_a_perfect_transcript_scores_zero(self):
        result = word_error_rate(["A B", "C"], ["A B", "C"])

        assert result.errors == 0
        assert result.wer == 0
        assert result.utterances == 2

    def test_a_corpus_without_reference_words_has_no_rate(self):
        result = word_error_rate([""], ["A"])

        assert result.insertions == 1
        assert math.isnan(result.wer)

    def test_the_rate_can_exceed_one(self):
        assert word_error_rate(["A"], ["B C D"]).wer == 3

    def test_mismatched_lists_are_refused(self):
        with pytest.raises(ValueError, match="same length"):
            word_error_rate(["A"], [])

    def test_the_count_of_errors_is_the_sum_of_its_parts(self):
        result = word_error_rate(["A B C"], ["X"])

        assert result.errors == result.substitutions + result.deletions + result.insertions == 3

    def test_a_long_utterance_with_a_shift(self):
        reference = " ".join(f"W{n}" for n in range(500))
        hypothesis = " ".join(f"W{n}" for n in range(1, 500))

        assert errors(reference, hypothesis) == (0, 1, 0)


def test_a_result_reports_its_counts():
    result = WerResult(utterances=2, words=10, substitutions=1, deletions=2, insertions=3)

    assert result.errors == 6
    assert result.wer == pytest.approx(0.6)
