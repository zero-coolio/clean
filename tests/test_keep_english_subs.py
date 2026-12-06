"""An untagged subtitle is English and is kept (CLEAN-29).

Steve, 2026-12-06: "keep english subtitle files", after a run trashed 15
Hell's Kitchen subtitles that were all English and all named by CleanMedia.

Two defects caused it:

1. `"eng" in stem` was an unanchored substring, so "A Devilish Chall-eng-e"
   counted as English and survived while "Hell Hath No Fury" did not. The same
   class of bug as SAMPLE_PATTERNS matching "Bulletproof".
2. With no language tag the function returned False, and the caller deletes on
   `not is_english_subtitle(...)`. An untagged .srt is the normal shape of a
   release's own English subtitles, so absence of evidence was being read as
   evidence of foreignness.

base.py's call site already documented the intended contract. The helper simply
never matched it.
"""
import pytest

from src.utils import is_english_subtitle


class TestTheFilesThatWereLost:
    @pytest.mark.parametrize("name", [
        "Hell's.Kitchen.(2005).S20E14.Hell.Hath.No.Fury.srt",
        "Hell's.Kitchen.(2005).S20E06.A.Ramsay.Birthday.in.Hell!.srt",
        "Hell's.Kitchen.(2005).S20E03.Come.Hell.or.High.Water!.srt",
        "Hell's.Kitchen.(2005).S20E02.Temping.the.Meat.srt",
        "Hell's.Kitchen.(2005).S20E12.All.Hell.Breaks.Loose.srt",
    ])
    def test_kept(self, name):
        assert is_english_subtitle(name), f"{name} would be deleted"


class TestUntaggedIsKept:
    @pytest.mark.parametrize("name", [
        "Show.S01E01.srt", "movie.srt", "Some.Show.(2020).S03E07.A.Title.srt",
        "Breaking.Bad.S01E01.Pilot.sub", "x.vtt", "y.ass",
    ])
    def test_kept(self, name):
        assert is_english_subtitle(name)


class TestPositiveEnglishTags:
    @pytest.mark.parametrize("name", [
        "Show.S01E01.en.srt", "Show.S01E01.eng.srt", "Show.S01E01.English.srt",
        "English.srt", "eng.srt", "SDH.eng.HI.srt", "Show-eng.srt", "Show[eng].srt",
    ])
    def test_kept(self, name):
        assert is_english_subtitle(name)


class TestForeignTagsAreStillDiscarded:
    @pytest.mark.parametrize("name", [
        "Show.S01E01.spa.srt", "Show.S01E01.Spanish.srt", "Show.S01E01.French.srt",
        "Show.S01E01.ger.srt", "Show.S01E01.Russian.srt", "2_Spanish.srt",
        "Show.S01E01.pt-BR.Portuguese.srt", "Show.S01E01.jpn.srt",
    ])
    def test_discarded(self, name):
        assert not is_english_subtitle(name)


class TestNoAccidentalSubstringMatches:
    """A wrong hit either way deletes a file, so both directions are anchored."""

    @pytest.mark.parametrize("name", [
        "Spartacus.S01E01.srt",          # "spa" inside Spartacus
        "Capital.S01E01.srt",            # "ita" inside Capital
        "The.Avengers.S01E01.srt",       # "eng" inside Avengers
        "Revenge.S01E01.srt",            # "eng" inside Revenge
        "Stonehenge.Decoded.srt",        # "eng" inside Stonehenge
        "Gerrymandering.S01E01.srt",     # "ger" inside Gerrymandering
        "Thailand.Diaries.S01E01.srt",   # "tha" inside Thailand
    ])
    def test_untagged_despite_lookalike(self, name):
        assert is_english_subtitle(name), f"{name} must not be read as foreign"


class TestNonSubtitlesAreNotSubtitles:
    @pytest.mark.parametrize("name", ["notes.nfo", "video.mkv", "art.jpg"])
    def test_not_a_subtitle(self, name):
        assert not is_english_subtitle(name)


class TestTwoLetterCodes:
    """Releases use 2-letter codes, but only in the final slot.

    Recognised anywhere, ".it." and ".no." would condemn "Show.It.Is" and
    "Just.Say.No". "it", "no", "id", "he", "ms", "ta", "te", "ml" and "hi" are
    excluded entirely as English words or, for "hi", ambiguous with
    hearing-impaired; their 3-letter forms still match anywhere.
    """

    @pytest.mark.parametrize("name", [
        "Letterkenny.S05E01.fr.srt", "Show.S01E01.es.srt",
        "Show.S01E01.de.forced.srt", "Show.S01E01.ru.sdh.srt",
    ])
    def test_final_slot_code_is_foreign(self, name):
        assert not is_english_subtitle(name)

    @pytest.mark.parametrize("name", [
        "Show.It.Is.srt", "Just.Say.No.srt", "Show.S01E01.hi.srt",
        "The.Big.No.srt",
    ])
    def test_english_words_are_not_codes(self, name):
        assert is_english_subtitle(name)

    def test_three_letter_forms_still_work_anywhere(self):
        assert not is_english_subtitle("Show.S01E01.hin.forced.srt")
        assert not is_english_subtitle("Show.ita.S01E01.srt")
