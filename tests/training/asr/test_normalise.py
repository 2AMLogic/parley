"""The normaliser turns any transcript into the one form that labels and scoring share."""

import pytest

from training.asr.normalise import Normaliser, normalise


class TestEnglish:
    def test_punctuation_and_whitespace_go(self):
        assert normalise("  Hello,\tWorld!  ", "en") == "HELLO WORLD"

    def test_letters_are_upper_case(self):
        assert normalise("the cat", "en") == "THE CAT"

    def test_a_straight_apostrophe_is_kept_even_at_a_word_edge(self):
        assert normalise("don't 'EM", "en") == "DON'T 'EM"

    def test_a_curly_apostrophe_between_letters_is_kept(self):
        assert normalise("it’s", "en") == "IT'S"

    def test_curly_quotation_marks_go(self):
        assert normalise("‘The cat’s hat,’ she said.”", "en") == "THE CAT'S HAT SHE SAID"

    def test_letters_with_accents_lose_them(self):
        assert normalise("café niño", "en") == "CAFE NINO"

    def test_sharp_s_and_ampersand(self):
        assert normalise("Straße R&D", "en") == "STRASSE R AND D"

    def test_an_ordinary_number(self):
        assert normalise("Article 45", "en") == "ARTICLE FORTY FIVE"

    def test_thousands_and_decimals(self):
        assert normalise("1,234", "en") == "ONE THOUSAND TWO HUNDRED THIRTY FOUR"
        assert normalise("1,234.5", "en") == "ONE THOUSAND TWO HUNDRED THIRTY FOUR POINT FIVE"

    @pytest.mark.parametrize(
        ("token", "expected"),
        [
            ("08.08.08", "EIGHT EIGHT EIGHT"),
            ("2.18.4", "TWO EIGHTEEN FOUR"),
            ("2.18.3", "TWO EIGHTEEN THREE"),
            ("1,2.3", "ONE TWO THREE"),
            (
                "1,234,567.89",
                "ONE MILLION TWO HUNDRED THIRTY FOUR THOUSAND "
                "FIVE HUNDRED SIXTY SEVEN POINT EIGHT NINE",
            ),
        ],
    )
    def test_multipart_numbers_and_grouped_decimals(self, token, expected):
        assert normalise(token, "en") == expected

    def test_years(self):
        assert normalise("in 1998", "en") == "IN NINETEEN NINETY EIGHT"
        assert normalise("in 2000", "en") == "IN TWO THOUSAND"
        assert normalise("in 2010", "en") == "IN TWENTY TEN"

    def test_percent_and_ordinals(self):
        assert normalise("50%", "en") == "FIFTY PERCENT"
        assert normalise("1st 2nd 3rd 4th", "en") == "FIRST SECOND THIRD FOUR"

    def test_other_ordinals_keep_the_full_cardinal(self):
        assert normalise("21st 22nd 23rd 31st 101st", "en") == (
            "TWENTY ONE TWENTY TWO TWENTY THREE THIRTY ONE ONE HUNDRED ONE"
        )
        assert normalise("1ST 2ND 3RD 11TH 21ST", "en") == "FIRST SECOND THIRD ELEVEN TWENTY ONE"

    def test_a_digit_glued_to_a_word(self):
        assert normalise("5g", "en") == "FIVE G"

    def test_nothing_in_nothing_out(self):
        assert normalise("", "en") == ""
        assert normalise("… — €", "en") == ""

    def test_a_result_does_not_change_when_normalised_again(self):
        text = normalise("It’s 1,234 metres (50%), isn’t it?", "en")

        assert normalise(text, "en") == text


class TestSpanish:
    def test_punctuation_and_case(self):
        text = "Señor Presidente, me he abstenido."
        assert normalise(text, "es") == "señor presidente me he abstenido"

    def test_spanish_question_marks_go_and_accents_stay(self):
        text = "¿Qué tenemos que pensar, quienes no nos vemos reconocidos y respetados en ella?"
        assert (
            normalise(text, "es")
            == "qué tenemos que pensar quienes no nos vemos reconocidos y respetados en ella"
        )

    def test_upper_case_accents_stay(self):
        assert normalise("Él dijo: «¡Hola!»", "es") == "él dijo hola"

    def test_an_apostrophe_is_dropped_without_a_space(self):
        assert normalise("O'Brien", "es") == "obrien"

    def test_a_hyphen_separates_words(self):
        assert normalise("no-lo", "es") == "no lo"

    def test_foreign_letters_fold_to_spanish_ones(self):
        assert normalise("Ça Straße", "es") == "ca strasse"

    def test_an_ordinary_number(self):
        assert normalise("el artículo 45", "es") == "el artículo cuarenta y cinco"
        assert normalise("140 millones", "es") == "ciento cuarenta millones"

    def test_hundreds(self):
        assert normalise("100 101 500", "es") == "cien ciento uno quinientos"

    def test_the_twenties(self):
        assert normalise("20 21 22 23 24 25 26 27 28 29", "es") == (
            "veinte veintiuno veintidós veintitrés veinticuatro veinticinco veintiséis "
            "veintisiete veintiocho veintinueve"
        )
        assert normalise("129 2029", "es") == "ciento veintinueve dos mil veintinueve"

    def test_one_shortens_before_mil_inside_a_larger_number(self):
        assert normalise("101.000", "es") == "ciento un mil"
        assert normalise("121.000", "es") == "ciento veintiún mil"
        assert normalise("1.001.000", "es") == "un millón mil"
        assert normalise("21.021.000.000", "es") == "veintiún mil veintiún millones"

    def test_thousands_and_decimals(self):
        assert normalise("1.234", "es") == "mil doscientos treinta y cuatro"
        assert normalise("1.234,50", "es") == "mil doscientos treinta y cuatro coma cinco cero"
        assert normalise("21.000", "es") == "veintiún mil"

    @pytest.mark.parametrize(
        ("token", "expected"),
        [
            ("1,2,3", "uno dos tres"),
            ("08.08.08", "ocho ocho ocho"),
            ("1.2,3", "uno dos tres"),
            (
                "1.234.567,89",
                "un millón doscientos treinta y cuatro mil "
                "quinientos sesenta y siete coma ocho nueve",
            ),
        ],
    )
    def test_multipart_numbers_and_grouped_decimals(self, token, expected):
        assert normalise(token, "es") == expected

    def test_years(self):
        assert normalise("el año 2009", "es") == "el año dos mil nueve"
        assert normalise("el año 2010", "es") == "el año dos mil diez"

    def test_millions(self):
        assert normalise("1.000.000 2.000.000", "es") == "un millón dos millones"

    def test_percent_and_ordinal_marker(self):
        assert normalise("50%", "es") == "cincuenta por ciento"
        assert normalise("1º 2ª", "es") == "uno dos"

    def test_abbreviations(self):
        assert normalise("P.I.", "es") == "p i"

    def test_a_result_does_not_change_when_normalised_again(self):
        text = normalise("En 2010, el 5% (1.234 firmas), ¿no?", "es")

        assert normalise(text, "es") == text


def test_a_language_without_a_normaliser_is_refused():
    with pytest.raises(ValueError, match="no normaliser"):
        Normaliser("fr")


def test_the_normaliser_object_matches_the_function():
    assert Normaliser("en")("Hello, world.") == normalise("Hello, world.", "en")
