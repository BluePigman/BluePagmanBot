import json
import os
import sys
from urllib.parse import urlparse

import requests

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    from config import DEEPSEEK_KEY
except ImportError:
    DEEPSEEK_KEY = None

BASE_URL = "https://api.deepseek.com"
CHAT_URL = f"{BASE_URL}/chat/completions"
MODEL_NAME = "deepseek-chat"
WEB_TOOL_MODEL_NAME = "deepseek-flash"
WEB_SEARCH_TOOL = {"type": "deepseek_web_search", "name": "deepseek_web_search"}
SEARCH_SITE = "letterboxd.com"
MAX_SOURCES = 1


def _get_api_key(api_key):
    api_key = api_key or DEEPSEEK_KEY or os.environ.get("DEEPSEEK_KEY")
    if not api_key:
        print("No DeepSeek API key found (config.DEEPSEEK_KEY or DEEPSEEK_KEY env var).")
    return api_key


def _headers(api_key):
    return {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }


def _check_error(data):
    # Generation failures can still return HTTP 200 with an error body.
    if isinstance(data, dict) and "error" in data:
        print("API error:", data["error"])
        return True
    return False


def _is_site_url(url, site):
    host = urlparse(url).hostname or ""
    return host == site or host.endswith("." + site)


def _print_sources(sources, site=SEARCH_SITE, max_sources=MAX_SOURCES, seen=None):
    seen = set() if seen is None else seen
    if len(seen) >= max_sources:
        return seen
    for title, url in sources:
        if not url or url in seen:
            continue
        if site and not _is_site_url(url, site):
            continue
        seen.add(url)
        title = " ".join((title or "").split()) or url
        print(f"📝 Source: {title} - {url}", flush=True)
        if len(seen) >= max_sources:
            break
    return seen


def test_prompt(prompt, api_key=None):
    api_key = _get_api_key(api_key)
    if not api_key:
        return None

    print("Prompt:", prompt)
    try:
        response = requests.post(
            CHAT_URL,
            headers=_headers(api_key),
            json={
                "model": MODEL_NAME,
                "messages": [{"role": "user", "content": prompt}],
                "stream": False,
            },
            timeout=60,
        )
        response.raise_for_status()
        data = response.json()
        if _check_error(data):
            return None
        answer = data["choices"][0]["message"]["content"]

        if not answer:
            print("Answer returned as empty.")
            return None

        print("Answer:", answer)
        return answer
    except requests.HTTPError as e:
        print("HTTP error:", e, response.text)
    except Exception as e:
        print(e)
    return None


def test_web_search(
    prompt,
    api_key=None,
    site=None,
    max_sources=MAX_SOURCES,
    system_instruction=None,
):
    """Let the model search the web via server tools."""
    api_key = _get_api_key(api_key)
    if not api_key:
        return None

    messages = [{"role": "user", "content": prompt}]
    if system_instruction:
        messages.insert(
            0,
            {"role": "system", "content": system_instruction},
        )

    print("Prompt:", prompt)
    try:
        with requests.post(
            CHAT_URL,
            headers=_headers(api_key),
            json={
                "model": WEB_TOOL_MODEL_NAME,
                "messages": messages,
                "tools": [WEB_SEARCH_TOOL],
                "stream": True,
            },
            stream=True,
            timeout=120,
        ) as response:
            response.raise_for_status()
            answer_parts = []
            seen_urls = set()
            printing_answer = False
            answer_line_open = False

            for line in response.iter_lines():
                if not line or not line.startswith(b"data: "):
                    continue
                payload = line[len(b"data: "):]
                if payload.strip() == b"[DONE]":
                    break

                data = json.loads(payload)
                if _check_error(data):
                    return None

                delta = data["choices"][0].get("delta") or {}

                # Search results arrive in server_tool_calls; print them immediately.
                for step in delta.get("server_tool_calls") or []:
                    for call in step.get("calls") or []:
                        if call.get("status") != "completed":
                            continue
                        action = call.get("action") or {}
                        sources = []
                        if action.get("type") == "search":
                            for source in call.get("sources") or []:
                                sources.append(
                                    (source.get("title"), source.get("url"))
                                )
                        elif call.get("page"):
                            page = call["page"]
                            sources.append((page.get("title"), page.get("url")))
                        if sources:
                            if answer_line_open:
                                print()
                                answer_line_open = False
                            _print_sources(sources, site, max_sources, seen_urls)

                text = delta.get("content")
                if text:
                    if not printing_answer:
                        print("Answer: ", end="", flush=True)
                        printing_answer = True
                    print(text, end="", flush=True)
                    answer_line_open = not text.endswith("\n")
                    answer_parts.append(text)

            if answer_line_open:
                print()

        answer = "".join(answer_parts)
        if not answer:
            print("Answer returned as empty.")
            return None
        return answer
    except requests.HTTPError as e:
        print("HTTP error:", e, response.text)
    except Exception as e:
        print(e)
    return None


def getRating(name, year=None):
    """Get a film's Letterboxd rating, optionally specifying its release year."""
    film = f"{name} ({year})" if year is not None else name
    prompt = f"Give the Letterboxd rating of {film}."
    system_instruction = (
        f"Only use sources from {SEARCH_SITE}. Add site:{SEARCH_SITE} to your search "
        "queries. Do not format in markdown. Response should be in the format: "
        "Film Name (Year) - X.XX/5."
    )
    return test_web_search(
        prompt,
        site=SEARCH_SITE,
        system_instruction=system_instruction,
    )


if __name__ == "__main__":
    # test_prompt("What is 2 + 2? Answer in one short sentence.")
    getRating("anatomy of a murder")