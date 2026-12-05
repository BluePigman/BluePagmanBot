from concurrent.futures import ThreadPoolExecutor
import datetime
import re
from typing import Any, Optional

from bs4 import BeautifulSoup
import requests

import config
from Utils.utils import (
    check_cooldown,
    fetch_cmd_data,
    impersonated_request,
    log_err,
    proxy_request,
)

LETTERBOXD_BASE_URL = "https://letterboxd.com"
AUTOCOMPLETE_URL = f"{LETTERBOXD_BASE_URL}/s/autocompletefilm"
REQUEST_TIMEOUT = 10

_TRAILING_YEAR_RE = re.compile(r"\s*[\(\[]?(\d{4})[\)\]]?$")
_AVG_RATING_TITLE_RE = re.compile(
    r"Weighted average of ([\d.]+) based on ([\d,]+) ratings?", re.IGNORECASE
)
_TOP_500_RE = re.compile(r"(\d+)\s+in the Letterboxd Top 500", re.IGNORECASE)


def extract_year(query: str) -> tuple[str, Optional[int]]:
    """Extract a trailing 4-digit release year from a query if valid and non-destructive."""
    stripped = query.strip()
    match = _TRAILING_YEAR_RE.search(stripped)
    if not match:
        return stripped, None

    year = int(match.group(1))
    current_year = datetime.datetime.now().year
    cleaned = stripped[:match.start()].strip()

    if not cleaned or not (1878 <= year <= current_year + 15):
        return stripped, None

    return cleaned, year


def _request_letterboxd(
    url: str, params: Optional[dict[str, Any]] = None
) -> Any:
    request_kwargs: dict[str, Any] = {"timeout": REQUEST_TIMEOUT}
    if params is not None:
        request_kwargs["params"] = params

    if getattr(config, "PROXY", None):
        try:
            return proxy_request("GET", url, **request_kwargs)
        except requests.RequestException as e:
            log_err(e)
            return None

    return impersonated_request("GET", url, **request_kwargs)


def _autocomplete_films(query: str, limit: int = 25) -> list[dict[str, Any]]:
    res = _request_letterboxd(
        AUTOCOMPLETE_URL,
        params={"q": query, "limit": limit},
    )
    if not res or not res.ok:
        return []

    try:
        payload = res.json()
    except ValueError:
        return []

    data = payload.get("data")
    return data if isinstance(data, list) else []


def _pick_best_hit(
    hits: list[dict[str, Any]], title: str, year: Optional[int]
) -> Optional[dict[str, Any]]:
    if not hits:
        return None

    if year is None:
        return hits[0]

    year_matches = [h for h in hits if h.get("releaseYear") == year]
    if not year_matches:
        return None

    target = title.strip().lower()
    for hit in year_matches:
        names = (
            (hit.get("name") or "").strip().lower(),
            (hit.get("originalName") or "").strip().lower(),
        )
        if target in names:
            return hit

    return year_matches[0]


def _search_letterboxd(
    query: str, year: Optional[int] = None, year_from_query: bool = False
) -> Optional[dict[str, Any]]:
    if year is None:
        return _pick_best_hit(_autocomplete_films(query, limit=10), query, None)

    hits = _autocomplete_films(query, limit=25)
    match = _pick_best_hit(hits, query, year)
    if match:
        return match

    # Fall back to searching with the year included (handles obscure year matches
    # outside the top 25, and titles containing a year like "Wonder Woman 1984").
    combined_query = f"{query} {year}"
    fallback_hits = _autocomplete_films(combined_query, limit=25)
    match = _pick_best_hit(fallback_hits, query, year)
    if match:
        return match

    if year_from_query and fallback_hits:
        return fallback_hits[0]

    return None


def _parse_rating_histogram(html: str) -> tuple[Optional[str], Optional[str]]:
    if not html or not html.strip():
        return None, None

    soup = BeautifulSoup(html, "lxml")
    avg_link = soup.select_one("a.averagerating")
    if not avg_link:
        return None, None

    title_attr = avg_link.get("title")
    if isinstance(title_attr, str):
        match = _AVG_RATING_TITLE_RE.search(title_attr)
        if match:
            return match.group(1), match.group(2)

    displayed = avg_link.get_text(strip=True)
    return (displayed or None), None


def _parse_top_500_rank(html: str) -> Optional[int]:
    if not html or not html.strip():
        return None

    soup = BeautifulSoup(html, "lxml")
    top_elem = soup.select_one(".production-statistic.-topFilms")
    if not top_elem:
        return None

    label = top_elem.select_one(".label")
    if label:
        rank_text = label.get_text(strip=True).replace(",", "")
        if rank_text.isdigit():
            return int(rank_text)

    aria = top_elem.get("aria-label")
    if isinstance(aria, str):
        match = _TOP_500_RE.search(aria)
        if match:
            return int(match.group(1))

    return None


def _fetch_film_details(slug: str) -> Optional[dict[str, Any]]:
    rating_url = f"{LETTERBOXD_BASE_URL}/csi/film/{slug}/rating-histogram/"
    stats_url = f"{LETTERBOXD_BASE_URL}/csi/film/{slug}/stats/"

    with ThreadPoolExecutor(max_workers=2) as executor:
        rating_future = executor.submit(_request_letterboxd, rating_url)
        stats_future = executor.submit(_request_letterboxd, stats_url)
        rating_res = rating_future.result()
        stats_res = stats_future.result()

    if not rating_res or not rating_res.ok:
        return None

    avg_rating, rating_count = _parse_rating_histogram(rating_res.text)
    top_rank = (
        _parse_top_500_rank(stats_res.text)
        if stats_res and stats_res.ok
        else None
    )

    return {
        "avg_rating": avg_rating,
        "rating_count": rating_count,
        "top_rank": top_rank,
    }


def _format_rating(film: dict[str, Any], details: dict[str, Any]) -> str:
    title = film.get("name") or "Unknown"
    year = film.get("releaseYear")
    header = (
        f"Letterboxd rating for {title} ({year})"
        if year
        else f"Letterboxd rating for {title}"
    )

    avg_rating = details.get("avg_rating")
    if not avg_rating:
        return f"{header} - No average rating available."

    rating_count = details.get("rating_count")
    if rating_count:
        unit = "rating" if rating_count == "1" else "ratings"
        count_part = f", {rating_count} {unit}"
    else:
        count_part = ""

    top_rank = details.get("top_rank")
    rank_part = f" (#{top_rank} in Top 500)" if top_rank else ""

    return f"{header} - {avg_rating}/5{count_part}{rank_part}"


def reply_with_letterboxd(self, message):
    try:
        cmd = fetch_cmd_data(
            self, message, arg_types={"year": int}, split_params=True
        )

        if not check_cooldown(cmd.state, cmd.nick, cmd.cooldown):
            return

        if not cmd.params:
            self.send_privmsg(
                cmd.channel, f"{cmd.username}, please provide a movie name."
            )
            return

        query = " ".join(cmd.params)
        year = cmd.args.get("year")
        year_from_query = False

        if year is None and len(cmd.params) > 1:
            query, year = extract_year(query)
            year_from_query = year is not None

        film = _search_letterboxd(query, year=year, year_from_query=year_from_query)
        if not film or not film.get("slug"):
            self.send_privmsg(cmd.channel, "No results found.")
            return

        details = _fetch_film_details(film["slug"])
        if details is None:
            self.send_privmsg(cmd.channel, "Failed to fetch Letterboxd rating.")
            return

        self.send_privmsg(cmd.channel, _format_rating(film, details))

    except Exception as e:
        self.send_privmsg(cmd.channel, "Unexpected error occurred.")
        log_err(e)
