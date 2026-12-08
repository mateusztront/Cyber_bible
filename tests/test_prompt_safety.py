"""Prompts Midjourney may refuse (8 Dec: "...to a virgin Mary...") and how the app reports it."""

from unittest.mock import MagicMock, patch

import pytest

import create_graphic as cg
from libs.midjourney.midjourney_api import MidjourneyApi, PromptNotStarted
from prompt_generator import extract_theme_keywords, find_risky_words, suggest_safer_prompt

TODAY = (
    "the angel Gabriel was sent from God to a city of Galilee, named Nazareth, to a virgin Mary "
    "in style woodcut print, Gothic arch frame, layered paper-cut, indigo gold sage ivory, "
    "elongated medieval silhouettes, single candle flame, quiet night, empty indigo sky above "
    "--ar 1:1 --no text, letters"
)


class TestRiskyWords:
    def test_todays_prompt(self):
        assert find_risky_words(TODAY) == ["virgin"]
        safer = suggest_safer_prompt(TODAY)
        assert "to a maiden Mary in style woodcut print" in safer
        assert safer.endswith("--ar 1:1 --no text, letters")

    def test_case_is_kept_and_words_not_parts(self):
        assert suggest_safer_prompt("The Virgin Mary, VIRGIN") == "The Maiden Mary, MAIDEN"
        assert find_risky_words("bloodline, killer whale, virginal light") == []

    def test_word_without_replacement_is_flagged_but_kept(self):
        assert find_risky_words("naked tree, blood moon") == ["naked", "blood"]
        assert suggest_safer_prompt("naked tree, blood moon") == "naked tree, crimson moon"

    def test_clean_prompt(self):
        assert find_risky_words("Annunciation, angel Gabriel and Mary, lily") == []

    def test_generator_no_longer_writes_virgin_mary(self):
        themes = extract_theme_keywords("Anioł Gabriel został posłany do Maryi... Maryja rzekła")
        assert not any("virgin" in t.lower() for t in themes)

    def test_check_endpoint(self):
        assert cg.check_cover_prompt(TODAY)["risky"] == ["virgin"]
        assert cg.check_cover_prompt("Mary") == {"risky": [], "suggestion": "Mary"}


class TestImagineFailsFast:
    @pytest.fixture
    def api(self):
        api = MidjourneyApi("tok", "app", "guild", "chan", "v", "id")
        api._send_imagine_command = MagicMock()
        return api

    @staticmethod
    def _clock(*times):
        it = iter(times)
        last = [0]

        def now():
            try:
                last[0] = next(it)
            except StopIteration:
                pass
            return last[0]
        return now

    def test_nothing_posted_means_refused(self, api):
        api._get_matching_midjourney_message = MagicMock(return_value=None)
        with patch("libs.midjourney.midjourney_api.time.sleep") as sleep, \
             patch("libs.midjourney.midjourney_api.time.time", side_effect=self._clock(0, 10, 10, 80, 80)):
            with pytest.raises(PromptNotStarted, match="most likely refused it.*only visible to you in Discord"):
                api.imagine(TODAY, timeout=180)
        assert sleep.call_count == 2  # gave up after ~75s, not 180s

    def test_started_but_slow_is_a_plain_timeout(self, api):
        in_progress = {"id": "m", "content": "**" + TODAY + "** (Waiting to start)", "components": []}
        api._get_matching_midjourney_message = MagicMock(return_value=in_progress)
        with patch("libs.midjourney.midjourney_api.time.sleep"), \
             patch("libs.midjourney.midjourney_api.time.time", side_effect=self._clock(0, 10, 10, 100, 100, 200)):
            with pytest.raises(TimeoutError, match="started the image but didn't finish") as exc:
                api.imagine(TODAY, timeout=180)
        assert not isinstance(exc.value, PromptNotStarted)


class TestGridErrorMessage:
    def test_refused_prompt_names_the_word(self, tmp_path):
        mj = MagicMock()
        mj.generate_grid.side_effect = PromptNotStarted("Midjourney didn't start this prompt within 75s.")
        with patch.object(cg, "MidjourneyWrapper", return_value=mj), patch.object(cg, "WEB_DIR", tmp_path):
            result = cg.generate_cover_grid("2026-12-08", TODAY, "EWANGELIA")
        assert result["refused"] is True
        assert result["error"].endswith("Words in this prompt it often refuses: 'virgin'.")
