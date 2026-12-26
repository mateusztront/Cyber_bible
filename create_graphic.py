"""
Main content processor for Cyber Bible.
Handles scraping liturgical readings, generating images, and publishing to Instagram.
"""

import itertools
import json
import logging
import math
import os
import re
import time
from datetime import datetime
from functools import reduce
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import eel
import requests
from bs4 import BeautifulSoup
from PIL import Image
from pydantic import ValidationError

from config import (
    BACKGROUND_IMAGE,
    IMAGE_SIZE,
    FONT_SIZE_DEFAULT,
    FONT_SIZE_MAX,
    FONT_SIZE_PSALM,
    FONT_SIZE_MIN,
    FONT_SIZE_READABLE,
    WEB_DIR,
    LITURGY_URL_PL,
    BREWIARZ_URL,
    DEFAULT_HASHTAGS,
    MAX_CAROUSEL_IMAGES,
    EASTER_VIGIL_OT_READING_INDICES,
    PASSION_SPLIT_THRESHOLD,
    PASSION_MIN_BODY_CHARS,
)
from draw_posts import (
    draw_text,
    draw_text_pagination_first,
    draw_text_pagination_middle,
    draw_text_pagination_second,
    draw_psalm,
    count_body_lines,
    count_intro_lines,
)
from login import login_user
import social
from midjourney_wrapper import MidjourneyWrapper, extract_upscale_buttons, extract_vary_buttons
import cover_history
from libs.midjourney.midjourney_api import PromptNotStarted
from prompt_generator import find_risky_words, suggest_safer_prompt
from prompt_generator import generate_midjourney_prompt, generate_prompt_variations

logger = logging.getLogger(__name__)

# Polish to English Bible book name mapping
POLISH_TO_ENGLISH_BOOKS = {
    # Old Testament
    "Rdz": "Genesis", "Wj": "Exodus", "Kpł": "Leviticus", "Lb": "Numbers",
    "Pwt": "Deuteronomy", "Joz": "Joshua", "Sdz": "Judges", "Rt": "Ruth",
    "1 Sm": "1 Samuel", "2 Sm": "2 Samuel", "1 Krl": "1 Kings", "2 Krl": "2 Kings",
    "1 Krn": "1 Chronicles", "2 Krn": "2 Chronicles", "Ezd": "Ezra", "Ne": "Nehemiah",
    "Tb": "Tobit", "Jdt": "Judith", "Est": "Esther", "1 Mch": "1 Maccabees",
    "2 Mch": "2 Maccabees", "Hi": "Job", "Ps": "Psalms", "Prz": "Proverbs",
    "Koh": "Ecclesiastes", "Pnp": "Song of Solomon", "Mdr": "Wisdom", "Syr": "Sirach",
    "Iz": "Isaiah", "Jr": "Jeremiah", "Lm": "Lamentations", "Ba": "Baruch",
    "Ez": "Ezekiel", "Dn": "Daniel", "Oz": "Hosea", "Jl": "Joel", "Am": "Amos",
    "Ab": "Obadiah", "Jon": "Jonah", "Mi": "Micah", "Na": "Nahum", "Ha": "Habakkuk",
    "So": "Zephaniah", "Ag": "Haggai", "Za": "Zechariah", "Ml": "Malachi",
    # New Testament
    "Mt": "Matthew", "Mk": "Mark", "Łk": "Luke", "J": "John",
    "Dz": "Acts", "Rz": "Romans", "1 Kor": "1 Corinthians", "2 Kor": "2 Corinthians",
    "Ga": "Galatians", "Ef": "Ephesians", "Flp": "Philippians", "Kol": "Colossians",
    "1 Tes": "1 Thessalonians", "2 Tes": "2 Thessalonians", "1 Tm": "1 Timothy",
    "2 Tm": "2 Timothy", "Tt": "Titus", "Flm": "Philemon", "Hbr": "Hebrews",
    "Jk": "James", "1 P": "1 Peter", "2 P": "2 Peter", "1 J": "1 John",
    "2 J": "2 John", "3 J": "3 John", "Jud": "Jude", "Ap": "Revelation",
}


def _create_background() -> Image.Image:
    """Create tiled background image from paper texture."""
    if not BACKGROUND_IMAGE.exists():
        logger.warning(f"Background image not found: {BACKGROUND_IMAGE}")
        return Image.new("RGB", (IMAGE_SIZE, IMAGE_SIZE), "white")

    with Image.open(BACKGROUND_IMAGE) as texture:
        background = Image.new("RGB", (IMAGE_SIZE, IMAGE_SIZE), "white")
        tex_width, tex_height = texture.size

        x = 0
        while x < IMAGE_SIZE:
            y = 0
            while y < IMAGE_SIZE:
                background.paste(texture, (x, y))
                y += tex_height
            x += tex_width

    return background


def _get_liturgical_year(date_str: str) -> str:
    """Determine liturgical year (A, B, or C) from date string.

    Sunday cycle: Year A=2023/2026/2029, Year B=2024/2027/2030, Year C=2025/2028/2031,
    i.e. year % 3 maps 1→A, 2→B, 0→C.
    """
    year = int(date_str[:4])
    return {0: "C", 1: "A", 2: "B"}[year % 3]


# Matches Gospel year-variant headers: "EWANGELIA W ROKU B" or "EWANGELIA W LATACH B i C".
_GOSPEL_VARIANT_RE = re.compile(
    r"^EWANGELIA W (?:ROKU|LATACH)\s+([ABC](?:\s*(?:,|i)\s*[ABC])*)\s*$"
)


def _extract_vigil_page_nums(idx_div) -> set:
    """Extract sub-page numbers from a content_index div, but only when its
    links are reading names (Easter Vigil: "TRZECIE CZYTANIE",
    "EWANGELIA W ROKU A", ...) — those are parts of a single liturgy that must
    be combined. Links naming whole formularies ("Czytania mszalne z dnia" /
    "wigilii", "Msza w nocy", video versions) are alternative Masses; the base
    page already holds the first (day) set, so no pages are returned for them.
    """
    reading_markers = ("CZYTANIE", "PSALM", "EWANGELIA")
    page_nums = set()
    for a in idx_div.find_all("a", href=True):
        text = a.get_text().upper()
        # Skip old lectionary link
        if "STAREGO" in text:
            continue
        if not any(marker in text for marker in reading_markers):
            continue
        match = re.search(r"/(\d+)#", a["href"])
        if match:
            page_nums.add(int(match.group(1)))
    return page_nums


_MASS_SET_RE = re.compile(r"lekcjonarza z \d{4} roku\s*[-–—]\s*(.+)$", re.IGNORECASE)


def _extract_mass_sets(idx_div) -> List[tuple]:
    """
    Alternative sets of readings on one page, as (label, sub-page number), in
    page order. Christmas has four, one per Mass: links "Liturgia Słowa wg
    lekcjonarza z 2015 roku - Msza Wigilii / w nocy / o świcie / w dzień".
    Video versions and the old lectionary are left out. The page itself shows
    the first set.
    """
    sets = []
    for a in idx_div.find_all("a", href=True):
        text = " ".join(a.get_text().split())
        upper = text.upper()
        if "WIDEO" in upper or "STAREGO" in upper:
            continue
        match = _MASS_SET_RE.search(text)
        page = re.search(r"/(\d+)#", a["href"]) or re.search(r"/(\d+)/?$", a["href"])
        if match and page:
            sets.append((match.group(1).strip(), int(page.group(1))))
    return sets


# liturgia.wiara.pl sometimes answers slowly or not at all for a while, so
# every page is tried a few times before giving up.
LITURGY_FETCH_ATTEMPTS = 3
LITURGY_FETCH_TIMEOUT = 20
LITURGY_RETRY_DELAYS = (2, 5)  # seconds before the 2nd and 3rd attempt
LITURGY_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/130.0 Safari/537.36",
    "Accept-Language": "pl,en;q=0.8",
}

# One Load Readings asks for the same date several times (first-reading
# options, cover list, one tab per reading), so a scraped page is reused for a
# few minutes instead of being downloaded again each time.
CONTENT_CACHE_SECONDS = 10 * 60
_content_cache: Dict[str, tuple] = {}


class ReadingsUnavailable(Exception):
    """liturgia.wiara.pl couldn't be reached or had no readings; message is for the user."""


def _fetch_liturgy_page(url: str) -> requests.Response:
    """GET a liturgia.wiara.pl page, retrying timeouts, dropped connections and 5xx."""
    last_error: Optional[Exception] = None
    for attempt in range(LITURGY_FETCH_ATTEMPTS):
        if attempt:
            time.sleep(LITURGY_RETRY_DELAYS[min(attempt - 1, len(LITURGY_RETRY_DELAYS) - 1)])
        try:
            response = requests.get(url, timeout=LITURGY_FETCH_TIMEOUT, headers=LITURGY_HEADERS)
        except requests.RequestException as e:
            last_error = e
            logger.warning(f"{url}: attempt {attempt + 1}/{LITURGY_FETCH_ATTEMPTS} failed: {e}")
            continue
        if response.status_code >= 500 or response.status_code == 429:
            last_error = requests.HTTPError(f"HTTP {response.status_code}", response=response)
            logger.warning(f"{url}: attempt {attempt + 1}/{LITURGY_FETCH_ATTEMPTS} got HTTP {response.status_code}")
            continue
        response.raise_for_status()
        return response
    raise ReadingsUnavailable(
        f"liturgia.wiara.pl didn't answer after {LITURGY_FETCH_ATTEMPTS} tries ({last_error}). "
        "Try again in a minute."
    )


def _scrape_content_list(thedate: str, mass_set: int = 0) -> List[str]:
    """
    Raw content lines for a date (cached for a few minutes; see _content_cache).
    mass_set: sub-page of one of the date's alternative sets of readings
    (get_mass_sets), or 0 for the page itself.
    """
    key = f"{thedate}#{int(mass_set or 0)}" if mass_set else thedate
    cached = _content_cache.get(key)
    if cached and time.monotonic() - cached[0] < CONTENT_CACHE_SECONDS:
        return list(cached[1])
    content_list = _download_content_list(thedate, int(mass_set or 0))
    _content_cache[key] = (time.monotonic(), list(content_list))
    return content_list


def _download_mass_set(thedate: str, mass_set: int) -> List[str]:
    """Content lines of one alternative set of readings (a sub-page)."""
    response = _fetch_liturgy_page(f"{LITURGY_URL_PL}/{thedate}/{mass_set}")
    soup = BeautifulSoup(response.content, "html.parser")
    areas = soup.find_all("div", "txt__rich-area")
    if len(areas) < 2:
        raise ReadingsUnavailable(f"No readings found on liturgia.wiara.pl for {thedate}, set {mass_set}")
    area = areas[1]
    for ci in area.find_all("div", "content_index"):
        ci.decompose()
    return area.get_text().split("\n")


def _download_content_list(thedate: str, mass_set: int = 0) -> List[str]:
    """Fetch raw content list for a given date, handling paginated vigil pages."""
    if mass_set:
        return _download_mass_set(thedate, mass_set)
    url = f"{LITURGY_URL_PL}/{thedate}"
    response = _fetch_liturgy_page(url)

    soup = BeautifulSoup(response.content, "html.parser")
    content_areas = soup.find_all("div", "txt__rich-area")

    if len(content_areas) < 2:
        raise ReadingsUnavailable(
            f"No readings found on liturgia.wiara.pl for {thedate} — the page layout may have changed"
        )

    # Check for vigil pagination (content_index div with sub-page links)
    idx_div = soup.find("div", "content_index")
    if idx_div:
        page_nums = _extract_vigil_page_nums(idx_div)

        if len(page_nums) > 1:
            logger.info(f"Vigil pagination detected: {len(page_nums)} sub-pages")
            combined: List[str] = []
            for page_num in sorted(page_nums):
                page_url = f"{LITURGY_URL_PL}/{thedate}/{page_num}"
                page_resp = _fetch_liturgy_page(page_url)
                page_soup = BeautifulSoup(page_resp.content, "html.parser")
                page_areas = page_soup.find_all("div", "txt__rich-area")
                if len(page_areas) >= 2:
                    area = page_areas[1]
                    # Remove content_index TOC to avoid duplicate markers
                    for ci in area.find_all("div", "content_index"):
                        ci.decompose()
                    combined.extend(area.get_text().split("\n"))
            return combined

    return content_areas[1].get_text().split("\n")


def _normalize_vigil_markers(content_list: List[str], thedate: str) -> List[str]:
    """Normalize vigil-specific markers and content before standard processing."""
    result = content_list.copy()
    liturgical_year = _get_liturgical_year(thedate)

    # Remove noise lines (embedded video/social references)
    result = [
        line for line in result
        if line.strip() != "Maskacjusz TV"
        and not line.strip().startswith("#")
        and line.strip() != "Nie mówi się: Oto słowo Boże."
    ]

    # Uppercase variant suffixes so _normalize_readings can handle them
    variant_replacements = [
        ("PIERWSZE CZYTANIE dłuższe", "PIERWSZE CZYTANIE DŁUŻSZE"),
        ("PIERWSZE CZYTANIE krótsze", "PIERWSZE CZYTANIE KRÓTSZE"),
        ("DRUGIE CZYTANIE dłuższe", "DRUGIE CZYTANIE DŁUŻSZE"),
        ("DRUGIE CZYTANIE krótsze", "DRUGIE CZYTANIE KRÓTSZE"),
    ]
    for old, new in variant_replacements:
        for i, text in enumerate(result):
            if text.strip() == old:
                result[i] = new

    # Normalize epistle marker
    for i, text in enumerate(result):
        if "ÓSME CZYTANIE" in text and "EPISTOŁA" in text.upper():
            result[i] = "ÓSME CZYTANIE"

    # Select correct Gospel year variant, remove others.
    # Markers come in two shapes:
    #   "EWANGELIA W ROKU X"        (single year)
    #   "EWANGELIA W LATACH X i Y"  (two years; rarer: "X, Y i Z")
    # Find every variant header, parse the set of years it covers, keep the
    # one that includes the current liturgical_year, drop the rest.
    variants = []
    for i, text in enumerate(result):
        m = _GOSPEL_VARIANT_RE.match(text.strip())
        if m:
            years = set(re.findall(r"[ABC]", m.group(1)))
            variants.append((i, years))

    keep_idx = next((i for i, ys in variants if liturgical_year in ys), None)
    if keep_idx is not None:
        result[keep_idx] = "EWANGELIA"

    # Delete other variants' sections (reverse order so earlier indices stay valid)
    for i, _ys in sorted(variants, key=lambda v: v[0], reverse=True):
        if i == keep_idx:
            continue
        end = i + 1
        for j in range(i + 1, len(result)):
            line = result[j].strip()
            if line == "Oto słowo Pańskie.":
                end = j + 1
                break
            if line == "EWANGELIA" or _GOSPEL_VARIANT_RE.match(line):
                end = j
                break
        del result[i:end]

    return result


def _mark_psalm_stanza_refrains(content_list: List[str]) -> List[str]:
    """
    Convert the source's blank-line stanza breaks inside psalm sections into
    "Refren" markers, and close the last stanza with one — refrain placement
    then follows the actual stanza structure instead of assumed stanza
    lengths. Must run before blank lines are discarded. Psalms without
    blank-line breaks are left unchanged; _add_psalm_refrains falls back to
    fixed positions for those.
    """
    out: List[str] = []
    i = 0
    n = len(content_list)
    while i < n:
        if not content_list[i].strip().endswith("PSALM RESPONSORYJNY"):
            out.append(content_list[i])
            i += 1
            continue

        # Section runs until the next all-caps header (DRUGIE CZYTANIE,
        # ŚPIEW PRZED EWANGELIĄ, a numbered vigil psalm, ...)
        end = n
        for k in range(i + 1, n):
            s = content_list[k].strip()
            if s and s == s.upper() and any(c.isalpha() for c in s):
                end = k
                break

        # Split the section body into blank-separated blocks
        blocks: List[List[str]] = []
        current: List[str] = []
        for line in content_list[i + 1 : end]:
            if line.strip():
                current.append(line)
            elif current:
                blocks.append(current)
                current = []
        if current:
            blocks.append(current)

        # Header block = reference + refrain line(s); numbered alternative
        # refrains directly after a bare "Refren:" belong to it as well
        while (
            len(blocks) > 1
            and any(b.strip().startswith("Refren") for b in blocks[0])
            and all(_ALT_REFRAIN_RE.match(b.strip()) for b in blocks[1])
        ):
            blocks[0] += blocks.pop(1)

        has_refrain_header = blocks and any(
            b.strip().startswith("Refren") for b in blocks[0]
        )
        if has_refrain_header and len(blocks) >= 3:
            out.append(content_list[i])
            out.extend(blocks[0])
            for stanza in blocks[1:]:
                out.extend(stanza)
                out.append("Refren")
        else:
            out.extend(content_list[i:end])
        i = end
    return out


# Passion Gospel legend: "+ — słowa Chrystusa", "E — słowa Ewangelisty", ...
# Matched only at the start of a line (after the speaker marker), because the
# words themselves also occur in ordinary titles, e.g. the 30 Nov headline
# "Wiara rodzi się ze słowa Chrystusa", which a plain substring check dropped.
_PASSION_LEGEND_RE = re.compile(
    r"^[\s+†EIT.:;,—–-]*słowa (Chrystusa|Ewangelisty|innych osób pojedynczych|kilku osób lub tłumu)\b"
)


# Typos in liturgia.wiara.pl's text, fixed before drawing. Each fix is tied to
# its context so it can't change an ordinary word: "dana" alone is Polish for
# "given", but after "pokolenia" it is the tribe of Dan (19 Dec, Sdz 13,2:
# "z pokolenia dana"). Add new ones here as (pattern, replacement).
TEXT_CORRECTIONS: List[tuple] = [
    (re.compile(r"\b(pokoleni[aeu]|pokoleniem|plemieni[aeu]|ziemi|synów|rodu|szczepu)\s+dana\b"),
     r"\1 Dana"),
]


def _apply_text_corrections(text: str) -> str:
    for pattern, replacement in TEXT_CORRECTIONS:
        text = pattern.sub(replacement, text)
    return text


def _clean_content_list(content_list: List[str]) -> List[str]:
    """Clean and normalize the scraped content list."""
    content_list = _mark_psalm_stanza_refrains(content_list)

    # Remove empty trailing elements
    while content_list and content_list[-1] == "":
        content_list.pop()

    cleaned = []
    for text in content_list:
        # Skip liturgy headers and empty strings
        if "Liturgia Słowa" in text or text == "":
            continue

        # Skip passion-specific content (section headers / rubrics, not scripture)
        # Substring matches — phrases specific enough to never appear in scripture
        skip_phrases = [
            "Jezus przed Piłatem",
            "Droga krzyżowa",
            "Wszyscy klękają i przez chwilę zachowują milczenie.",
            # Palm Sunday (Mt 26/27) section headers
            "Jezus odrzucony przez swój naród",
            "Król wyszydzony",
            "Wyszydzenie na krzyżu",
            "Śmierć Jezusa",
            "Ukrzyżowanie Jezusa",
            "Pojmanie Jezusa",
            "Jezus przed Sanhedrynem",
            "Zaparcie się Piotra",
            "Jezus przed Annaszem",
            "Jezus wydany na śmierć",
            "Przebicie boku Jezusa",
        ]
        # Exact-match headers — short names that could appear in scripture text
        skip_headers_exact = {
            "Judasz",
            "Ukrzyżowanie",
            "Złożenie do grobu",
            # Good Friday (J 18/19) section headers
            "Przed Piłatem",
            "Przesłuchanie",
            "\u201eOto człowiek\u201d",
            "Wyrok",
            "Testament dany z krzyża",
            "Przebicie serca",
            "Złożenie Jezusa do grobu",
            "Droga krzyżowa i ukrzyżowanie",
            "Przed Annaszem. Zaparcie się Piotra",
        }
        if text.strip() in skip_headers_exact:
            continue
        if any(phrase in text for phrase in skip_phrases):
            continue
        if _PASSION_LEGEND_RE.match(text):
            continue

        # Strip whitespace
        cleaned.append(_apply_text_corrections(text.strip()))

    return cleaned


def _normalize_readings(content_list: List[str]) -> List[str]:
    """Normalize reading names and handle shorter/longer versions."""
    result = content_list.copy()

    # Handle combined longer/shorter Gospel format - prefer shorter.
    # Some pages publish ONE Gospel text with both references stacked in the header
    # and an inline end marker instead of two separate sections:
    #   EWANGELIA DŁUŻSZA / <longer ref> / KRÓTSZA / <shorter ref> / [subtitle] /
    #   Słowa Ewangelii... / text... / Koniec krótszej perykopy. / text... /
    #   Oto słowo Pańskie.
    # Rebuild it as a standard EWANGELIA section ending at the inline marker.
    try:
        if "EWANGELIA DŁUŻSZA" in result and "EWANGELIA KRÓTSZA" not in result:
            longer_idx = result.index("EWANGELIA DŁUŻSZA")
            krotsza_idx = result.index("KRÓTSZA", longer_idx)
            gospel_end = result.index("Oto słowo Pańskie.", krotsza_idx)
            if krotsza_idx - longer_idx <= 3:
                shorter_ref = result[krotsza_idx + 1]
                try:
                    # Cut at the inline shorter-pericope end marker
                    body_end = result.index("Koniec krótszej perykopy.", krotsza_idx)
                    rebuilt = (
                        ["EWANGELIA", shorter_ref]
                        + result[krotsza_idx + 2:body_end]
                        + ["Oto słowo Pańskie."]
                    )
                except ValueError:
                    # No inline marker — fall back to the full (longer) text
                    rebuilt = (
                        ["EWANGELIA", result[longer_idx + 1]]
                        + result[krotsza_idx + 2:gospel_end]
                        + ["Oto słowo Pańskie."]
                    )
                result[longer_idx:gospel_end + 1] = rebuilt
                logger.debug("Collapsed combined longer/shorter Gospel header")
    except ValueError:
        pass

    # Handle longer/shorter Gospel versions FIRST - prefer shorter, preserve subtitle
    # Must run before replacements that change marker names
    try:
        if "EWANGELIA DŁUŻSZA" in result and "EWANGELIA KRÓTSZA" in result:
            # Find longer Gospel section boundaries
            longer_idx = result.index("EWANGELIA DŁUŻSZA")
            longer_end = result.index("Oto słowo Pańskie.", longer_idx) + 1

            # Extract subtitle from longer version
            # Structure: marker → reference → [subtitle] → "Słowa Ewangelii..."
            longer_subtitle = None
            for i in range(longer_idx + 2, min(longer_idx + 4, longer_end)):
                line = result[i].strip()
                if line.startswith("Słowa Ewangelii"):
                    break  # No subtitle found
                if line:
                    longer_subtitle = line
                    break

            # Find shorter Gospel section
            shorter_idx = result.index("EWANGELIA KRÓTSZA")

            # Check if shorter version is missing subtitle
            # (line after reference immediately starts with "Słowa Ewangelii...")
            shorter_needs_subtitle = False
            for i in range(shorter_idx + 2, min(shorter_idx + 4, len(result))):
                line = result[i].strip()
                if line.startswith("Słowa Ewangelii"):
                    shorter_needs_subtitle = True
                    break
                if line:
                    break  # Has subtitle already

            # Insert subtitle into shorter version if missing
            if longer_subtitle and shorter_needs_subtitle:
                for i in range(shorter_idx + 1, len(result)):
                    if result[i].startswith("Słowa Ewangelii"):
                        result.insert(i, longer_subtitle)
                        logger.debug(f"Copied subtitle '{longer_subtitle}' to shorter Gospel")
                        break

            # Remove entire longer Gospel section
            del result[longer_idx:longer_end]
            logger.debug(f"Removed longer Gospel (lines {longer_idx}-{longer_end})")
    except ValueError:
        pass

    # Handle longer/shorter First Reading versions - prefer shorter, preserve subtitle
    # Must run before replacements that change marker names
    try:
        if "PIERWSZE CZYTANIE DŁUŻSZE" in result and "PIERWSZE CZYTANIE KRÓTSZE" in result:
            # Find longer First Reading section boundaries
            longer_idx = result.index("PIERWSZE CZYTANIE DŁUŻSZE")
            longer_end = result.index("Oto słowo Boże.", longer_idx) + 1

            # Extract subtitle from longer version
            # Structure: marker → reference → [subtitle] → "Czytanie z Księgi..."
            longer_subtitle = None
            for i in range(longer_idx + 2, min(longer_idx + 5, longer_end)):
                line = result[i].strip()
                if line.startswith("Czytanie z"):
                    break  # No subtitle found
                if line:
                    longer_subtitle = line
                    break

            # Find shorter First Reading section
            shorter_idx = result.index("PIERWSZE CZYTANIE KRÓTSZE")
            shorter_end = result.index("Oto słowo Boże.", shorter_idx) + 1

            # Check if shorter version is missing subtitle
            shorter_needs_subtitle = False
            for i in range(shorter_idx + 2, min(shorter_idx + 5, shorter_end)):
                line = result[i].strip()
                if line.startswith("Czytanie z"):
                    shorter_needs_subtitle = True
                    break
                if line:
                    break  # Has subtitle already

            # Insert subtitle into shorter version if missing
            if longer_subtitle and shorter_needs_subtitle:
                for i in range(shorter_idx + 1, shorter_end):
                    if result[i].startswith("Czytanie z"):
                        result.insert(i, longer_subtitle)
                        logger.debug(f"Copied subtitle '{longer_subtitle}' to shorter First Reading")
                        break

            # Remove entire longer First Reading section
            del result[longer_idx:longer_end]
            logger.debug(f"Removed longer First Reading (lines {longer_idx}-{longer_end})")
    except ValueError:
        pass

    # Handle combined longer/shorter Second Reading format - prefer shorter.
    # Same stacked-header shape as the combined Gospel above, on Sundays that
    # offer both pericopes in one body:
    #   DRUGIE CZYTANIE DŁUŻSZE / <longer ref> / KRÓTSZE / <shorter ref> /
    #   [subtitle] / Czytanie z... / text... / Koniec krótszej perykopy. /
    #   text... / Oto słowo Boże.
    # Without this the marker never matches a cut point and the whole reading
    # is swallowed by the preceding psalm.
    try:
        if "DRUGIE CZYTANIE DŁUŻSZE" in result and "DRUGIE CZYTANIE KRÓTSZE" not in result:
            longer_idx = result.index("DRUGIE CZYTANIE DŁUŻSZE")
            krotsza_idx = result.index("KRÓTSZE", longer_idx)
            reading_end = result.index("Oto słowo Boże.", krotsza_idx)
            if krotsza_idx - longer_idx <= 3:
                shorter_ref = result[krotsza_idx + 1]
                try:
                    # Cut at the inline shorter-pericope end marker
                    body_end = result.index("Koniec krótszej perykopy.", krotsza_idx)
                    rebuilt = (
                        ["DRUGIE CZYTANIE", shorter_ref]
                        + result[krotsza_idx + 2:body_end]
                        + ["Oto słowo Boże."]
                    )
                except ValueError:
                    # No inline marker — fall back to the full (longer) text
                    rebuilt = (
                        ["DRUGIE CZYTANIE", result[longer_idx + 1]]
                        + result[krotsza_idx + 2:reading_end]
                        + ["Oto słowo Boże."]
                    )
                result[longer_idx:reading_end + 1] = rebuilt
                logger.debug("Collapsed combined longer/shorter Second Reading header")
    except ValueError:
        pass

    # Handle longer/shorter Second Reading versions (Easter Vigil) - prefer shorter
    try:
        if "DRUGIE CZYTANIE DŁUŻSZE" in result and "DRUGIE CZYTANIE KRÓTSZE" in result:
            longer_idx = result.index("DRUGIE CZYTANIE DŁUŻSZE")
            longer_end = result.index("Oto słowo Boże.", longer_idx) + 1
            del result[longer_idx:longer_end]
            logger.debug(f"Removed longer Second Reading (lines {longer_idx}-{longer_end})")
    except ValueError:
        pass

    # Replacements for shorter versions
    replacements = [
        ("PIERWSZE CZYTANIE KRÓTSZE", "PIERWSZE CZYTANIE"),
        ("DRUGIE CZYTANIE KRÓTSZE", "DRUGIE CZYTANIE"),
        ("EWANGELIA KRÓTSZA", "EWANGELIA"),
        (".PSALM RESPONSORYJNY", "PSALM RESPONSORYJNY"),
        ("PSALM RESPONSORYJNY ", "PSALM RESPONSORYJNY"),
        ("EWANGELIA DŁUŻSZA ", "EWANGELIA DŁUŻSZA"),
        ("EWANGELIA ", "EWANGELIA"),
    ]

    for old, new in replacements:
        for i, text in enumerate(result):
            if old in text:
                result[i] = text.replace(old, new)
                logger.debug(f"Replaced '{old}' with '{new}'")

    # Fallback: Handle shorter first reading without longer version
    try:
        if "PIERWSZE CZYTANIE KRÓTSZE" in result:
            start = result.index("PIERWSZE CZYTANIE KRÓTSZE")
            end = result.index("Oto słowo Boże.", start) + 1
            result = result[start:end]
            result[0] = result[0].replace("PIERWSZE CZYTANIE KRÓTSZE", "PIERWSZE CZYTANIE")
    except ValueError:
        pass

    # Drop malformed "lub" alternative First Reading variant.
    # Optional-memorial pages on liturgia.wiara.pl sometimes list two first-reading
    # options separated by "lub". Occasionally the first variant omits the
    # "Czytanie z..." intro line, which would land scripture text in the bold-intro
    # slot when rendered. When that happens, drop the malformed variant so the
    # second (well-formed) variant is used instead.
    try:
        first_idx = result.index("PIERWSZE CZYTANIE")
        lub_idx = next(
            (i for i in range(first_idx + 1, len(result)) if result[i].strip() == "lub"),
            None,
        )
        if lub_idx is not None:
            second_idx = result.index("PIERWSZE CZYTANIE", lub_idx)
            first_has_intro = any(
                line.strip().startswith("Czytanie z")
                for line in result[first_idx + 1:lub_idx]
            )
            if not first_has_intro:
                del result[first_idx:lub_idx + 1]
                logger.debug("Dropped first-reading variant lacking 'Czytanie z' intro")
    except ValueError:
        pass

    # Remove processional Gospel (Palm Sunday - not part of Liturgia Słowa)
    try:
        proc_start = result.index("PROCESJA Z PALMAMI")
        proc_end = result.index("PIERWSZE CZYTANIE", proc_start)
        del result[proc_start:proc_end]
    except ValueError:
        pass

    # Handle alternative readings
    try:
        alt_idx = result.index("albo do wyboru:")
        gospel_idx = result.index("EWANGELIA", alt_idx)
        del result[alt_idx:gospel_idx]
    except ValueError:
        pass

    try:
        alt_idx = result.index("albo:")
        psalm_idx = result.index("PSALM RESPONSORYJNY", alt_idx)
        del result[alt_idx:psalm_idx]
    except ValueError:
        pass

    # Remove optional sequence note (appears before SEKWENCJA marker, not part of content)
    try:
        result.remove("Można odmawiać sekwencję: Niech w święto radosne Paschalnej Ofiary.")
    except ValueError:
        pass

    return result


def _parse_readings(content_list: List[str]) -> Dict[str, List[str]]:
    """Parse content list into dictionary of readings."""
    # Determine cut points based on available readings
    has_sekwencja = "SEKWENCJA" in content_list
    if "EWANGELIA KRÓTSZA" in content_list:
        cut_points = ["PIERWSZE CZYTANIE", "PSALM RESPONSORYJNY", "DRUGIE CZYTANIE", "EWANGELIA KRÓTSZA"]
    elif "DRUGIE CZYTANIE" in content_list and has_sekwencja:
        cut_points = ["PIERWSZE CZYTANIE", "PSALM RESPONSORYJNY", "DRUGIE CZYTANIE", "SEKWENCJA", "EWANGELIA"]
    elif "DRUGIE CZYTANIE" in content_list:
        cut_points = ["PIERWSZE CZYTANIE", "PSALM RESPONSORYJNY", "DRUGIE CZYTANIE", "EWANGELIA"]
    else:
        cut_points = ["PIERWSZE CZYTANIE", "PSALM RESPONSORYJNY", "EWANGELIA"]

    content_dic = {}
    staging_list = []

    for text in content_list:
        if text in cut_points:
            # Start collecting content for this reading
            idx = content_list.index(text)
            for item in content_list[idx + 1 :]:
                if item == "":
                    continue
                if item == "albo:":
                    if cut_points:
                        content_dic[cut_points[0]] = staging_list
                        staging_list = []
                        del cut_points[0]
                    break
                if item not in cut_points:
                    staging_list.append(item)
                else:
                    if cut_points:
                        content_dic[cut_points[0]] = staging_list
                        staging_list = []
                        del cut_points[0]
                    break

            if cut_points:
                content_dic[cut_points[0]] = staging_list

    return content_dic


# Fallback only, for when brewiarz.pl can't be reached: feasts (rank "święto")
# whose lectionary gives two first readings to choose from ("Ez 47 albo
# 1 Kor 3"). On a weekday a feast has ONE reading before the Gospel; on a Sunday
# (feasts of the Lord replace it) both are read.
FEASTS_WITH_ALTERNATIVE_FIRST_READING = {
    "02-02",  # Ofiarowanie Pańskie: Ml 3 albo Hbr 2
    "05-31",  # Nawiedzenie NMP: So 3 albo Rz 12
    "07-22",  # Św. Marii Magdaleny: Pnp 3 albo 2 Kor 5
    "08-06",  # Przemienienie Pańskie: Dn 7 albo 2 P 1
    "09-08",  # Narodzenie NMP: Mi 5 albo Rz 8
    "09-14",  # Podwyższenie Krzyża: Lb 21 albo Flp 2
    "09-29",  # Archaniołowie: Dn 7 albo Ap 12
    "11-09",  # Poświęcenie Bazyliki Laterańskiej: Ez 47 albo 1 Kor 3
}

_ROMAN_MONTHS = ["i", "ii", "iii", "iv", "v", "vi", "vii", "viii", "ix", "x", "xi", "xii"]
_DRUGIE_RE = re.compile(r"\bDRUGIE CZYTANIE\b")
_PIERWSZE_RE = re.compile(r"\bPIERWSZE CZYTANIE\b")

# thedate -> True/False (brewiarz.pl lists a second reading). Only answers that
# were actually read from brewiarz.pl are cached.
_brewiarz_cache: Dict[str, bool] = {}


def _brewiarz_urls(thedate: str) -> List[str]:
    """
    brewiarz.pl readings page candidates for a date, e.g. 2026-11-09 →
    https://brewiarz.pl/xi_26/0911p/czyt.php3. The "p" folder is the general
    calendar on days that also have local variants (0811w = Płock); other days
    use the bare "ddmm" folder.
    """
    day = datetime.strptime(thedate, "%Y-%m-%d")
    base = f"{BREWIARZ_URL}/{_ROMAN_MONTHS[day.month - 1]}_{day:%y}/{day:%d%m}"
    return [f"{base}p/czyt.php3", f"{base}/czyt.php3"]


def _brewiarz_has_second_reading(thedate: str) -> Optional[bool]:
    """
    Ask brewiarz.pl whether the Mass of the day has a second reading.
    True/False, or None when brewiarz.pl can't be reached or parsed.
    """
    if thedate in _brewiarz_cache:
        return _brewiarz_cache[thedate]
    for url in _brewiarz_urls(thedate):
        try:
            response = requests.get(
                url, timeout=15, headers={"User-Agent": "Mozilla/5.0 (Cyber Bible)"}
            )
            if response.status_code != 200:
                continue
            text = BeautifulSoup(response.content, "html.parser").get_text(" ")
        except Exception as e:
            logger.warning(f"brewiarz.pl check failed for {url}: {e}")
            continue
        if not _PIERWSZE_RE.search(text):
            continue  # not a readings page (wrong folder variant, error page)
        has_second = bool(_DRUGIE_RE.search(text))
        logger.info(f"brewiarz.pl {url}: second reading {'present' if has_second else 'absent'}")
        _brewiarz_cache[thedate] = has_second
        return has_second
    logger.warning(f"brewiarz.pl: no readings page found for {thedate}")
    return None


def _has_alternative_first_reading(thedate: str, content_dic: Dict[str, List[str]]) -> bool:
    """
    True when the DRUGIE CZYTANIE scraped from liturgia.wiara.pl is really an
    alternative first reading. brewiarz.pl is the reference; the feast list is
    only a fallback when it can't be reached.
    """
    if "PIERWSZE CZYTANIE" not in content_dic or "DRUGIE CZYTANIE" not in content_dic:
        return False
    try:
        day = datetime.strptime(thedate, "%Y-%m-%d")
    except ValueError:
        return False
    if day.weekday() == 6:
        return False  # Sunday Mass always has a second reading

    has_second = _brewiarz_has_second_reading(thedate)
    if has_second is not None:
        return not has_second

    return day.strftime("%m-%d") in FEASTS_WITH_ALTERNATIVE_FIRST_READING


def _apply_first_reading_choice(
    content_dic: Dict[str, List[str]], thedate: str, choice: int = 0
) -> None:
    """
    On weekday feasts keep a single first reading: the first option by default
    (choice=0), or the alternative printed as DRUGIE CZYTANIE (choice=1), which
    then takes the PIERWSZE CZYTANIE slot so it is rendered and ordered as one.

    Must run right after parsing: the Gospel acclamation is still at the end of
    the DRUGIE CZYTANIE list then, and is moved onto the psalm so the psalm
    graphic shows it, as on any other weekday.
    """
    if not _has_alternative_first_reading(thedate, content_dic):
        return
    alternative = content_dic.pop("DRUGIE CZYTANIE")
    if "ŚPIEW PRZED EWANGELIĄ" in alternative:
        spiew_idx = alternative.index("ŚPIEW PRZED EWANGELIĄ")
        psalm = content_dic.get("PSALM RESPONSORYJNY")
        if psalm is not None and "ŚPIEW PRZED EWANGELIĄ" not in psalm:
            psalm.extend(alternative[spiew_idx:])
        alternative = alternative[:spiew_idx]
    if int(choice or 0) == 1:
        content_dic["PIERWSZE CZYTANIE"] = alternative
    logger.info(
        f"{thedate}: weekday feast — using first reading option {int(choice or 0) + 1} "
        f"({content_dic['PIERWSZE CZYTANIE'][0] if content_dic['PIERWSZE CZYTANIE'] else '?'})"
    )


def _parse_vigil_readings(content_list: List[str]) -> Dict[str, List[str]]:
    """Parse Easter Vigil readings with all 7 OT readings + Epistle + Gospel."""
    all_markers = [
        "PIERWSZE CZYTANIE",
        "1 PSALM RESPONSORYJNY",
        "DRUGIE CZYTANIE",
        "2 PSALM RESPONSORYJNY",
        "TRZECIE CZYTANIE",
        "3 PSALM RESPONSORYJNY",
        "CZWARTE CZYTANIE",
        "4 PSALM RESPONSORYJNY",
        "PIĄTE CZYTANIE",
        "5 PSALM RESPONSORYJNY",
        "SZÓSTE CZYTANIE",
        "6 PSALM RESPONSORYJNY",
        "SIÓDME CZYTANIE",
        "7 PSALM RESPONSORYJNY",
        "ÓSME CZYTANIE",
        "8 PSALM RESPONSORYJNY",
        "PSALM RESPONSORYJNY",  # fallback if Epistle psalm is unnumbered
        "EWANGELIA",
    ]

    # Find present markers sorted by their position in content_list
    marker_positions = []
    seen = set()
    for marker in all_markers:
        if marker in seen:
            continue
        try:
            pos = content_list.index(marker)
            marker_positions.append((pos, marker))
            seen.add(marker)
        except ValueError:
            pass
    marker_positions.sort()

    content_dic = {}
    for i, (pos, marker) in enumerate(marker_positions):
        end_pos = marker_positions[i + 1][0] if i + 1 < len(marker_positions) else len(content_list)
        content_dic[marker] = [item for item in content_list[pos + 1:end_pos] if item.strip()]

    return content_dic


def _filter_easter_vigil(content_dic: Dict[str, List[str]]) -> Dict[str, List[str]]:
    """Keep only selected OT readings + Epistle + Gospel from Easter Vigil."""
    ot_reading_keys = [
        "PIERWSZE CZYTANIE", "DRUGIE CZYTANIE", "TRZECIE CZYTANIE",
        "CZWARTE CZYTANIE", "PIĄTE CZYTANIE", "SZÓSTE CZYTANIE", "SIÓDME CZYTANIE",
    ]

    result: Dict[str, List[str]] = {}

    for idx in EASTER_VIGIL_OT_READING_INDICES:
        if idx >= len(ot_reading_keys):
            continue
        reading_key = ot_reading_keys[idx]
        psalm_key = f"{idx + 1} PSALM RESPONSORYJNY"

        if reading_key in content_dic:
            result[reading_key] = content_dic[reading_key]
        if psalm_key in content_dic:
            result[psalm_key] = content_dic[psalm_key]

    # Always include Epistle and its psalm
    if "ÓSME CZYTANIE" in content_dic:
        result["ÓSME CZYTANIE"] = content_dic["ÓSME CZYTANIE"]
    for epistle_psalm in ("8 PSALM RESPONSORYJNY", "PSALM RESPONSORYJNY"):
        if epistle_psalm in content_dic:
            result[epistle_psalm] = content_dic[epistle_psalm]
            break

    # Always include Gospel
    if "EWANGELIA" in content_dic:
        result["EWANGELIA"] = content_dic["EWANGELIA"]

    return result


_ALT_REFRAIN_RE = re.compile(r"^\d+\.\s+(.+)$")


def _collapse_alternative_refrains(psalm: List[str]) -> None:
    """
    Some days liturgia.wiara.pl offers multiple alternative refrains as numbered lines
    directly under a bare ``Refren:`` marker, e.g.::

        Refren:
        1. Kościół nie zginie, Bóg jest w jego wnętrzu.
        2. Tyś wielką chlubą Kościoła świętego.

        [stanzas...]

    The parser leaves ``psalm[1] == 'Refren:'`` (empty refrain text) and the numbered
    alternatives bleed into the stanza area. Pick the first alternative as the refrain
    text and drop the rest so the rendered image shows a real refrain and clean stanzas.
    """
    if len(psalm) < 3:
        return
    if psalm[1].strip().rstrip(":").strip() != "Refren":
        return
    match = _ALT_REFRAIN_RE.match(psalm[2].strip())
    if not match:
        return
    psalm[1] = f"Refren: {match.group(1)}"
    end = 3
    while end < len(psalm) and _ALT_REFRAIN_RE.match(psalm[end].strip()):
        end += 1
    del psalm[2:end]


def _add_psalm_refrains(content_dic: Dict[str, List[str]]) -> None:
    """Add refrain markers to psalm(s) if missing. Handles both regular and numbered vigil psalms."""
    psalm_keys = ["PSALM RESPONSORYJNY"] + [f"{i} PSALM RESPONSORYJNY" for i in range(1, 9)]

    for psalm_key in psalm_keys:
        if psalm_key not in content_dic:
            continue
        psalm = content_dic[psalm_key]
        _collapse_alternative_refrains(psalm)
        refrain_count = reduce(lambda x, y: x + 1 if "Refren" in y else x, psalm, 0)
        if len(psalm) > 6 and refrain_count == 1:
            for pos in [16, 11, 6]:
                if pos < len(psalm):
                    psalm.insert(pos, "Refren")


def _normalize_passion_gospel_header(content_dic: Dict[str, List[str]]) -> None:
    """
    For Passion Gospels the scraped subtitle contains 'naszego Pana' (unique to the
    Passion title).  Normalise to nominative 'Męka' (converting accusative 'Mękę' if
    needed), move the title to the bold-intro slot (index 2), and clear the subtitle
    slot (index 1).  Safe no-op for all non-Passion readings.
    """
    gospel = content_dic.get("EWANGELIA", [])
    if len(gospel) < 2:
        return
    subtitle = gospel[1]
    if "naszego Pana" in subtitle:
        passion_title = subtitle.replace("Mękę", "Męka", 1)
        content_dic["EWANGELIA"] = [gospel[0], ""] + [passion_title] + gospel[2:]


def _is_passion_gospel(content_dic: Dict[str, List[str]]) -> bool:
    """
    Detect a Passion Gospel (Palm Sunday / Good Friday) by Gospel length.

    Requires BOTH many body paragraphs AND a large amount of body text.
    The character check guards against normal Gospels made of many short
    poetic lines (e.g. the Magnificat: 21 paragraphs, ~1300 chars), while
    real Passions run 8000+ chars even in the shorter form.
    Body = everything except 3 header items and 1 closing line.
    """
    gospel = content_dic.get("EWANGELIA", [])
    body = gospel[3:-1] if len(gospel) > 4 else []
    return (
        len(body) > PASSION_SPLIT_THRESHOLD * 3
        and sum(len(line) for line in body) >= PASSION_MIN_BODY_CHARS
    )


def _ensure_gospel_subtitle_slot(content_dic: Dict[str, List[str]]) -> None:
    """
    Some Gospel readings lack a thematic subtitle — the formula
    'Słowa Ewangelii...' sits directly at index 1 instead of index 2.
    Insert an empty subtitle so the structure is always:
      [0] reference, [1] subtitle (may be empty), [2] bold intro formula, ...
    """
    gospel = content_dic.get("EWANGELIA", [])
    if len(gospel) < 2:
        return
    if gospel[1].startswith("Słowa Ewangelii"):
        content_dic["EWANGELIA"] = [gospel[0], ""] + gospel[1:]

    # Same for the other readings: without a headline, "Czytanie z..." would
    # take the subtitle slot and the first paragraph the bold-intro slot.
    for key, reading in list(content_dic.items()):
        if "CZYTANIE" in key and len(reading) >= 2 and reading[1].startswith("Czytanie z"):
            content_dic[key] = [reading[0], ""] + reading[1:]
            logger.info(f"{key} has no headline; leaving it blank")


def _split_long_paragraphs(content_dic: Dict[str, List[str]], max_chars: int = 350) -> None:
    """
    Split body paragraphs longer than max_chars at sentence boundaries.

    The paginator only breaks BETWEEN paragraphs — a single paragraph that
    exceeds what fits at FONT_SIZE_MIN overflows the image because the fallback
    even-split can't divide one paragraph in half. Applies to every reading
    (Gospel and the CZYTANIA), since long Pauline/Acts passages (e.g. Paul's
    Areopagus speech) hit the same problem the Passion Gospel does.
    """
    # Sentence boundary: period/exclamation/question followed by space + uppercase or quote
    sentence_end = re.compile(r'(?<=[.!?])\s+(?=[A-ZŁŚŻŹĆĄĘÓŃ«"\u201c\u201e])')

    for key, reading in list(content_dic.items()):
        if "CZYTANIE" not in key and key not in ("EWANGELIA", "EWANGELIA KRÓTSZA"):
            continue
        if len(reading) < 4:
            continue

        new_body: List[str] = []
        for para in reading[3:-1]:
            if len(para) <= max_chars:
                new_body.append(para)
                continue
            # Split at sentence boundaries, keeping chunks under max_chars
            sentences = sentence_end.split(para)
            chunk = ""
            for sent in sentences:
                candidate = (chunk + " " + sent).strip() if chunk else sent
                if len(candidate) <= max_chars:
                    chunk = candidate
                else:
                    if chunk:
                        new_body.append(chunk)
                    chunk = sent
            if chunk:
                new_body.append(chunk)

        content_dic[key] = reading[:3] + new_body + reading[-1:]


def _normalize_sekwencja_content(content_dic: Dict[str, List[str]]) -> None:
    """Wrap SEKWENCJA content into standard reading structure for draw_text()."""
    if "SEKWENCJA" not in content_dic:
        return

    lines = content_dic["SEKWENCJA"]

    # Strip any ŚPIEW PRZED EWANGELIĄ that may have been collected after the sequence
    try:
        spiew_idx = lines.index("ŚPIEW PRZED EWANGELIĄ")
        lines = lines[:spiew_idx]
    except ValueError:
        pass

    # Remove empty lines
    lines = [l for l in lines if l.strip()]

    if not lines:
        del content_dic["SEKWENCJA"]
        return

    # Ensure closing phrase is at the end
    closing = "Amen. Alleluja."
    if closing in lines:
        lines.remove(closing)
    lines.append(closing)

    # Wrap to standard reading structure: [reference, subtitle, intro_bold, body..., closing]
    # [0]=empty ref, [1]=empty subtitle, [2]=first poem line (bold), [3:-1]=rest, [-1]=closing
    content_dic["SEKWENCJA"] = ["", ""] + lines


def _truncate_readings(content_dic: Dict[str, List[str]]) -> None:
    """Truncate readings at their closing phrases."""
    gospel_endings = {"EWANGELIA", "EWANGELIA KRÓTSZA"}

    for key, content in list(content_dic.items()):
        if key in gospel_endings:
            try:
                end_idx = content.index("Oto słowo Pańskie.") + 1
                content_dic[key] = content[:end_idx]
            except ValueError:
                pass
        elif "CZYTANIE" in key:
            # Handles PIERWSZE, DRUGIE, and all vigil readings (TRZECIE…ÓSME)
            for ending in ("Oto słowo Boże.", "Oto słowo Boże"):
                try:
                    end_idx = content.index(ending) + 1
                    content_dic[key] = content[:end_idx]
                    break
                except ValueError:
                    pass


def _clean_gospel_markers(content_dic: Dict[str, List[str]]) -> None:
    """Remove speaker markers from Gospel text (for dramatic readings)."""
    gospel_keys = ["EWANGELIA", "EWANGELIA KRÓTSZA"]

    for key in gospel_keys:
        if key not in content_dic:
            continue

        markers = ["I.", "T.", "E.", "+"]
        content_dic[key] = [
            reduce(lambda text, marker: text.replace(marker, ""), markers, item)
            for item in content_dic[key]
        ]


def _remove_pre_gospel_from_reading(content_dic: Dict[str, List[str]]) -> None:
    """Remove pre-Gospel acclamation from second reading if present."""
    if "DRUGIE CZYTANIE" not in content_dic:
        return

    reading = content_dic["DRUGIE CZYTANIE"]
    if "ŚPIEW PRZED EWANGELIĄ" in reading:
        content_dic["DRUGIE CZYTANIE"] = reading[:-6]


def _remove_liturgical_notes(content_dic: Dict[str, List[str]]) -> None:
    """Remove liturgical year notes like 'W roku C...' from Gospel."""
    if "EWANGELIA" not in content_dic:
        return

    content_dic["EWANGELIA"] = [
        line for line in content_dic["EWANGELIA"]
        if not line.strip().startswith("W roku")
    ]


def _generate_reading_images(
    content_dic: Dict[str, List[str]],
    background: Image.Image,
    output_path: Path,
    passion_mode: bool = False,
) -> List[str]:
    """Generate images for all readings with smart auto-pagination."""
    posts_list = []

    for reading_name in content_dic.keys():
        if "PSALM" in reading_name or reading_name == "ŚPIEW PRZED EWANGELIĄ":
            continue

        reading_content = content_dic[reading_name]
        font_size = FONT_SIZE_DEFAULT

        # Passion Gospels get extended page limit; regular Gospels use standard limit
        if passion_mode and reading_name == "EWANGELIA":
            pages_limit = MAX_PAGES_GOSPEL
        else:
            pages_limit = MAX_PAGES_PER_READING

        # Calculate optimal pagination
        # Passion mode: prefer larger font (more readable) over fewer pages
        prefer_readability = passion_mode and reading_name == "EWANGELIA"
        num_pages, optimal_font, pages = _calculate_optimal_pagination(
            reading_content, font_size, reading_name=reading_name, max_pages=pages_limit,
            prefer_readability=prefer_readability,
        )

        logger.info(f"{reading_name}: {num_pages} page(s), font size {optimal_font}")

        if num_pages == 1:
            # Single page - use optimal font calculated by pagination
            result = draw_text(content_dic, background, reading_name, optimal_font)

            # The estimator can be optimistic (its margins are approximate).
            # Verify the rendered text actually fits and
            # shrink the font if the closing line would clip the bottom edge.
            while not _text_fits(result["drawn_y"], optimal_font) and optimal_font > FONT_SIZE_MIN:
                optimal_font -= 1
                result = draw_text(content_dic, background, reading_name, optimal_font)

            if not _text_fits(result["drawn_y"], optimal_font):
                logger.warning(
                    f"{reading_name}: text overflows at min font {optimal_font} "
                    f"(drawn_y={result['drawn_y']})"
                )

            logger.info(f"  {reading_name} final font: {optimal_font}")
            result["picture"].save(output_path / f"{reading_name}.jpg")
            posts_list.append(f"{reading_name}.jpg")

        else:
            # Multi-page - render each page with optimal font
            rendered_pages = _render_smart_pages(
                background, reading_name, pages, optimal_font
            )

            for i, img_result in enumerate(rendered_pages):
                filename = f"{reading_name}{i + 1}.jpg"
                img_result["picture"].save(output_path / filename)
                posts_list.append(filename)

    return posts_list


def _render_smart_pages(
    background: Image.Image,
    reading_name: str,
    pages: List[List[str]],
    font_size: int
) -> List[dict]:
    """
    Render multiple pages with consistent font size.

    Args:
        background: Background image
        reading_name: Name of the reading (for first page header)
        pages: List of content for each page
        font_size: Starting font size

    Returns:
        List of rendered page results
    """
    num_pages = len(pages)
    results = []

    # First render pass
    for i, page_content in enumerate(pages):
        if i == 0:
            # First page with header
            page_data = [reading_name] + page_content
            result = draw_text_pagination_first(background, page_data, font_size=font_size)
        elif i == num_pages - 1:
            # Last page with closing
            result = draw_text_pagination_second(background, page_content, font_size=font_size)
        else:
            # Middle page
            result = draw_text_pagination_middle(background, page_content, font_size=font_size)

        results.append(result)

    # Check if all pages fit, reduce font size if needed
    while any(not _text_fits(r["drawn_y"], font_size) for r in results) and font_size >= FONT_SIZE_MIN:
        font_size -= 1
        results = []

        for i, page_content in enumerate(pages):
            if i == 0:
                page_data = [reading_name] + page_content
                result = draw_text_pagination_first(background, page_data, font_size=font_size)
            elif i == num_pages - 1:
                result = draw_text_pagination_second(background, page_content, font_size=font_size)
            else:
                result = draw_text_pagination_middle(background, page_content, font_size=font_size)

            results.append(result)

    logger.info(f"  Final font size: {font_size}")
    return results


def _estimate_text_height(content: List[str], font_size: int, is_first_page: bool = False) -> int:
    """
    Estimate the height needed to render content at given font size.

    Args:
        content: List of paragraphs/lines
        font_size: Font size to use
        is_first_page: If True, accounts for header space

    Returns:
        Estimated pixel height
    """

    line_height = int(1.2 * font_size)

    total_lines = 0

    if is_first_page:
        # Title row: reading_name + reference on one line
        total_lines += 1
        # Subtitle: skip if empty (Passion Gospel)
        subtitle = content[1] if len(content) > 1 else ""
        if subtitle:
            total_lines += 1
        intro = content[2] if len(content) > 2 else ""
        if intro:
            total_lines += max(count_intro_lines(intro, font_size), 1)
        # Gap between header and body
        total_lines += 1
        body_start = 3
    else:
        body_start = 0

    for paragraph in content[body_start:]:
        total_lines += max(count_body_lines(paragraph, font_size), 1)

    return total_lines * line_height + (font_size * 2)  # Safe margin


MAX_PAGES_PER_READING = 4
MAX_PAGES_GOSPEL = 14  # Passion Gospels spread across more pages for readability

# Filename substrings that identify generated reading images. Anything else in
# a date folder (cover.jpg, mateusztront.jpg, midjourney drops) is treated as a
# cover and must be preserved when text graphics are regenerated.
READING_PREFIXES = (
    "PIERWSZE", "PSALM", "DRUGIE", "TRZECIE", "CZWARTE",
    "PIĄTE", "SZÓSTE", "SIÓDME", "ÓSME",
    "SEKWENCJA", "EWANGELIA",
)


def _text_fits(drawn_y: int, font_size: int) -> bool:
    """
    Check whether the rendered text fits inside the image without clipping.

    drawn_y points at the anchor of the last drawn line (anchor="lm" puts the
    text middle there), so glyphs extend ~font_size/2 below it. We require a
    full font-size margin so descenders and accented Polish chars stay clear of
    the bottom edge.
    """
    return drawn_y <= IMAGE_SIZE - font_size


def _build_pages(header_content, body_content, closing, split_indices):
    """Build page list from split indices into body_content."""
    pages = []
    prev = 0
    for i, idx in enumerate(split_indices):
        chunk = body_content[prev:idx]
        pages.append((header_content + chunk) if i == 0 else chunk)
        prev = idx
    last_chunk = body_content[prev:]
    pages.append(last_chunk + closing)
    return pages


def _paginate_with_font_floor(
    content: List[str],
    max_height: int,
    max_pages: int,
    prefer_readability: bool,
    font_floor: int,
) -> Optional[Tuple[int, int, List[List[str]]]]:
    """
    Best pagination using only fonts >= font_floor, or None if nothing fits.

    Single page is tried first; otherwise greedy-packs pages for each font
    (large→small) preferring fewest pages, then the largest font.
    """
    header_content = content[:3]   # reference, subtitle, intro
    body_content = content[3:-1]   # body paragraphs
    closing = content[-1:]         # closing phrase

    # --- 1 page ---
    for test_font in range(FONT_SIZE_MAX, font_floor - 1, -2):
        if _estimate_text_height(content, test_font, is_first_page=True) <= max_height:
            return 1, test_font, [content]

    # --- multi-page: greedy packing, prefer fewest pages then largest font ---

    best_num = max_pages + 1
    best_font = font_floor - 1
    best_pages = None

    for test_font in range(FONT_SIZE_MAX, font_floor - 1, -2):
        line_height = int(1.2 * test_font)
        para_lines = [max(count_body_lines(p, test_font), 1) for p in body_content]

        # Header height for first page
        header_lines = 1
        if len(content) > 1 and content[1]:
            header_lines += 1
        if len(content) > 2 and content[2]:
            header_lines += max(count_intro_lines(content[2], test_font), 1)
        header_lines += 1  # gap
        margin = test_font * 2
        max_lines = (max_height - margin) // line_height

        # Greedy packing
        pages: List[List[str]] = []
        current_page: List[str] = list(header_content)
        current_lines = header_lines

        for i, para in enumerate(body_content):
            lines_needed = para_lines[i]
            if current_lines + lines_needed > max_lines and current_page:
                pages.append(current_page)
                current_page = []
                current_lines = 0
            current_page.append(para)
            current_lines += lines_needed

        if closing:
            current_page.extend(closing)
        if current_page:
            pages.append(current_page)

        num_pages = len(pages)
        if num_pages > max_pages:
            continue

        # Verify all pages actually fit
        fits = all(
            _estimate_text_height(p, test_font, is_first_page=(i == 0)) <= max_height
            for i, p in enumerate(pages)
        )
        if not fits:
            continue

        if prefer_readability:
            # Passion mode: largest font first (we iterate large→small, so first valid wins)
            return num_pages, test_font, pages

        # Prefer fewer pages; among equal page counts prefer larger font
        if num_pages < best_num or (num_pages == best_num and test_font > best_font):
            best_num = num_pages
            best_font = test_font
            best_pages = pages

    if best_pages:
        return best_num, best_font, best_pages

    return None


def _calculate_optimal_pagination(
    content: List[str],
    font_size: int,
    max_height: int = IMAGE_SIZE - 40,
    reading_name: str = "",
    max_pages: int = MAX_PAGES_PER_READING,
    prefer_readability: bool = False,
) -> Tuple[int, int, List[List[str]]]:
    """
    Find the split (num_pages + font) that maximises font size.

    Uses greedy packing: for each font size (large→small), greedily fill pages
    until all content fits within max_pages.  O(fonts × paragraphs) — no
    combinatorial explosion.

    When prefer_readability is True (Passion Gospels), the algorithm picks the
    largest font that fits within the page limit — accepting more pages for
    better readability.  Otherwise it minimises pages first.

    Returns:
        Tuple of (num_pages, optimal_font_size, list of content per page)
    """
    header_content = content[:3]   # reference, subtitle, intro
    body_content = content[3:-1]   # body paragraphs
    closing = content[-1:]         # closing phrase
    n = len(body_content)

    # Two passes: first only consider fonts readable on a phone (splitting into
    # more pages if needed), then fall back to the full range down to
    # FONT_SIZE_MIN when the page limit can't keep the text that large.
    for font_floor in (FONT_SIZE_READABLE, FONT_SIZE_MIN):
        result = _paginate_with_font_floor(
            content, max_height, max_pages, prefer_readability, font_floor
        )
        if result:
            return result

    # Fallback: even split at minimum font
    pages_needed = min(max_pages, n + 1)
    chunk_size = math.ceil(n / max(pages_needed - 1, 1))
    fallback_pages = []
    for i in range(0, n, chunk_size):
        chunk = body_content[i:i + chunk_size]
        if i == 0:
            chunk = header_content + chunk
        fallback_pages.append(chunk)
    if closing and fallback_pages:
        fallback_pages[-1].extend(closing)
    return len(fallback_pages), FONT_SIZE_MIN, fallback_pages


def _create_two_page_pagination(
    name: str, content: List[str], break_point: int
) -> Dict[str, List[str]]:
    """Create pagination dictionary for 2-page split."""
    return {
        f"{name} cz.1": [name] + content[:break_point],
        f"{name} cz.2": content[break_point:],
    }


def _create_four_page_pagination(
    name: str, content: List[str], break_point: int
) -> Dict[str, List[str]]:
    """Create pagination dictionary for 4-page split."""
    bp = break_point + 2
    return {
        f"{name} cz.1": [name] + content[:bp],
        f"{name} cz.2": content[bp : 2 * bp - 2],
        f"{name} cz.3": content[2 * bp - 2 : 3 * bp - 4],
        f"{name} cz.6": content[3 * bp - 4 :],
    }


def _render_two_pages(
    background: Image.Image, pages: Dict[str, List[str]], font_size: int
) -> Dict[str, dict]:
    """Render 2-page pagination with font size adjustment."""
    keys = list(pages.keys())

    result_1 = draw_text_pagination_first(background, pages[keys[0]], font_size=font_size)
    result_2 = draw_text_pagination_second(background, pages[keys[1]], font_size=font_size)

    while not _text_fits(result_1["drawn_y"], font_size) or not _text_fits(result_2["drawn_y"], font_size):
        font_size -= 1
        result_1 = draw_text_pagination_first(background, pages[keys[0]], font_size=font_size)
        result_2 = draw_text_pagination_second(background, pages[keys[1]], font_size=font_size)

    return {keys[0]: result_1, keys[1]: result_2}


def _render_four_pages(
    background: Image.Image, pages: Dict[str, List[str]], font_size: int
) -> Dict[str, dict]:
    """Render 4-page pagination with font size adjustment."""
    keys = list(pages.keys())

    result_1 = draw_text_pagination_first(background, pages[keys[0]], font_size=font_size)
    result_2 = draw_text_pagination_middle(background, pages[keys[1]], font_size=font_size)
    result_3 = draw_text_pagination_middle(background, pages[keys[2]], font_size=font_size)
    result_6 = draw_text_pagination_second(background, pages[keys[3]], font_size=font_size)

    while any(
        not _text_fits(r["drawn_y"], font_size) for r in [result_1, result_2, result_3, result_6]
    ):
        font_size -= 1
        result_1 = draw_text_pagination_first(background, pages[keys[0]], font_size=font_size)
        result_2 = draw_text_pagination_middle(background, pages[keys[1]], font_size=font_size)
        result_3 = draw_text_pagination_middle(background, pages[keys[2]], font_size=font_size)
        result_6 = draw_text_pagination_second(background, pages[keys[3]], font_size=font_size)

    return {keys[0]: result_1, keys[1]: result_2, keys[2]: result_3, keys[3]: result_6}


def _generate_psalm_image(
    content_dic: Dict[str, List[str]],
    background: Image.Image,
    output_path: Path,
    psalm_key: str = "PSALM RESPONSORYJNY",
) -> str:
    """Generate psalm image with automatic font size adjustment."""
    # Extract numeric prefix for numbered vigil psalms (e.g. "3 PSALM RESPONSORYJNY" → num=3)
    num = None
    if psalm_key != "PSALM RESPONSORYJNY":
        try:
            num = int(psalm_key.split()[0])
        except (ValueError, IndexError):
            pass

    font_size = FONT_SIZE_PSALM
    result = draw_psalm(content_dic, background, font_size, num=num)

    while not _text_fits(result["drawn_y"], font_size):
        font_size -= 1
        result = draw_psalm(content_dic, background, font_size, num=num)

    filename = f"{psalm_key}.jpg"
    result["picture"].save(output_path / filename)
    return filename


def _generate_vigil_images(
    content_dic: Dict[str, List[str]],
    background: Image.Image,
    output_path: Path,
) -> List[str]:
    """Generate images for Easter Vigil readings interleaved with their psalms."""
    posts_list = []

    for key in content_dic:
        if "PSALM" in key:
            filename = _generate_psalm_image(content_dic, background, output_path, psalm_key=key)
            posts_list.append(filename)
        else:
            # Regular reading
            num_pages, optimal_font, pages = _calculate_optimal_pagination(
                content_dic[key], FONT_SIZE_DEFAULT, reading_name=key
            )
            logger.info(f"{key}: {num_pages} page(s), font size {optimal_font}")

            if num_pages == 1:
                result = draw_text(content_dic, background, key, optimal_font)
                result["picture"].save(output_path / f"{key}.jpg")
                posts_list.append(f"{key}.jpg")
            else:
                rendered = _render_smart_pages(background, key, pages, optimal_font)
                for i, img_result in enumerate(rendered):
                    filename = f"{key}{i + 1}.jpg"
                    img_result["picture"].save(output_path / filename)
                    posts_list.append(filename)

    return posts_list


@eel.expose
def draw_post(thedate: str, first_reading_choice: int = 0, mass_set: int = 0) -> List[str]:
    """
    Create post graphics for a given date.

    Args:
        thedate: Date string in YYYY-MM-DD format
        first_reading_choice: On weekday feasts with two first readings to
            choose from, 0 = first option, 1 = the alternative
        mass_set: On days with several sets of readings (Christmas), the
            chosen set's sub-page (get_mass_sets); 0 = the page's own set

    Returns:
        List of generated file paths
    """
    logger.info(f"Fetching readings for {thedate}")

    try:
        content_list = _scrape_content_list(thedate, mass_set)
    except (requests.RequestException, ValueError) as e:
        logger.error(f"Failed to fetch readings: {e}")
        return []

    # Process content
    content_list = _normalize_vigil_markers(content_list, thedate)
    content_list = _clean_content_list(content_list)
    content_list = _normalize_readings(content_list)

    # Detect special Easter week days
    is_vigil = "TRZECIE CZYTANIE" in content_list

    if is_vigil:
        content_dic = _parse_vigil_readings(content_list)
        content_dic = _filter_easter_vigil(content_dic)
    else:
        content_dic = _parse_readings(content_list)
        _apply_first_reading_choice(content_dic, thedate, first_reading_choice)

    # Post-process readings
    _add_psalm_refrains(content_dic)
    _truncate_readings(content_dic)
    _clean_gospel_markers(content_dic)
    _remove_pre_gospel_from_reading(content_dic)
    _remove_liturgical_notes(content_dic)
    _normalize_sekwencja_content(content_dic)

    # Normalise Gospel header structure
    _ensure_gospel_subtitle_slot(content_dic)
    _normalize_passion_gospel_header(content_dic)
    # Detect Passion Gospel (Palm Sunday / Good Friday) — very long Gospel
    is_passion = _is_passion_gospel(content_dic)
    # Split overlong body paragraphs (any reading) so the paginator can place
    # them without overflowing — needed for long Pauline speeches as well as
    # Passion Gospels.
    _split_long_paragraphs(content_dic)

    # Create output directory and clear stale reading images from previous runs.
    # Preserve cover images (anything not matching a reading prefix) so users can
    # regenerate text graphics without losing a cover they've already prepared.
    output_path = WEB_DIR / thedate
    output_path.mkdir(parents=True, exist_ok=True)
    for stale in output_path.glob("*.jpg"):
        if any(p in stale.name for p in READING_PREFIXES):
            stale.unlink()

    # Generate images
    background = _create_background()

    if is_vigil:
        posts_list = _generate_vigil_images(content_dic, background, output_path)
        # Save ordering file so publish() can use the correct sequence
        order_file = output_path / "_order.txt"
        order_file.write_text("\n".join(posts_list), encoding="utf-8")
        logger.info(f"Easter Vigil: {len(posts_list)} images, order saved to _order.txt")
    else:
        posts_list = _generate_reading_images(content_dic, background, output_path, passion_mode=is_passion)
        posts_list.append(_generate_psalm_image(content_dic, background, output_path))

    if is_passion:
        logger.info(f"Passion Gospel detected — Gospel will use extended pagination")

    logger.info(f"Generated {len(posts_list)} images")

    return ["/" + thedate + "/"] + posts_list


def _parse_polish_reference(reference: str) -> Optional[str]:
    """
    Parse Polish Bible reference to English format for bible-api.com.

    Example: "J 5, 1-16" -> "John 5:1-16"
             "Rdz 1, 1-5" -> "Genesis 1:1-5"
    """
    # Clean up the reference
    ref = reference.strip()

    # Pattern: Book Chapter, Verses (e.g., "J 5, 1-16" or "1 Kor 12, 3-7")
    # Handle books with numbers like "1 Kor", "2 Sm"
    pattern = r"^(\d?\s?[A-Za-zżźćńółęąśŻŹĆŃÓŁĘĄŚ]+)\s+(\d+),?\s*([\d\-\.a-z]+)"
    match = re.match(pattern, ref, re.IGNORECASE)

    if not match:
        logger.warning(f"Could not parse reference: {ref}")
        return None

    book_pl = match.group(1).strip()
    chapter = match.group(2)
    verses_raw = match.group(3).replace(" ", "")

    # Strip letter suffixes (a, b, c) from verse numbers - API doesn't support them
    verses_raw = re.sub(r'[a-z]', '', verses_raw)

    # Handle complex verse references (e.g., "16.18-21.24" -> "16-24")
    # Bible API only supports simple ranges, so extract min and max verse
    all_numbers = re.findall(r'\d+', verses_raw)
    if all_numbers:
        min_verse = min(int(n) for n in all_numbers)
        max_verse = max(int(n) for n in all_numbers)
        if min_verse == max_verse:
            verses = str(min_verse)
        else:
            verses = f"{min_verse}-{max_verse}"
    else:
        verses = verses_raw

    # Find English book name
    book_en = POLISH_TO_ENGLISH_BOOKS.get(book_pl)
    if not book_en:
        # Try case-insensitive match
        for pl, en in POLISH_TO_ENGLISH_BOOKS.items():
            if pl.lower() == book_pl.lower():
                book_en = en
                break

    if not book_en:
        logger.warning(f"Unknown book abbreviation: {book_pl}")
        return None

    return f"{book_en} {chapter}:{verses}"


def _fetch_english_bible_text(reference: str) -> Optional[str]:
    """
    Fetch English Bible text from bible-api.com.

    Args:
        reference: English Bible reference (e.g., "John 5:1-16")

    Returns:
        Bible text as string, or None on error
    """
    try:
        # bible-api.com format: https://bible-api.com/john+3:16
        url = f"https://bible-api.com/{reference.replace(' ', '+')}"
        response = requests.get(url, timeout=30)
        response.raise_for_status()

        data = response.json()
        text = None
        if "text" in data:
            text = data["text"].strip()
        elif "verses" in data:
            # Combine verses if returned as array
            text = " ".join(v.get("text", "") for v in data["verses"]).strip()

        if text:
            # Clean text for Midjourney - remove quotation marks that cause text rendering
            text = text.replace('"', '').replace("'", '').replace('"', '').replace('"', '')
            text = text.replace("'", "").replace("'", "")
            # Remove verse numbers
            text = re.sub(r'\d+\s*', '', text)
            return text.strip()

        return None
    except Exception as e:
        logger.error(f"Failed to fetch Bible text for {reference}: {e}")
        return None


@eel.expose
def get_english_reading_text(
    thedate: str, reading_name: str, first_reading_choice: int = 0, mass_set: int = 0
) -> str:
    """
    Get English reading text by parsing Polish reference and fetching from Bible API.

    Args:
        thedate: Date string in YYYY-MM-DD format
        reading_name: Polish reading name (e.g., "EWANGELIA", "PIERWSZE CZYTANIE")

    Returns:
        English Bible text for the reading
    """
    try:
        # Get Polish reading to extract reference
        content_dic = _get_readings_dict(thedate, first_reading_choice, mass_set)

        if reading_name not in content_dic:
            return f"Reading '{reading_name}' not found"

        reading_lines = content_dic[reading_name]
        if not reading_lines:
            return "No reading content"

        # First line contains the reference (e.g., "J 5, 1-16")
        polish_ref = reading_lines[0]
        logger.info(f"Polish reference: {polish_ref}")

        # Parse to English format
        english_ref = _parse_polish_reference(polish_ref)
        if not english_ref:
            return f"Could not parse reference: {polish_ref}"

        logger.info(f"English reference: {english_ref}")

        # Fetch from Bible API
        english_text = _fetch_english_bible_text(english_ref)
        if not english_text:
            return f"Could not fetch text for: {english_ref}"

        return english_text

    except Exception as e:
        logger.error(f"Failed to get English reading: {e}")
        return f"Error: {e}"


@eel.expose
def readings_pol(thedate: str) -> List[str]:
    """Fetch Polish readings."""
    url = f"{LITURGY_URL_PL}/{thedate}"

    try:
        response = requests.get(url, timeout=30)
        response.raise_for_status()
    except requests.RequestException as e:
        logger.error(f"Failed to fetch Polish readings: {e}")
        return []

    soup = BeautifulSoup(response.content, "html.parser")

    try:
        content_list = soup.find_all("div", "txt__rich-area")[1].get_text().split("\n")
        return content_list[3:]
    except (IndexError, AttributeError) as e:
        logger.error(f"Failed to parse Polish readings: {e}")
        return []


def _build_caption(caption: str, thedate: str) -> str:
    """Build the full Instagram caption from user text and metadata."""
    hashtags = " ".join(DEFAULT_HASHTAGS)
    clean_caption = caption.split("\n***\n")[0].rstrip()
    return f"""{clean_caption}
***
Grafika wykonana za pomocą sztucznej inteligencji.

{thedate}

{hashtags}
"""


# Written into a date folder once its post is live, so the same date isn't
# published twice by accident (e.g. retrying after a lost reply). Holds one
# entry per platform; the top-level published_at/media_code are Instagram's,
# as in markers written before Facebook and X were added.
PUBLISHED_MARKER = "_published.json"
# Last publish attempt per platform, failed or not, so the reason for a failure
# can be seen later. Separate from the marker: a failure must not create it.
ATTEMPTS_FILE = "_publish_attempts.json"

PLATFORMS = ("instagram", "facebook", "x")
PLATFORM_LABELS = {"instagram": "Instagram", "facebook": "Facebook", "x": "X"}

# Outcome of each publish request, keyed by the id the browser sends with it:
# None while running, then "" on success or the error message. A page that lost
# its connection mid-publish asks for it via get_publish_result().
_publish_results: Dict[str, Optional[str]] = {}


def _read_published(working_path: Path) -> Dict[str, Dict[str, Optional[str]]]:
    """Platform -> {"published_at", "id"} for every platform this date went out on."""
    marker = working_path / PUBLISHED_MARKER
    if not marker.exists():
        return {}
    try:
        data = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        # Something was published; assume Instagram, the only platform that
        # wrote markers before, rather than risk a duplicate post.
        return {"instagram": {"published_at": "an unknown time", "id": None}}
    if not isinstance(data, dict):
        return {"instagram": {"published_at": "an unknown time", "id": None}}
    platforms = dict(data.get("platforms") or {})
    if "instagram" not in platforms and data.get("published_at"):
        platforms["instagram"] = {"published_at": data["published_at"], "id": data.get("media_code")}
    return platforms


@eel.expose
def get_published_at(thedate: str) -> str:
    """When the Instagram post for this date was published, or "" if it hasn't been."""
    entry = _read_published(WEB_DIR / thedate).get("instagram")
    if not entry:
        return ""
    return entry.get("published_at") or "an unknown time"


@eel.expose
def get_publish_status(thedate: str) -> Dict[str, str]:
    """Platform -> when this date was published there (only platforms it went out on)."""
    return {
        platform: entry.get("published_at") or "an unknown time"
        for platform, entry in _read_published(WEB_DIR / thedate).items()
    }


@eel.expose
def get_publish_platforms() -> Dict[str, bool]:
    """Which platforms are set up in .env (the UI greys out the others)."""
    return {
        "instagram": True,
        "facebook": social.facebook_configured(),
        "x": social.x_configured(),
    }


@eel.expose
def get_publish_result(request_id: str) -> Dict[str, str]:
    """State of a publish request: unknown (never received), running, or done."""
    if request_id not in _publish_results:
        return {"state": "unknown"}
    msg = _publish_results[request_id]
    if msg is None:
        return {"state": "running"}
    return {"state": "done", "message": msg}


def _record_attempt(working_path: Path, platform: str, message: str) -> None:
    """
    Keep each platform's last publish attempt for the date (ATTEMPTS_FILE), so
    a failure can still be seen after the status line is gone.
    """
    path = working_path / ATTEMPTS_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        if not isinstance(data, dict):
            data = {}
    except (OSError, ValueError):
        data = {}
    data[platform] = {
        "at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "ok": message == "",
        "error": message,
    }
    try:
        path.write_text(json.dumps(data), encoding="utf-8")
    except OSError as e:
        logger.warning(f"Could not record the {platform} attempt: {e}")


def _post_url(platform: str, post_id: Optional[str]) -> str:
    if not post_id:
        return ""
    if platform == "instagram":
        return f"https://www.instagram.com/p/{post_id}/"
    if platform == "facebook":
        return social.facebook_post_url(post_id)
    if platform == "x":
        return f"https://x.com/i/web/status/{post_id}"
    return ""


@eel.expose
def get_publish_report(thedate: str) -> Dict[str, dict]:
    """
    Per platform, for the date: when it was published (with a link to the
    post) and the last attempt, failed or not. Only platforms with either.
    """
    working_path = WEB_DIR / thedate
    report: Dict[str, dict] = {}
    for platform, entry in _read_published(working_path).items():
        report[platform] = {
            "published_at": entry.get("published_at") or "an unknown time",
            "url": _post_url(platform, entry.get("id")),
            "mass_set": entry.get("mass_set", ""),
        }
    path = working_path / ATTEMPTS_FILE
    try:
        attempts = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        if not isinstance(attempts, dict):
            attempts = {}
    except (OSError, ValueError):
        attempts = {}
    for platform, attempt in attempts.items():
        report.setdefault(platform, {})["last_attempt"] = attempt
    return report


@eel.expose
def check_facebook() -> dict:
    """Test the Facebook Page setup without posting (see social.check_facebook)."""
    try:
        result = social.check_facebook()
    except Exception as e:
        logger.exception("Facebook check crashed")
        result = {"ok": False, "steps": [{"name": "Check", "ok": False, "detail": str(e)}]}
    logger.info(f"Facebook check: {'OK' if result['ok'] else result['steps'][-1]['detail']}")
    return result


def _label_published(working_path: Path, platform: str, label: str) -> None:
    """Note which set of readings (e.g. "Msza w nocy") the platform's post was."""
    marker_path = working_path / PUBLISHED_MARKER
    try:
        data = json.loads(marker_path.read_text(encoding="utf-8"))
        entry = data["platforms"][platform]
    except (OSError, ValueError, KeyError, TypeError):
        return  # nothing published there (yet)
    entry["mass_set"] = label
    try:
        marker_path.write_text(json.dumps(data), encoding="utf-8")
    except OSError as e:
        logger.warning(f"Could not note the set of readings for {platform}: {e}")


def _mark_published(working_path: Path, platform: str, post_id: Optional[str]) -> None:
    marker_path = working_path / PUBLISHED_MARKER
    try:
        data = json.loads(marker_path.read_text(encoding="utf-8")) if marker_path.exists() else {}
        if not isinstance(data, dict):
            data = {}
    except (OSError, ValueError):
        data = {}
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    platforms = data.setdefault("platforms", {})
    if "instagram" not in platforms and data.get("published_at"):
        platforms["instagram"] = {"published_at": data["published_at"], "id": data.get("media_code")}
    platforms[platform] = {"published_at": now, "id": post_id}
    if platform == "instagram":
        data["published_at"] = now
        data["media_code"] = post_id
    try:
        marker_path.write_text(json.dumps(data), encoding="utf-8")
    except OSError as e:
        # The post is live, so this must not turn into a failure.
        logger.warning(f"Published to {platform}, but could not write {PUBLISHED_MARKER}: {e}")


@eel.expose
def publish(
    thedate: str,
    caption: str,
    force: bool = False,
    request_id: str = "",
    platforms: Optional[List[str]] = None,
    mass_set_label: str = "",
) -> str:
    """
    Publish the date's images to Instagram, Facebook and/or X.

    Args:
        thedate: Date string for the post
        caption: Custom caption text
        force: Publish even where this date was already published
        request_id: Browser-generated id for get_publish_result()
        platforms: Any of "instagram", "facebook", "x" (default: Instagram only)
        mass_set_label: Which set of readings this post is ("Msza w nocy"), on
            days with several; recorded so a second post for the date can say so

    Returns:
        Empty string if every platform succeeded. Otherwise the error; with
        more than one platform, one "Platform: result" line each.
    """
    logger.info(f"publish({thedate}) called (force={force}, platforms={platforms})")
    if request_id:
        _publish_results[request_id] = None
    try:
        msg = _publish(thedate, caption, force, platforms, mass_set_label)
    except Exception as e:
        logger.exception("publish() crashed")
        msg = f"Failed to publish: {e}"
    if request_id:
        _publish_results[request_id] = msg
    return msg


def _publish(
    thedate: str, caption: str, force: bool, platforms: Optional[List[str]] = None, mass_set_label: str = ""
) -> str:
    if platforms is None:
        platforms = ["instagram"]
    selected = [p for p in PLATFORMS if p in platforms]
    if not selected:
        return "Choose at least one platform to publish to"

    working_path = WEB_DIR / thedate
    if not working_path.is_dir():
        msg = f"Nothing to publish for {thedate} — tap Create post first"
        logger.error(msg)
        return msg

    results: Dict[str, str] = {}
    published = _read_published(working_path)
    for platform in selected:
        if platform in published and not force:
            when = published[platform].get("published_at") or "an unknown time"
            results[platform] = f"The post for {thedate} was already published at {when}"
            logger.warning(f"{PLATFORM_LABELS[platform]}: {results[platform]}")
    to_publish = [p for p in selected if p not in results]
    if not to_publish:
        return _combine_results(selected, results)

    ordered_files = _prepare_post_images(thedate, working_path)
    if isinstance(ordered_files, str):
        return ordered_files

    full_caption = _build_caption(caption, thedate)
    publishers = {
        "instagram": lambda: _publish_instagram(thedate, working_path, ordered_files, full_caption),
        "facebook": lambda: _publish_facebook(thedate, working_path, ordered_files, full_caption),
        "x": lambda: _publish_x(thedate, working_path, ordered_files, caption),
    }
    for platform in to_publish:
        try:
            results[platform] = publishers[platform]()
        except Exception as e:
            logger.exception(f"Publishing to {platform} crashed")
            results[platform] = f"Failed to publish: {e}"
        _record_attempt(working_path, platform, results[platform])
        # Only what this publish put live: a failure leaves the earlier post's label
        went_live = results[platform] == "" or "is live, but reply" in results[platform]
        if mass_set_label and went_live:
            _label_published(working_path, platform, mass_set_label)

    if any(results[p] == "" for p in to_publish):
        # This day is out, so earlier days' cover histories are no longer needed
        try:
            cover_history.prune_before(WEB_DIR, thedate)
        except Exception as e:
            logger.warning(f"Could not clean up old cover histories: {e}")
    return _combine_results(selected, results)


def _combine_results(selected: List[str], results: Dict[str, str]) -> str:
    if len(selected) == 1:
        return results[selected[0]]
    if all(results[p] == "" for p in selected):
        return ""
    return "\n".join(
        f"{PLATFORM_LABELS[p]}: {results[p] or 'published'}" for p in selected
    )


def _prepare_post_images(thedate: str, working_path: Path):
    """The images in posting order (cover first), or an error message."""
    # Detect Easter week special days
    is_vigil = (working_path / "_order.txt").exists()

    # Order files: cover first (any non-reading image), then readings in order
    # SEKWENCJA is between DRUGIE and EWANGELIA
    reading_prefixes = READING_PREFIXES
    all_images = sorted(f for f in os.listdir(working_path) if f.endswith((".jpg", ".webp", ".png", ".jpeg")))
    cover_images = [f for f in all_images if not any(p in f for p in reading_prefixes)]

    # Check what's on disk before logging in, so these fail in a second
    if not cover_images:
        msg = f"No cover image found — add a file starting with 'cover' or 'mateusztront' to web/{thedate}/"
        logger.error(msg)
        return msg

    if not is_vigil and len(cover_images) == len(all_images):
        msg = f"No reading graphics for {thedate} — tap Create post first"
        logger.error(msg)
        return msg

    # Convert the cover to 1080x1080 JPEG (Instagram requires consistent dimensions).
    # Use only the newest cover image: one made after the date was published sits
    # next to the old cover.jpg, and both would be saved as cover.jpg and posted twice.
    src = max((working_path / f for f in cover_images), key=lambda p: p.stat().st_mtime)
    dst = working_path / "cover.jpg"
    img = Image.open(src).convert("RGB")
    img = img.resize((IMAGE_SIZE, IMAGE_SIZE), Image.LANCZOS)
    img.save(dst, "JPEG", quality=95)
    if src != dst:
        src.unlink()
    cover_files = [dst]

    if is_vigil:
        # Use the ordering file written by draw_post()
        order_file = working_path / "_order.txt"
        ordered_reading_files = [
            working_path / f for f in order_file.read_text(encoding="utf-8").splitlines() if f.strip()
        ]
        return list(cover_files) + ordered_reading_files

    ordered_files = list(cover_files)
    for prefix in reading_prefixes:
        for filename in all_images:
            if prefix in filename:
                ordered_files.append(working_path / filename)
    return ordered_files


def _publish_instagram(thedate: str, working_path: Path, ordered_files: List[Path], full_caption: str) -> str:
    if len(ordered_files) > MAX_CAROUSEL_IMAGES:
        msg = f"Too many images ({len(ordered_files)}) — Instagram limit is {MAX_CAROUSEL_IMAGES}"
        logger.error(msg)
        return msg

    try:
        client = login_user()
    except Exception as e:
        msg = f"Failed to login to Instagram: {e}"
        logger.error(msg)
        return msg

    alt_text = {
        "custom_accessibility_caption": (
            "Biblia, czytania, Duch Święty, Kościół Katolicki, "
            "czytania na dziś, AI, sztuczna inteligencja"
        )
    }

    logger.info(f"Instagram: publishing {len(ordered_files)} images for {thedate}")
    try:
        media = client.album_upload(
            paths=[str(p) for p in ordered_files],
            caption=full_caption,
            extra_data=alt_text,
        )
        media_code = getattr(media, "code", None)
    except ValidationError as e:
        # instagrapi validates Instagram's reply only AFTER configure_sidecar has
        # succeeded, so a schema mismatch (e.g. account_badges sent as ints instead
        # of dicts) means the post IS live. Reporting failure here led to retries
        # and duplicate posts.
        last_json = getattr(client, "last_json", None) or {}
        if last_json.get("status") == "ok" and last_json.get("media"):
            logger.warning(f"Published, but instagrapi could not parse Instagram's reply: {e}")
            media_code = last_json["media"].get("code") if isinstance(last_json["media"], dict) else None
        else:
            msg = f"Failed to publish: {e}"
            logger.error(msg)
            return msg
    except Exception as e:
        msg = f"Failed to publish: {e}"
        logger.error(msg)
        return msg

    _mark_published(working_path, "instagram", media_code)
    logger.info(f"Instagram: published post for {thedate}")
    return ""


def _publish_facebook(thedate: str, working_path: Path, ordered_files: List[Path], full_caption: str) -> str:
    logger.info(f"Facebook: publishing {len(ordered_files)} images for {thedate}")
    try:
        post_id = social.publish_facebook(ordered_files, full_caption)
    except social.PublishError as e:
        msg = f"Failed to publish: {e}"
        logger.error(f"Facebook: {msg}")
        return msg
    except requests.RequestException as e:
        msg = f"Failed to publish: {e}"
        logger.error(f"Facebook: {msg}")
        return msg
    _mark_published(working_path, "facebook", post_id)
    return ""


def _publish_x(thedate: str, working_path: Path, ordered_files: List[Path], caption: str) -> str:
    logger.info(f"X: publishing {len(ordered_files)} images for {thedate}")
    try:
        social.publish_x(
            ordered_files,
            caption,
            thedate,
            # Mark as soon as the first post is live, so a failed reply
            # doesn't lead to the whole thread being posted again.
            on_first_post=lambda post_id: _mark_published(working_path, "x", post_id),
        )
    except (social.PublishError, requests.RequestException) as e:
        msg = f"Failed to publish: {e}"
        logger.error(f"X: {msg}")
        return msg
    return ""


# =============================================================================
# MIDJOURNEY COVER GENERATION FUNCTIONS
# =============================================================================


def _get_readings_dict(
    thedate: str, first_reading_choice: Optional[int] = 0, mass_set: int = 0
) -> Dict[str, List[str]]:
    """
    Fetch and parse readings for a given date.

    This is a helper that extracts the readings parsing logic
    so it can be reused by cover generation functions.
    first_reading_choice=None leaves an alternative first reading in place
    (as DRUGIE CZYTANIE) instead of picking one.
    """
    content_list = _scrape_content_list(thedate, mass_set)
    content_list = _normalize_vigil_markers(content_list, thedate)
    content_list = _clean_content_list(content_list)
    content_list = _normalize_readings(content_list)

    is_vigil = "TRZECIE CZYTANIE" in content_list
    if is_vigil:
        content_dic = _parse_vigil_readings(content_list)
        content_dic = _filter_easter_vigil(content_dic)
    else:
        content_dic = _parse_readings(content_list)
        if first_reading_choice is not None:
            _apply_first_reading_choice(content_dic, thedate, first_reading_choice)

    _add_psalm_refrains(content_dic)
    _truncate_readings(content_dic)
    _clean_gospel_markers(content_dic)
    _remove_pre_gospel_from_reading(content_dic)
    _remove_liturgical_notes(content_dic)
    _normalize_sekwencja_content(content_dic)
    _ensure_gospel_subtitle_slot(content_dic)

    return content_dic


_mass_sets_cache: Dict[str, tuple] = {}


def _mass_sets_for(thedate: str) -> List[tuple]:
    """(label, sub-page) of the date's alternative sets of readings; [] if one set."""
    cached = _mass_sets_cache.get(thedate)
    if cached and time.monotonic() - cached[0] < CONTENT_CACHE_SECONDS:
        return list(cached[1])
    response = _fetch_liturgy_page(f"{LITURGY_URL_PL}/{thedate}")
    soup = BeautifulSoup(response.content, "html.parser")
    idx_div = soup.find("div", "content_index")
    sets = _extract_mass_sets(idx_div) if idx_div else []
    if len(sets) < 2:
        sets = []
    _mass_sets_cache[thedate] = (time.monotonic(), list(sets))
    return sets


@eel.expose
def get_mass_sets(thedate: str) -> List[dict]:
    """
    The date's sets of readings to choose from (Christmas: Msza Wigilii, w nocy,
    o świcie, w dzień), each {"page", "label", "gospel"}; [] on ordinary days.
    """
    try:
        sets = _mass_sets_for(thedate)
    except Exception as e:
        logger.error(f"Failed to check for alternative sets of readings: {e}")
        return []
    result = []
    for label, page in sets:
        gospel = ""
        try:
            gospel_lines = _get_readings_dict(thedate, 0, page).get("EWANGELIA") or []
            gospel = gospel_lines[0] if gospel_lines else ""
        except Exception as e:
            logger.warning(f"Could not read the Gospel of '{label}' for {thedate}: {e}")
        result.append({"page": page, "label": label, "gospel": gospel})
    if result:
        logger.info(f"{thedate}: {len(result)} sets of readings: " + ", ".join(r["label"] for r in result))
    return result


@eel.expose
def get_first_reading_options(thedate: str, mass_set: int = 0) -> List[str]:
    """
    References of the first readings to choose from on weekday feasts
    (e.g. ["Ez 47,1-2.8-9.12", "1 Kor 3.9b-11.16-17"]), or [] on other days.
    """
    try:
        content_dic = _get_readings_dict(thedate, first_reading_choice=None, mass_set=mass_set)
        if not _has_alternative_first_reading(thedate, content_dic):
            return []
        return [
            (content_dic["PIERWSZE CZYTANIE"] or ["?"])[0],
            (content_dic["DRUGIE CZYTANIE"] or ["?"])[0],
        ]
    except Exception as e:
        logger.error(f"Failed to get first reading options: {e}")
        return []


@eel.expose
def get_readings_for_cover(thedate: str, first_reading_choice: int = 0, mass_set: int = 0) -> Dict[str, str]:
    """
    Get readings dictionary for user to select which one to use for cover.

    Returns dict with reading names as keys and preview text as values.
    """
    try:
        content_dic = _get_readings_dict(thedate, first_reading_choice, mass_set)
        logger.info(f"get_readings_for_cover({thedate}) -> {list(content_dic.keys())}")

        # Return preview (first few lines) of each reading
        readings = {
            name: " ".join(text[:3])[:200] + "..."
            for name, text in content_dic.items()
        }
    except ReadingsUnavailable as e:
        logger.error(f"Failed to get readings for cover: {e}")
        raise
    except Exception as e:
        logger.exception("Failed to get readings for cover")
        # Raised to the page (the promise rejects with this text) instead of
        # an empty list, which looked like "loaded, but no readings".
        raise ReadingsUnavailable(f"Couldn't read the readings for {thedate}: {e}") from e
    if not readings:
        raise ReadingsUnavailable(f"No readings found for {thedate}")
    return readings


@eel.expose
def get_full_reading_text(
    thedate: str, reading_name: str, first_reading_choice: int = 0, mass_set: int = 0
) -> str:
    """Get the full text of a specific reading."""
    try:
        content_dic = _get_readings_dict(thedate, first_reading_choice, mass_set)
        if reading_name in content_dic:
            return "\n".join(content_dic[reading_name])
        return ""
    except Exception as e:
        logger.error(f"Failed to get reading text: {e}")
        return ""


@eel.expose
def generate_cover_prompt(reading_text: str, reading_name: str) -> str:
    """
    Generate a Midjourney prompt from reading text using LLM.

    Returns the generated prompt for user to edit.
    """
    try:
        return generate_midjourney_prompt(reading_text, reading_name)
    except Exception as e:
        logger.error(f"Failed to generate prompt: {e}")
        return f"Error generating prompt: {e}"


@eel.expose
def generate_cover_prompt_variations(
    reading_text: str, reading_name: str, num_variations: int = 3
) -> List[str]:
    """
    Generate multiple prompt variations for user to choose from.

    Returns list of prompts.
    """
    try:
        return generate_prompt_variations(reading_text, reading_name, num_variations)
    except Exception as e:
        logger.error(f"Failed to generate prompt variations: {e}")
        return [f"Error: {e}"]


@eel.expose
def generate_cover_image(thedate: str, prompt: str) -> str:
    """
    Generate cover image via Midjourney with the given prompt.

    Returns path to the saved image, or error message.
    """
    try:
        logger.info(f"Generating cover for {thedate} with prompt: {prompt[:50]}...")

        output_path = WEB_DIR / thedate
        output_path.mkdir(parents=True, exist_ok=True)

        mj = MidjourneyWrapper()
        cover_path = mj.generate(
            prompt=prompt,
            save_path=output_path / "mateusztront.jpg",
            auto_upscale=True,
        )

        logger.info(f"Cover generated: {cover_path}")
        return f"/{thedate}/mateusztront.jpg"

    except Exception as e:
        logger.error(f"Failed to generate cover: {e}")
        return f"Error: {e}"


@eel.expose
def check_cover_exists(thedate: str) -> bool:
    """Check if a cover image already exists for the given date."""
    cover_path = WEB_DIR / thedate / "mateusztront.jpg"
    return cover_path.exists()


# =============================================================================
# COVER HISTORY: grids, upscales and variations kept per day (cover_history.py)
# =============================================================================


def _grid_reply(thedate: str, grid: dict) -> dict:
    """What the page needs to show a grid and upscale from it."""
    return {
        "grid_id": grid["id"],
        "grid_url": f"/{thedate}/{cover_history.HISTORY_DIRNAME}/{grid['file']}",
        "message_id": grid["message_id"],
        "buttons": grid.get("buttons", {}),
    }


@eel.expose
def generate_cover_grid(thedate: str, prompt: str, reading_name: str = "") -> dict:
    """
    Generate a 4-image grid from a prompt (starts a new chain in the day's
    history). Returns grid_id, grid_url, message_id and the U1-U4 buttons.
    reading_name: the reading the prompt was made from, kept so Publish can
    check the cover matches the caption's reading.
    """
    try:
        logger.info(f"Generating grid for {thedate} with prompt: {prompt[:50]}...")
        mj = MidjourneyWrapper()
        result = mj.generate_grid(prompt)
        grid = cover_history.add_grid(
            WEB_DIR, thedate, result, prompt,
            extract_upscale_buttons(result.get("components", [])),
            download=mj.download, source="prompt", reading=reading_name or "",
        )
        logger.info(f"Grid #{grid['id']} saved for {thedate}")
        return _grid_reply(thedate, grid)
    except PromptNotStarted as e:
        msg = str(e)
        risky = find_risky_words(prompt)
        if risky:
            msg += " Words in this prompt it often refuses: " + ", ".join(f"'{w}'" for w in risky) + "."
        logger.error(f"Failed to generate grid: {msg}")
        return {"error": msg, "refused": True}
    except Exception as e:
        logger.error(f"Failed to generate grid: {e}")
        return {"error": str(e)}


@eel.expose
def check_cover_prompt(prompt: str) -> dict:
    """
    Words in the prompt Midjourney may refuse, and the prompt with the ones
    that have a safe replacement swapped (same as the prompt if none have).
    """
    return {"risky": find_risky_words(prompt), "suggestion": suggest_safer_prompt(prompt)}


@eel.expose
def upscale_cover(thedate: str, message_id: str, custom_id: str) -> str:
    """
    Upscale one image of a grid (from the history), save it in the history and
    make it the cover. Returns the cover's path, or "Error: ...".
    """
    try:
        logger.info(f"Upscaling variant for {thedate}...")
        data = cover_history.load(WEB_DIR, thedate)
        grid = cover_history.grid_for_message(data, message_id)
        if grid is None:
            return "Error: this grid isn't in the day's history anymore"
        variant = next((k for k, v in grid.get("buttons", {}).items() if v == custom_id), "U?")

        mj = MidjourneyWrapper()
        result = mj.upscale(message_id, custom_id)
        image = cover_history.add_image(
            WEB_DIR, thedate, grid["id"], variant, result,
            extract_vary_buttons(result.get("components", [])),
            download=mj.download,
        )
        if not image["vary"]:
            logger.warning(f"No Vary buttons on Midjourney's upscale of grid #{grid['id']}")
        logger.info(f"Cover upscaled: #{image['id']} ({variant} of grid #{grid['id']})")
        return f"/{thedate}/{cover_history.COVER_FILENAME}"
    except Exception as e:
        logger.error(f"Failed to upscale: {e}")
        return f"Error: {e}"


@eel.expose
def vary_cover(thedate: str, image_id: int, strength: str) -> dict:
    """
    Midjourney "Vary (Subtle)" / "Vary (Strong)" on a history image: a new
    grid made from it, added to the history. Same reply as generate_cover_grid.
    """
    try:
        if strength not in ("subtle", "strong"):
            return {"error": f"Unknown variation strength: {strength}"}
        data = cover_history.load(WEB_DIR, thedate)
        image = cover_history.get_item(data, image_id, "image")
        custom_id = image.get("vary", {}).get(strength)
        if not custom_id:
            return {"error": f"Midjourney gave no Vary ({strength}) button for #{image_id}"}

        logger.info(f"Vary ({strength}) of #{image_id} for {thedate}...")
        mj = MidjourneyWrapper()
        result = mj.vary(image["message_id"], custom_id, image.get("prompt", ""))
        grid = cover_history.add_grid(
            WEB_DIR, thedate, result, image.get("prompt", ""),
            extract_upscale_buttons(result.get("components", [])),
            download=mj.download, source=strength, parent=image["id"],
            reading=image.get("reading", ""),
        )
        logger.info(f"Grid #{grid['id']} = Vary ({strength}) of #{image_id}")
        return _grid_reply(thedate, grid)
    except Exception as e:
        logger.error(f"Failed to vary: {e}")
        return {"error": str(e)}


@eel.expose
def get_cover_history(thedate: str) -> dict:
    """The day's grids and images, newest first, and which image is the cover."""
    try:
        return cover_history.view(WEB_DIR, thedate)
    except Exception as e:
        logger.error(f"Failed to read cover history: {e}")
        return {"items": [], "cover": None, "error": str(e)}


@eel.expose
def get_publish_check(thedate: str) -> dict:
    """
    What Publish checks before posting: is there a cover, how many reading
    graphics are there, and which reading the cover was made from ("" if
    unknown, e.g. a cover made before readings were recorded).
    """
    working_path = WEB_DIR / thedate
    result = {"cover": False, "reading_images": 0, "cover_reading": ""}
    if not working_path.is_dir():
        return result
    images = [f for f in os.listdir(working_path) if f.lower().endswith((".jpg", ".webp", ".png", ".jpeg"))]
    is_reading = lambda f: any(p in f for p in READING_PREFIXES)
    result["cover"] = any(not is_reading(f) for f in images)
    order_file = working_path / "_order.txt"
    if order_file.exists():  # Easter Vigil: graphics listed by draw_post()
        names = [n for n in order_file.read_text(encoding="utf-8").splitlines() if n.strip()]
        result["reading_images"] = sum((working_path / n).exists() for n in names)
    else:
        result["reading_images"] = sum(is_reading(f) for f in images)
    try:
        result["cover_reading"] = cover_history.cover_reading(cover_history.load(WEB_DIR, thedate))
    except Exception as e:
        logger.warning(f"Could not read cover history for {thedate}: {e}")
    return result


@eel.expose
def upload_cover(thedate: str, data_url: str, reading_name: str = "") -> str:
    """
    Use an image from the user's device as the day's cover (kept in the cover
    history). data_url: "data:image/...;base64,...". Returns the cover's path
    or "Error: ...".
    """
    import base64

    try:
        if not thedate:
            return "Error: pick a date first"
        payload = data_url.split(",", 1)[1] if "," in data_url else data_url
        image_bytes = base64.b64decode(payload)
        (WEB_DIR / thedate).mkdir(parents=True, exist_ok=True)
        item = cover_history.add_uploaded_image(WEB_DIR, thedate, image_bytes, reading_name or "")
        logger.info(f"Cover for {thedate} uploaded as history #{item['id']} ({len(image_bytes)} bytes)")
        return f"/{thedate}/{cover_history.COVER_FILENAME}"
    except Exception as e:
        logger.error(f"Failed to upload cover: {e}")
        return f"Error: couldn't use that image ({e})"


@eel.expose
def use_history_cover(thedate: str, image_id: int) -> str:
    """Make any image from the day's history the cover. Returns its path or "Error: ..."."""
    try:
        cover_history.set_cover(WEB_DIR, thedate, image_id)
        logger.info(f"Cover for {thedate} set to history #{image_id}")
        return f"/{thedate}/{cover_history.COVER_FILENAME}"
    except Exception as e:
        logger.error(f"Failed to set cover: {e}")
        return f"Error: {e}"


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    draw_post("2025-04-25")
