from pathlib import Path
import re
import sys
import traceback
from typing import Any

# Ensure repository root is on sys.path when run directly
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import config
from Commands import letterboxd
from Utils.utils import impersonated_request, proxy_request

BLOCK_MARKERS = (
    "just a moment",
    "cf-browser-verification",
    "cf-challenge",
    "attention required",
    "you have been blocked",
    "access denied",
    "enable javascript and cookies",
    "verify you are human",
    "sorry, you have been blocked",
)

INTERESTING_HEADERS = (
    "server",
    "content-type",
    "cf-ray",
    "cf-mitigated",
    "cf-chl-out",
    "retry-after",
    "x-frame-options",
)


class DummyBot:
    def __init__(self):
        self.state = {}
        self.cooldown = 0
        self.sent_messages = []

    def send_privmsg(self, channel: str, text: str) -> None:
        self.sent_messages.append((channel, text))


def _extract_html_title(text: str) -> str | None:
    match = re.search(r"<title[^>]*>(.*?)</title>", text, re.IGNORECASE | re.DOTALL)
    if not match:
        return None
    return re.sub(r"\s+", " ", match.group(1)).strip()


def _inspect_response(
    label: str,
    url: str,
    params: dict[str, Any] | None = None,
    expect_json: bool = False,
    use_proxy: bool = False,
) -> dict[str, Any]:
    mode = "config.PROXY (proxy_request)" if use_proxy else "Direct (impersonated_request)"
    print(f"\n[Probe] {label} [{mode}]")
    print(f"  URL: {url}" + (f" params={params}" if params else ""))

    try:
        request_kwargs: dict[str, Any] = {"timeout": letterboxd.REQUEST_TIMEOUT}
        if params is not None:
            request_kwargs["params"] = params

        if use_proxy:
            res = proxy_request("GET", url, **request_kwargs)
        else:
            res = impersonated_request("GET", url, **request_kwargs)
    except Exception as exc:
        print(f"  ERROR: Exception during request: {type(exc).__name__}: {exc}")
        traceback.print_exc()
        return {"ok": False, "blocked": False, "reason": f"exception: {exc}"}

    if res is None:
        print("  ERROR: impersonated_request returned None (CurlError / network / TLS / timeout failure; see stderr/stdout above).")
        return {"ok": False, "blocked": False, "reason": "impersonated_request returned None"}

    status = res.status_code
    headers_lower = {k.lower(): v for k, v in res.headers.items()}
    print(f"  HTTP Status: {status} (ok={res.ok})")

    relevant = {h: headers_lower[h] for h in INTERESTING_HEADERS if h in headers_lower}
    if relevant:
        print(f"  Headers: {relevant}")

    body = res.text or ""
    body_lower = body.lower()
    html_title = _extract_html_title(body)
    if html_title:
        print(f"  HTML <title>: {html_title}")

    matched_markers = [m for m in BLOCK_MARKERS if m in body_lower]
    cf_mitigated = headers_lower.get("cf-mitigated")
    is_blocked = (
        status in (403, 429, 503)
        or bool(cf_mitigated)
        or bool(matched_markers)
    )

    if expect_json:
        try:
            payload = res.json()
            data = payload.get("data") if isinstance(payload, dict) else None
            count = len(data) if isinstance(data, list) else "N/A"
            print(f"  JSON parsed successfully (data items: {count})")
        except ValueError as exc:
            print(f"  ERROR: Expected JSON but failed to parse: {exc}")
            is_blocked = is_blocked or ("<html" in body_lower or "<!doctype" in body_lower)

    if not res.ok or is_blocked:
        snippet = re.sub(r"\s+", " ", body[:400]).strip()
        print(f"  Body snippet: {snippet!r}")
        if is_blocked:
            print(
                f"  >>> BLOCK DETECTED (status={status}, cf-mitigated={cf_mitigated}, markers={matched_markers})"
            )
        return {
            "ok": False,
            "blocked": is_blocked,
            "status": status,
            "markers": matched_markers,
            "cf_mitigated": cf_mitigated,
        }

    return {"ok": True, "blocked": False, "status": status}


def check_ip_block() -> tuple[bool, bool | None]:
    """Probe Letterboxd directly and via config.PROXY to confirm IP blocking and proxy health."""
    print("=" * 60)
    print("1. Letterboxd IP / Cloudflare Block Diagnostic")
    print("=" * 60)

    endpoints = [
        (
            "Autocomplete API",
            letterboxd.AUTOCOMPLETE_URL,
            {"q": "The Matrix", "limit": 5},
            True,
        ),
        (
            "Rating Histogram CSI",
            f"{letterboxd.LETTERBOXD_BASE_URL}/csi/film/the-matrix/rating-histogram/",
            None,
            False,
        ),
        (
            "Film Stats CSI",
            f"{letterboxd.LETTERBOXD_BASE_URL}/csi/film/the-matrix/stats/",
            None,
            False,
        ),
    ]

    direct_probes = [
        _inspect_response(label, url, params=params, expect_json=expect_json, use_proxy=False)
        for label, url, params, expect_json in endpoints
    ]
    direct_blocked = any(p["blocked"] for p in direct_probes)
    direct_ok = all(p["ok"] for p in direct_probes)

    print("\n--- Direct IP Verdict ---")
    if direct_blocked:
        print("CONFIRMED: Letterboxd is blocking or rate-limiting this machine's direct IP.")
    elif not direct_ok:
        print("FAILED: Direct Letterboxd requests failed without an explicit block page (check errors above).")
    else:
        print("OK: Direct requests responded normally; this machine's IP is NOT blocked.")

    has_proxy = bool(getattr(config, "PROXY", None))
    proxy_ok: bool | None = None
    if has_proxy:
        proxy_probes = [
            _inspect_response(label, url, params=params, expect_json=expect_json, use_proxy=True)
            for label, url, params, expect_json in endpoints
        ]
        proxy_blocked = any(p["blocked"] for p in proxy_probes)
        proxy_ok = all(p["ok"] for p in proxy_probes) and not proxy_blocked

        print("\n--- config.PROXY Verdict ---")
        if proxy_blocked:
            print("BLOCKED: config.PROXY is also being blocked or challenged by Letterboxd.")
        elif not proxy_ok:
            print("FAILED: config.PROXY requests failed (check errors above).")
        else:
            print("OK: config.PROXY bypassed any IP block and returned valid Letterboxd responses.")
    else:
        print("\n--- config.PROXY Verdict ---")
        print("SKIPPED: config.PROXY is not configured.")

    return (not direct_blocked and direct_ok), proxy_ok


def test_movie(query: str) -> bool:
    """Test searching, fetching details, and formatting a Letterboxd movie lookup."""
    print(f"\n--- Testing movie lookup: {query!r} ---")

    try:
        parts = query.split()
        if len(parts) > 1:
            search_title, year = letterboxd.extract_year(query)
            year_from_query = year is not None
        else:
            search_title, year = query.strip(), None
            year_from_query = False

        print(f"  Parsed query -> title={search_title!r}, year={year}")

        use_proxy = bool(getattr(config, "PROXY", None))

        film = letterboxd._search_letterboxd(
            search_title, year=year, year_from_query=year_from_query
        )
        if not film or not film.get("slug"):
            print("  ERROR: _search_letterboxd returned no film.")
            _inspect_response(
                f"Debug autocomplete for {search_title!r}",
                letterboxd.AUTOCOMPLETE_URL,
                params={"q": search_title, "limit": 5},
                expect_json=True,
                use_proxy=use_proxy,
            )
            return False

        print(
            f"  Matched film -> name={film.get('name')!r}, "
            f"releaseYear={film.get('releaseYear')}, slug={film.get('slug')!r}"
        )

        details = letterboxd._fetch_film_details(film["slug"])
        if details is None:
            print(f"  ERROR: _fetch_film_details({film['slug']!r}) returned None.")
            _inspect_response(
                f"Debug histogram for {film['slug']!r}",
                f"{letterboxd.LETTERBOXD_BASE_URL}/csi/film/{film['slug']}/rating-histogram/",
                use_proxy=use_proxy,
            )
            return False

        print(f"  Fetched details -> {details}")
        if details.get("avg_rating") is None:
            print("  WARNING: avg_rating is None; inspecting histogram response for soft block/HTML change:")
            _inspect_response(
                f"Debug histogram for {film['slug']!r}",
                f"{letterboxd.LETTERBOXD_BASE_URL}/csi/film/{film['slug']}/rating-histogram/",
                use_proxy=use_proxy,
            )

        bot = DummyBot()
        message = {
            "command": {"botCommandParams": query, "channel": "testchan"},
            "tags": {"display-name": "Viewer"},
            "source": {"nick": "viewer"},
        }
        letterboxd.reply_with_letterboxd(bot, message)

        if not bot.sent_messages:
            print("  ERROR: reply_with_letterboxd did not send any message.")
            return False

        reply = bot.sent_messages[-1][1]
        print(f"  Bot reply: {reply}")
        return (
            reply.startswith("Letterboxd rating for ")
            and " - " in reply
            and "No average rating available." not in reply
        )

    except Exception as exc:
        print(f"  ERROR: Unexpected exception: {type(exc).__name__}: {exc}")
        traceback.print_exc()
        return False


def main() -> None:
    direct_ok, proxy_ok = check_ip_block()

    print("\n" + "=" * 60)
    print("2. Live Movie Lookup Tests")
    print("=" * 60)

    queries = [
        "May 2002",
        "The Matrix 1999",
        "1917",
        "Wonder Woman 1984",
    ]
    results = {q: test_movie(q) for q in queries}

    print("\n" + "=" * 60)
    print("Summary")
    print("=" * 60)
    print(f"Direct IP Check: {'PASS' if direct_ok else 'FAIL / BLOCKED'}")
    if proxy_ok is None:
        print("config.PROXY Check: SKIPPED (not configured)")
    else:
        print(f"config.PROXY Check: {'PASS' if proxy_ok else 'FAIL / BLOCKED'}")
    for q, passed in results.items():
        print(f"  {q!r}: {'PASS' if passed else 'FAIL'}")


if __name__ == "__main__":
    main()

