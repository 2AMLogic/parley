"""A CTC vocabulary maps normalised text to and from model ids."""

import pytest

from training.asr.vocabulary import SPACE, Vocabulary

CHECKPOINT_SYMBOLS = ["<pad>", "<s>", "</s>", "<unk>", "|", *list("ETAO"), "'"]


class TestAScratchVocabulary:
    def test_it_keeps_the_characters_in_order_after_blank_unknown_and_space(self):
        vocab = Vocabulary.from_text(["b a", "ba c"])

        assert vocab.symbols == ["<blank>", "<unk>", "|", "a", "b", "c"]
        assert (vocab.blank, vocab.unk, vocab.space) == (0, 1, 2)

    def test_encode_splits_text_into_characters(self):
        vocab = Vocabulary.from_text(["b a", "ba c"])

        assert vocab.encode("a b'a") == [3, 2, 4, 1, 3]

    def test_an_unknown_character_becomes_the_unknown_id(self):
        vocab = Vocabulary.from_text(["ab"])

        assert vocab.encode("a?b") == [3, 1, 4]

    def test_decode_collapses_repeats_and_drops_blanks(self):
        vocab = Vocabulary.from_text(["ab"])
        a, b, blank, space = 3, 4, 0, 2

        assert vocab.decode([blank, a, a, blank, a, b, b, blank]) == "aab"
        assert vocab.decode([a, blank, a, space, b]) == "aa b"

    def test_decode_drops_the_unknown_id(self):
        vocab = Vocabulary.from_text(["ab"])

        assert vocab.decode([3, 1, 4]) == "ab"

    def test_round_trip(self):
        vocab = Vocabulary.from_text(["the cat"])

        assert vocab.decode(vocab.encode("the cat")) == "the cat"

    def test_an_empty_text_gives_no_ids_and_decodes_to_nothing(self):
        vocab = Vocabulary.from_text(["the cat"])

        assert vocab.encode("") == []
        assert vocab.decode([]) == ""

    def test_save_and_load(self, tmp_path):
        vocab = Vocabulary.from_text(["the cat"])
        vocab.save(tmp_path / "vocab.json")

        assert Vocabulary.load(tmp_path / "vocab.json") == vocab


class TestACheckpointVocabulary:
    def test_ids_follow_the_checkpoint(self):
        vocab = Vocabulary(CHECKPOINT_SYMBOLS)

        assert len(vocab) == 10
        assert (vocab.blank, vocab.unk, vocab.space) == (0, 3, 4)
        assert vocab.encode("E T'O") == [5, 4, 6, 9, 8]

    def test_lowercase_is_unknown(self):
        vocab = Vocabulary(CHECKPOINT_SYMBOLS)

        assert vocab.encode("e") == [3]

    def test_decode_skips_the_special_tokens(self):
        vocab = Vocabulary(CHECKPOINT_SYMBOLS)

        assert vocab.decode([1, 5, 2, 4, 6]) == "E T"

    def test_the_symbols_are_kept_verbatim(self):
        vocab = Vocabulary(CHECKPOINT_SYMBOLS)

        assert vocab.symbols == CHECKPOINT_SYMBOLS
        assert vocab.symbols[vocab.space] == SPACE


def test_a_vocabulary_needs_a_blank():
    with pytest.raises(ValueError, match="blank"):
        Vocabulary(["<unk>", "|", "a"])


def test_a_vocabulary_needs_an_unknown():
    with pytest.raises(ValueError, match="unknown"):
        Vocabulary(["<pad>", "|", "a"])


def test_a_vocabulary_needs_exactly_one_word_delimiter():
    with pytest.raises(ValueError, match="delimiter"):
        Vocabulary(["<blank>", "<unk>", "a"])
    with pytest.raises(ValueError, match="delimiter"):
        Vocabulary(["<blank>", "<unk>", "|", "a", "|"])
