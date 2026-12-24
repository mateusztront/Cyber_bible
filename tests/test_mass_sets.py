"""Days with several sets of readings (Christmas: four Masses) and picking one."""

import json
from unittest.mock import MagicMock, patch

import pytest
from bs4 import BeautifulSoup

import create_graphic as cg

DAY = "2026-12-25"
BASE = f"{cg.LITURGY_URL_PL}/{DAY}"

TOC = f"""
<div class="content_index">
 <a href="{BASE}/1#c">Liturgia Słowa wg lekcjonarza z 2015 roku - Msza Wigilii</a>
 <a href="{BASE}/2#c">Liturgia Słowa do odsłuchania (Msza Wigilii - wideo)</a>
 <a href="{BASE}/3#c">Liturgia Słowa wg lekcjonarza z 2015 roku - Msza w nocy</a>
 <a href="{BASE}/4#c">Liturgia Słowa do odsłuchania (Msza w nocy - wideo)</a>
 <a href="{BASE}/5#c">Liturgia Słowa wg lekcjonarza z 2015 roku - Msza o świcie</a>
 <a href="{BASE}/6#c">Liturgia Słowa do odsłuchania (Msza o świcie - wideo)</a>
 <a href="{BASE}/7#c">Liturgia Słowa wg lekcjonarza z 2015 roku - Msza w dzień</a>
 <a href="{BASE}/8#c">Liturgia Słowa do odsłuchania (Msza w dzień - wideo)</a>
 <a href="{BASE}/9#c">Liturgia Słowa według starego lekcjonarza</a>
</div>"""


def _readings(first, first_title, psalm, gospel, gospel_title, evangelist):
    lines = [
        "PIERWSZE CZYTANIE", first, first_title, "Czytanie z Księgi proroka Izajasza",
        "Tekst pierwszego czytania.", "Oto słowo Boże.",
        "PSALM RESPONSORYJNY", psalm, "Refren: Dziś się narodził Chrystus Pan.", "Zwrotka psalmu.", "Refren.",
        "DRUGIE CZYTANIE", "Tt 2, 11-14", "Ukazała się łaska Boga",
        "Czytanie z Listu świętego Pawła Apostoła do Tytusa", "Tekst drugiego czytania.", "Oto słowo Boże.",
        "ŚPIEW PRZED EWANGELIĄ", "Łk 2, 10-11", "Aklamacja: Alleluja, alleluja, alleluja.",
        "Oto zwiastuję wam radość wielką.", "Aklamacja: Alleluja, alleluja, alleluja.",
        "EWANGELIA", gospel, gospel_title, f"Słowa Ewangelii według Świętego {evangelist}",
        "Tekst Ewangelii.", "Oto słowo Pańskie.",
    ]
    return "\n".join(lines)


SETS = {
    1: _readings("Iz 62, 1-5", "Bóg miłuje swój naród", "Ps 89", "Mt 1, 18-25", "Narodzenie Jezusa", "Mateusza"),
    3: _readings("Iz 9, 1-3. 5-6", "Syn został nam dany", "Ps 96", "Łk 2, 1-14", "Narodzenie Pana Jezusa", "Łukasza"),
    5: _readings("Iz 62, 11-12", "Przyszedł Zbawiciel", "Ps 97", "Łk 2, 15-20", "Pasterze w Betlejem", "Łukasza"),
    7: _readings("Iz 52, 7-10", "Cała ziemia zobaczy", "Ps 98", "J 1, 1-18", "Słowo stało się ciałem", "Jana"),
}


def _page(body, toc=""):
    html = (f'<html><body><div class="txt__rich-area">nav</div>'
            f'<div class="txt__rich-area">{toc}{body}</div></body></html>')
    resp = MagicMock(status_code=200, content=html.encode("utf-8"))
    resp.raise_for_status = MagicMock()
    return resp


def _fake_fetch(url):
    if url == BASE:
        return _page(SETS[1].replace("\n", "<br>\n"), TOC)
    page = int(url.rsplit("/", 1)[1])
    return _page(SETS[page].replace("\n", "<br>\n"), TOC)


@pytest.fixture
def site():
    cg._mass_sets_cache.clear()
    with patch.object(cg, "_fetch_liturgy_page", side_effect=_fake_fetch) as fetch, \
         patch.object(cg, "_brewiarz_has_second_reading", return_value=True):
        yield fetch
    cg._mass_sets_cache.clear()


class TestExtractMassSets:
    def test_christmas_toc(self):
        idx = BeautifulSoup(TOC, "html.parser").find("div", "content_index")
        assert cg._extract_mass_sets(idx) == [
            ("Msza Wigilii", 1), ("Msza w nocy", 3), ("Msza o świcie", 5), ("Msza w dzień", 7),
        ]

    def test_not_treated_as_easter_vigil_parts(self):
        idx = BeautifulSoup(TOC, "html.parser").find("div", "content_index")
        assert cg._extract_vigil_page_nums(idx) == set()

    def test_ordinary_day_toc(self):
        toc = ('<div class="content_index"><a href="/x/2026-11-22/1#c">Liturgia Słowa wg lekcjonarza z 2015 roku</a>'
               '<a href="/x/2026-11-22/2#c">Liturgia Słowa do odsłuchania (wersja wideo)</a></div>')
        idx = BeautifulSoup(toc, "html.parser").find("div", "content_index")
        assert cg._extract_mass_sets(idx) == []


class TestPickingASet:
    def test_get_mass_sets_lists_gospels(self, site):
        sets = cg.get_mass_sets(DAY)
        assert [(s["label"], s["page"]) for s in sets] == [
            ("Msza Wigilii", 1), ("Msza w nocy", 3), ("Msza o świcie", 5), ("Msza w dzień", 7),
        ]
        assert [s["gospel"].replace(" ", "") for s in sets] == ["Mt1,18-25", "Łk2,1-14", "Łk2,15-20", "J1,1-18"]

    def test_each_set_has_its_own_readings(self, site):
        night = cg.get_readings_for_cover(DAY, 0, 3)
        day = cg.get_readings_for_cover(DAY, 0, 7)
        default = cg.get_readings_for_cover(DAY)
        assert "Łk 2, 1-14" in cg.get_full_reading_text(DAY, "EWANGELIA", 0, 3)
        assert "J 1, 1-18" in cg.get_full_reading_text(DAY, "EWANGELIA", 0, 7)
        assert "Mt 1, 18-25" in cg.get_full_reading_text(DAY, "EWANGELIA")  # page's own set
        assert list(night) == list(day) == list(default)
        fetched = [c.args[0] for c in site.call_args_list]
        assert f"{BASE}/3" in fetched and f"{BASE}/7" in fetched

    def test_sets_are_cached_separately(self, site):
        cg.get_readings_for_cover(DAY, 0, 3)
        cg.get_readings_for_cover(DAY, 0, 3)
        cg.get_readings_for_cover(DAY, 0, 7)
        fetched = [c.args[0] for c in site.call_args_list]
        assert fetched.count(f"{BASE}/3") == 1 and fetched.count(f"{BASE}/7") == 1

    def test_ordinary_day_has_no_sets(self):
        cg._mass_sets_cache.clear()
        page = _page(SETS[7].replace("\n", "<br>\n"))
        with patch.object(cg, "_fetch_liturgy_page", return_value=page):
            assert cg.get_mass_sets("2026-12-28") == []

    def test_draw_post_uses_the_chosen_set(self, site, tmp_path):
        with patch.object(cg, "WEB_DIR", tmp_path), \
             patch.object(cg, "_generate_reading_images", return_value=[]) as gen, \
             patch.object(cg, "_generate_psalm_image", return_value="PSALM.jpg"):
            cg.draw_post(DAY, 0, 7)
        assert gen.call_args.args[0]["EWANGELIA"][0].replace(" ", "") == "J1,1-18"


class TestTwoPostsOneDate:
    def _setup(self, tmp_path):
        from PIL import Image
        post = tmp_path / DAY
        post.mkdir()
        Image.new("RGB", (50, 50), "white").save(post / "mateusztront.jpg")
        (post / "EWANGELIA.jpg").write_bytes(b"x")
        return post

    def _publish(self, tmp_path, label, force=False, ok=True):
        client = MagicMock()
        if ok:
            client.album_upload.return_value = MagicMock(code="C-" + label[-5:])
        else:
            client.album_upload.side_effect = RuntimeError("Instagram down")
        with patch.object(cg, "WEB_DIR", tmp_path), patch.object(cg, "login_user", return_value=client):
            return cg.publish(DAY, "caption", force, "", ["instagram"], label)

    def test_second_mass_after_first(self, tmp_path):
        self._setup(tmp_path)
        assert self._publish(tmp_path, "Msza w nocy") == ""
        with patch.object(cg, "WEB_DIR", tmp_path):
            assert cg.get_publish_report(DAY)["instagram"]["mass_set"] == "Msza w nocy"

        # Without force the date counts as published; the page asks, then forces
        assert self._publish(tmp_path, "Msza w dzień").startswith("The post for 2026-12-25 was already published")
        assert self._publish(tmp_path, "Msza w dzień", force=True) == ""
        with patch.object(cg, "WEB_DIR", tmp_path):
            assert cg.get_publish_report(DAY)["instagram"]["mass_set"] == "Msza w dzień"

    def test_failed_second_post_keeps_first_label(self, tmp_path):
        post = self._setup(tmp_path)
        self._publish(tmp_path, "Msza w nocy")
        assert self._publish(tmp_path, "Msza w dzień", force=True, ok=False).startswith("Failed")
        data = json.loads((post / "_published.json").read_text())
        assert data["platforms"]["instagram"]["mass_set"] == "Msza w nocy"

    def test_no_label_on_ordinary_days(self, tmp_path):
        self._setup(tmp_path)
        assert self._publish(tmp_path, "") == ""
        with patch.object(cg, "WEB_DIR", tmp_path):
            assert cg.get_publish_report(DAY)["instagram"]["mass_set"] == ""
