from datetime import datetime, timezone
from pathlib import Path

import curl_cffi
from bs4 import BeautifulSoup
from urllib.parse import urlencode, urlparse, quote_plus
import ipaddress, socket
from typing import Any, Dict, List, Union, Optional
from google import genai
from google.genai import types
from groq import Groq
from dataclasses import dataclass
import config, os, requests, re, base64, time, json, sqlite3, tempfile, traceback, inspect, mimetypes, uuid
from dateutil import parser as date_parse
from curl_cffi import requests as cffi_requests


# --- Error Logging ---

def log_err(e: Exception) -> None:
    """Prints detailed information about an exception to the console, including type, message, args, and traceback."""
    try:
        caller = inspect.stack()[1].function
        print(f"\033[31mError in function: [{caller}]\033[0m")
        print(f"Type: {type(e).__name__}")
        print(f"Message: {e}")
        print(f"Args: {e.args}")
        print("Traceback:")
        traceback.print_tb(e.__traceback__)
    except Exception as ex:
        print("Error while printing exception details:")
        print(f"{type(ex).__name__}: {ex}")


def msg_err(send_func: callable, channel: str, e: Exception) -> None:
    """Sends a simplified error message to a channel."""
    try:
        msg = f"Error occurred: {str(e)}"
        send_func(channel, msg)
    except Exception as ex:
        log_err(ex)


# --- Chat Utilities ---

@dataclass
class CmdData:
    username: str
    channel: str
    params: Any
    args: Dict[str, Any]
    nick: str
    state: Dict
    cooldown: int


class SingleWord(str): pass


def fetch_cmd_data(self, message: dict, split_params: bool = False, arg_types: dict = None) -> CmdData:
    """
    Extracts key fields from a message dict and instance attributes,
    returning them as a CmdData object for structured, type-safe access:
      - nick: str — sender's username
      - username: str — sender's username prefixed with '@'
      - channel: str — channel name
      - params: list|str — full botCommandParams with all arguments removed (split into words if split_params=True)
      - args: dict — parsed arguments in -key value or -flag format according to arg_types
      - state: dict — cooldown state for the message's channel (nick -> timestamp)
      - cooldown: int — cooldown duration from self

    arg_types maps an argument name (or a tuple of aliases) to a type. Parsed values are
    stored under the first alias; arguments that are not present are omitted from args.
    Supported types:
      - bool: flag, `-key` -> True
      - str: `-key some text` -> 'some text' (runs until the next ` -flag`)
      - SingleWord: `-key word` -> 'word'
      - int / float: `-key 5` -> 5 / `-key 1.5` -> 1.5
      - list: `-key a, b, c` -> ['a', 'b', 'c'] (runs until the next ` -flag`, split on ',')
      - (list, delimiter): same as list with a custom delimiter, e.g. (list, '|')
        `-key a | b | c` -> ['a', 'b', 'c']. Items are stripped and blanks dropped,
        so an empty list ([]) is possible and the key is still present in args.
    """
    raw = message['command']['botCommandParams']
    if isinstance(raw, str):
        raw = raw.replace('\u034f', '')
    else:
        raw = ''

    args = {}
    if arg_types:
        remaining = raw
        str_pattern = lambda k: re.compile(rf'(?:^|\s)-{re.escape(k)}\s+((?:(?! -\w).)+)', re.DOTALL)
        type_patterns = {
            bool: lambda k: re.compile(rf'(?:^|\s)-{re.escape(k)}\b'),
            str: str_pattern,
            list: str_pattern,
            SingleWord: lambda k: re.compile(rf'(?:^|\s)-{re.escape(k)}\s+([^\s-]+)'),
            int: lambda k: re.compile(rf'(?:^|\s)-{re.escape(k)}\s+(-?\d+)\b'),
            float: lambda k: re.compile(rf'(?:^|\s)-{re.escape(k)}\s+(-?\d+(?:\.\d+)?)\b')
        }

        for key, typ in arg_types.items():
            base, delim = typ if isinstance(typ, tuple) else (typ, ',')
            aliases = [key] if isinstance(key, str) else key
            for alias in aliases:
                pattern = type_patterns[base](alias)
                match = pattern.search(remaining)
                if not match:
                    continue
                try:
                    if base is bool:
                        val = True
                    elif base is list:
                        val = [s.strip() for s in match.group(1).split(delim) if s.strip()]
                    else:
                        val = base(match.group(1).strip())
                    args[aliases[0]] = val
                    remaining = pattern.sub(' ', remaining, count=1)
                    break
                except (ValueError, TypeError):
                    continue

        raw = ' '.join(remaining.split())

    params = raw.split() if split_params else raw

    channel = message['command']['channel']

    return CmdData(
        nick=message['source']['nick'],
        username=f"@{message['tags']['display-name']}",
        channel=channel,
        params=params,
        args=args,
        state=self.state.setdefault(channel, {}),
        cooldown=self.cooldown,
    )


def check_cooldown(state: Dict[str, float], nick: str, cooldown: float) -> bool:
    """
    Returns True if the user is not in cooldown and updates their timestamp.
    Returns False if still in cooldown.
    """
    if nick not in state:
        allowed = True
    else:
        allowed = (time.time() - state[nick]) > cooldown

    if allowed:
        state[nick] = time.time()
        return True

    return False


def clean_str(text: str, remove: list[str] = None) -> str:
    """
    Normalize whitespace and optionally remove specified characters.
    """
    if remove:
        text = text.translate(str.maketrans('', '', ''.join(remove)))
    return re.sub(r'\s+', ' ', text).strip()


def encode_str(input_text):
    return quote_plus(input_text)


CHUNK_SIZE = 495


def chunk_str(text: str, chunk_size: int = CHUNK_SIZE) -> list[str]:
    """
    Split text into chunks of words where each chunk's total length (including spaces) 
    does not exceed chunk_size. If adding a word would exceed the limit, start a new chunk.
    """
    words = text.split()
    chunks = []
    current = []

    for word in words:
        if sum(len(w) for w in current) + len(current) + len(word) > chunk_size:
            chunks.append(' '.join(current))
            current = [word]
        else:
            current.append(word)

    if current:
        chunks.append(' '.join(current))

    return chunks


def send_chunks(send_func: callable, channel, text: str, chunk_size: int = CHUNK_SIZE, delay: float = 1.2) -> None:
    """
    Send text in chunks of size chunk_size to channel, delay is in seconds.
    """
    chunks = chunk_str(text, chunk_size)
    for idx, chunk in enumerate(chunks):
        send_func(channel, chunk)
        if idx < len(chunks):
            time.sleep(delay)


# --- File Utilities ---

class GenericStorage:
    """
    GenericStorage manages a JSON-backed dictionary stored in a file.

    A subfolder named 'generic_storage' is created inside the system temp directory.
    All storage files are placed inside this folder.
    This isolates storage and allows bulk deletion via delete_all().

    __init__(filename, initial_data=None):
        Initializes storage with the given filename inside the storage folder.
        If initial_data (a dict) is provided, it overwrites the file.
        If the file exists and no initial_data is provided, existing data is preserved.

    _read():
        Reads and returns the entire dictionary from the file.
        Returns an empty dict if file doesn't exist or contains invalid JSON.

    _write(data):
        Writes the given dictionary to the file as JSON.

    set(key, value):
        Adds or updates the value for the given key.
        Overwrites the key if it already exists.

    get(key, default=None):
        Returns the value associated with the key.
        If key not found and default is provided, sets key to default and returns it.

    get_all():
        Returns the entire stored dictionary.

    delete(key):
        Removes the key and its value if the key exists.
        Does nothing if the key does not exist.

    delete_all():
        Deletes the entire 'generic_storage' folder and all contained files.

    has(key):
        Returns True if the key exists in storage, else False.

    keys():
        Returns a list of all keys currently stored.

    values():
        Returns a list of all values currently stored.

    items():
        Returns a list of (key, value) tuples currently stored.

    is_empty():
        Returns True if storage is empty (no keys), else False.
    """

    def __init__(self, filename, initial_data=None):
        self.folder = os.path.join(tempfile.gettempdir(), "generic_storage")
        os.makedirs(self.folder, exist_ok=True)
        self.path = os.path.join(self.folder, filename)
        if initial_data is not None:
            self._write(initial_data)

    def _read(self):
        if os.path.exists(self.path):
            try:
                with open(self.path, "r") as f:
                    return json.load(f)
            except json.JSONDecodeError:
                return {}
        return {}

    def _write(self, data):
        try:
            with open(self.path, "w", encoding="utf-8") as f:
                json.dump(data, f)
        except TypeError as e:
            log_err(e)

    def set(self, key, value):
        data = self._read()
        data[key] = value
        self._write(data)

    def get(self, key, default=None):
        data = self._read()
        if key not in data and default is not None:
            data[key] = default
            self._write(data)
        return data.get(key, default)

    def get_all(self):
        return self._read()

    def delete(self, key):
        data = self._read()
        if key in data:
            del data[key]
            self._write(data)

    def delete_all(self):
        if os.path.exists(self.folder):
            for f in os.listdir(self.folder):
                os.remove(os.path.join(self.folder, f))
            os.rmdir(self.folder)

    def has(self, key):
        return key in self._read()

    def keys(self):
        return list(self._read().keys())

    def values(self):
        return list(self._read().values())

    def items(self):
        return list(self._read().items())

    def is_empty(self):
        return not bool(self._read())


DEFAULT_UPLOADER = "s-ul.eu"

UPLOAD_SERVICES = {
    "kappa.lol": {
        "url": "https://kappa.lol/api/upload",
        "headers": {},
        "field": "file",
        "get_link": lambda r: r.json().get("link", None),
    },
    "nuuls.com": {
        "url": "https://i.nuuls.com/v1/uploads",
        "headers": {},
        "field": "file",
        "get_link": lambda r: r.text.strip()
    },
    "imgur.com": {
        "url": "https://api.imgur.com/3/image",
        "headers": {"Authorization": "Client-ID c898c0bb848ca39"},
        "field": "image",
        "get_link": lambda r: r.json()["data"].get("link", None),
    },
    "s-ul.eu": {
        "url": f"https://s-ul.eu/api/v1/upload?wizard=true&key={config.sul_key}",
        "headers": {},
        "field": "file",
        "get_link": lambda r: r.json().get("url", None),
    }
}


def upload_file(service: str, filepath: str, ext: str, delete_file: bool = False, timeout: int = 60) -> dict:
    """
    Uploads a file to the specified upload service (e.g., 'kappa', 'nuuls', 'imgur').
    If the specified service fails, tries all other available services.

    Returns:
        dict: {success: bool, message: str, data: dict}
    """
    service = service or DEFAULT_UPLOADER

    if service not in UPLOAD_SERVICES:
        msg = f"Upload error: Unknown uploader '{service}'"
        print(msg)
        return {"success": False, "message": msg}

    services_to_try = []
    services_to_try.append(service)

    for srv in UPLOAD_SERVICES:
        if srv not in services_to_try:
            services_to_try.append(srv)

    mime_map = {
        "mp4": "video/mp4", "mov": "video/mp4", "webm": "video/webm",
        "jpg": "image/jpeg", "jpeg": "image/jpeg", "gif": "image/gif", "png": "image/png",
    }

    content_type = mime_map.get(ext.lower(), "application/octet-stream")
    filename = f"upload.{ext}"

    for current_service in services_to_try:
        uploader = UPLOAD_SERVICES[current_service]
        print(f"Uploading {filename} as {content_type} to {current_service} from {filepath}...")

        try:
            with open(filepath, "rb") as f:
                files = {uploader["field"]: (filename, f, content_type)}
                res = proxy_request("POST", uploader["url"], files=files, headers=uploader["headers"], timeout=timeout)

            res.raise_for_status()

            if 'text/html' in res.headers.get('Content-Type', ''):
                print(f"Unexpected HTML response from {current_service}")
                continue

            link = uploader["get_link"](res)
            
            try:
                response_data = res.json()
            except Exception:
                response_data = res.text

            if link:
                if current_service == "imgur.com" and "i.imgur.com" in link:
                    imgur_id = link.split('/')[-1]
                    link = f"https://imgur.artemislena.eu/{imgur_id}"

                if delete_file:
                    os.remove(filepath)
                print(f"Upload successful to {current_service}: {link}")
                return {"success": True, "message": link, "data": response_data}
            else:
                print(f"Failed to extract link from {current_service} response")
                continue

        except FileNotFoundError:
            msg = f"Upload error: File not found."
            print(msg)
            return {"success": False, "message": msg, "data": None}

        except Exception as e:
            print(f"Upload to {current_service} failed: {str(e)}")
            log_err(e)
            continue

    return {"success": False, "message": f"All upload services failed.", "data": None}


def download_bytes(file_url: str) -> str | None:
    """Download data from the given URL and return it base64-encoded as a string, or None on failure."""
    try:
        res = proxy_request("GET", file_url)
        res.raise_for_status()
        print(f"Downloaded {len(res.content)} bytes")
        base64_bytes = base64.b64encode(res.content).decode('ascii')

        return base64_bytes

    except Exception as e:
        log_err(e)
        return None


# --- Proxy HTTP Requests ---

HEADERS = {'User-agent': 'BluePagmanBot'}
TIMEOUT = 10

proxy = getattr(config, 'PROXY', None)


def proxy_rotator(proxy: list[str] | str, domain: str) -> str:
    """
    Cycles proxies from a list on repeated calls with the same domain.
    If proxy is not a list, returns it as-is.
    """
    if not isinstance(proxy, list):
        return proxy

    storage = GenericStorage(".proxy_data")
    data = storage.get("proxy_data", {"domain": "", "idx": 0})

    if data["domain"] == domain:
        data["idx"] = (data["idx"] + 1) % len(proxy)
        print("🔄 CYCLING PROXY:", proxy[data["idx"]])
    else:
        data["domain"] = domain

    storage.set("proxy_data", data)

    return proxy[data["idx"]]


def proxy_request(method: str, url: str, headers=None, timeout=TIMEOUT, bypass_proxy=False, session=None,
                  **kwargs) -> requests.Response:
    """
    Perform HTTP request with given method through proxy if configured.
    Supports additional requests parameters via kwargs.
    Optionally accepts a requests.Session object for persistent sessions.
    """
    if headers is None:
        headers = HEADERS.copy()
    else:
        headers = headers.copy()

    target_url = url
    if proxy and not bypass_proxy:
        domain = urlparse(url).netloc
        target_url = proxy_rotator(proxy, domain)
        qs = urlencode(kwargs.get("params", {}), doseq=True)
        headers["url"] = f"{url}?{qs}" if qs else url
        kwargs.pop("params", None)

    requester = session or requests
    res = requester.request(method, target_url, headers=headers, timeout=(timeout, timeout), **kwargs)

    return res


def resolve_redirect_url(url: str, timeout: int = 5) -> str | None:
    """
    Resolves a redirect URL to its final destination URL.
    """
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return None

    ip = ipaddress.ip_address(socket.gethostbyname(parsed.hostname))
    if not ip.is_global:
        return None

    try:
        res = proxy_request("HEAD", url, timeout=timeout, allow_redirects=True, bypass_proxy=True)
        return res.url

    except Exception:
        try:
            res = proxy_request("GET", url, timeout=timeout, allow_redirects=True, stream=True, bypass_proxy=True)
            res.close()
            return res.url
    
        except Exception as e:
            log_err(e)
            return None


def parse_str(data: str, kind: str) -> Any:
    """
    Parse the input string as either JSON or HTML.
    """
    if kind == "json":
        return json.loads(data)

    if kind == "html":
        return BeautifulSoup(data, "lxml")

    raise ValueError("kind must be 'json' or 'html'")


def is_url(url):
    """
    Validates a URL with or without http(s) scheme by checking its structure and ensuring
    the top-level domain (TLD) is in the official IANA TLD list, cached locally in 'Data/TLDs.txt'.

    Pattern groups:
    1. One or more subdomains (e.g., 'www.', 'api.')
    2. Top-level domain (TLD) (e.g., 'com', 'org')
    """
    tld_file = Path(__file__).resolve().parent / ".." / "Data" / "TLDs.txt"
    tld_file = tld_file.resolve()

    if os.path.exists(tld_file):
        with open(tld_file, "r") as f:
            lines = f.read().splitlines()
    else:
        res = proxy_request("GET", "https://data.iana.org/TLD/tlds-alpha-by-domain.txt")
        if res.status_code != 200:
            raise RuntimeError(f"Failed to fetch TLD list, status code: {res.status_code}")
        lines = res.text.splitlines()
        os.makedirs(os.path.dirname(tld_file), exist_ok=True)
        with open(tld_file, "w") as f:
            f.write(res.text)

    tlds = {line.lower() for line in lines if line and not line.startswith('#')}
    if not tlds:
        raise RuntimeError("Empty TLD list fetched from IANA")

    unsafe_chars = set(' "\'<>{}|\\^[]`')
    if any(c in url for c in unsafe_chars):
        print(f"URL contains unsafe characters: {url}")
        return False

    pattern = (
        r'^(?:https?://)?'
        r'([a-z0-9-]+\.)+'
        r'([a-z]{2,})'
        r'(?::\d+)?'
        r'(?:/[^\s]*)?$'
    )
    match = re.match(pattern, url, re.IGNORECASE)
    if not match:
        return False

    tld = match.group(2).lower()
    return tld in tlds


# --- LLM Generation Utilities ---

def gemini_generate(
    request: str | dict | list | types.Part | types.Content,
    model_name: str = "gemini-flash-lite-latest",
    gen_config: dict | types.GenerateContentConfig | None = None,
    search_grounding: bool = False,
    response_schema: dict | None = None,
    thinking_level: str | None = None,
    return_sources: bool = False,
) -> str | tuple[str | None, list[str]] | None:
    """
    Generate content using the google-genai SDK.
    Supports search grounding, structured outputs, thinking, and multimodal inputs.
    Args:
        request: str, dict (with 'prompt', 'grounded', 'grounding_text'), list of parts/strings,
            Part, or Content object.
        model_name: The Gemini model to use.
        gen_config: Optional dict or GenerateContentConfig merged into content generation.
            Example: {"max_output_tokens": 400, "system_instruction": "Keep responses short."}
        search_grounding: If True, enables the Google Search grounding tool.
        response_schema: Optional JSON schema dict for structured output
            (sets response_mime_type to application/json).
        thinking_level: Optional thinking level (e.g. "low", "high") to enable thinking.
        return_sources: If True, also return the raw list of grounding source URLs.
    Returns:
        str | None, or (str | None, list[str]) if return_sources is True.
    """
    client = genai.Client(api_key=config.GOOGLE_API_KEY)
    try:
        if isinstance(request, types.Content):
            contents = [request]
        elif isinstance(request, types.Part):
            contents = [types.Content(role="user", parts=[request])]
        elif isinstance(request, list):
            if all(isinstance(item, types.Content) for item in request):
                contents = request
            else:
                parts = [
                    types.Part.from_text(text=item) if isinstance(item, str) else item
                    for item in request
                ]
                contents = [types.Content(role="user", parts=parts)]
        elif isinstance(request, str):
            contents = [
                types.Content(
                    role="user",
                    parts=[types.Part.from_text(text=request)],
                ),
            ]
        elif isinstance(request, dict):
            prompt = request.get("prompt", "")
            grounded = request.get("grounded", False)
            grounding_text = request.get("grounding_text", None)
            if grounded and grounding_text:
                if isinstance(grounding_text, list):
                    grounding_text = "\n\n".join(grounding_text)
                full_prompt = f"{prompt}\n\n{grounding_text}"
            else:
                full_prompt = prompt

            contents = [
                types.Content(
                    role="user",
                    parts=[types.Part.from_text(text=full_prompt)],
                ),
            ]
        else:
            contents = [
                types.Content(
                    role="user",
                    parts=[types.Part.from_text(text=str(request))],
                ),
            ]

        if isinstance(gen_config, types.GenerateContentConfig):
            generate_config = gen_config
        else:
            config_kwargs = dict(gen_config or {})

            tools = list(config_kwargs.pop("tools", []))
            if search_grounding:
                tools.append(types.Tool(googleSearch=types.GoogleSearch()))
            if tools:
                config_kwargs["tools"] = tools

            if response_schema is not None:
                config_kwargs["response_mime_type"] = "application/json"
                config_kwargs["response_json_schema"] = response_schema

            if thinking_level is not None:
                config_kwargs["thinking_config"] = types.ThinkingConfig(thinking_level=thinking_level)

            generate_config = types.GenerateContentConfig(**config_kwargs)

        response = client.models.generate_content(
            model=model_name,
            contents=contents,
            config=generate_config,
        )

        if not return_sources:
            return response.text

        sources = []
        try:
            candidates = response.candidates or []
            grounding_metadata = candidates[0].grounding_metadata if candidates else None
            chunks = grounding_metadata.grounding_chunks if grounding_metadata else None
            for chunk in (chunks or []):
                uri = getattr(getattr(chunk, "web", None), "uri", None)
                if uri and uri not in sources:
                    sources.append(uri)
        except Exception as e:
            log_err(e)

        return response.text, sources

    except Exception as e:
        log_err(e)
        return (None, []) if return_sources else None


GEMINI_IMAGE_MODEL = "gemini-3.1-flash-lite-image"


def gemini_generate_image(prompt: str, input_images_b64: list[str] | None = None,
                          image_model: str = GEMINI_IMAGE_MODEL) -> tuple[str | None, bool]:
    """
    Generate an image from a text prompt and optional input images using Gemini model.
    Returns a tuple: (result, is_image)
    - result: file path of the saved image OR text response (if generation failed but text was returned) OR None
    - is_image: True if result is a file path, False otherwise
    """
    client = genai.Client(api_key=config.GOOGLE_API_KEY)

    contents_parts = []
    if input_images_b64:
        for image_b64 in input_images_b64:
            contents_parts.append(
                types.Part.from_bytes(
                    mime_type="image/png",
                    data=base64.b64decode(image_b64),
                )
            )
    contents_parts.append(types.Part.from_text(text=prompt))

    contents = [
        types.Content(
            role="user",
            parts=contents_parts,
        )
    ]

    generate_config = types.GenerateContentConfig(
        response_modalities=["image", "text"],
        response_mime_type="text/plain",
        system_instruction=[types.Part.from_text(text="Text output should be a maximum of 100 words."),],
    )

    try:
        text_accumulator = []
        for chunk in client.models.generate_content_stream(
                model=image_model,
                contents=contents,
                config=generate_config,
        ):
            c = chunk.candidates
            if not c or not c[0].content or not c[0].content.parts:
                continue
            
            # Check for image data
            for part in c[0].content.parts:
                inline_data = part.inline_data
                if inline_data and inline_data.data:
                    data_buffer = base64.b64decode(inline_data.data) if inline_data.data.startswith(
                        b'iVBORw') else inline_data.data
                    file_extension = mimetypes.guess_extension(inline_data.mime_type) or ".png"
                    dir_path = os.path.join(tempfile.gettempdir(), "gemini_generated_images")
                    os.makedirs(dir_path, exist_ok=True)
                    file_name = os.path.join(dir_path, f"generated_image_{uuid.uuid4().hex}{file_extension}")
                    with open(file_name, "wb") as f:
                        f.write(data_buffer)

                    return file_name, True

            # Check for text
            if chunk.text:
                print(chunk.text, end="", flush=True)
                text_accumulator.append(chunk.text)

        # If we get here, no image was generated
        full_text = "".join(text_accumulator).strip()
        if full_text:
            return full_text, False
        
        return None, False

    except Exception as e:
        log_err(e)
        return None, False

def decisions_generate(
    input_text: str,
    questions: dict,
    model_name: str = "gemini-decision-2",
) -> dict | None:
    """
    Query the Gemini Decisions API (single forward pass, no generated text).
    Requires google-genai >= 3.2.0.
    Args:
        input_text: The text the questions are asked about.
        questions: Dict of question_id -> question definition, e.g.
            {
                "yn": {"type": "noul", "instructions": "..."},
                "pick": {"type": "choice", "instructions": "...", "criteria": {"key": "description"}},
                "rate": {"type": "score", "instructions": "...", "criteria": ["Low", "Medium", "High"]},
            }
        model_name: The Decisions model to use.
    Returns:
        The answers mapping keyed by question id (each answer exposes noul / choice /
        probabilities / score / confidence depending on type), or None on failure.
    """
    try:
        client = genai.Client(
            api_key=config.GOOGLE_API_KEY,
            http_options={"api_version": "v1beta"},
        )
        if not hasattr(client, "decisions"):
            raise RuntimeError(
                "Installed google-genai SDK has no Decisions API support. "
                "Run: pip install -U google-genai"
            )
        result = client.decisions.create(
            model=model_name,
            input=input_text,
            questions=questions,
        )
        return result.answers
    except Exception as e:
        log_err(e)
        return None


def groq_generate(request: dict, client_opts: dict | None = None) -> str | None:
    """
    Generate content using the client with customizable parameters and optional grounding.
    Accepts request as dict with keys:
    {
        "prompt": str,
        "model": str,
        "temperature": float,
        "max_tokens": int,
        "top_p": float,
        "stream": bool,
        "stop": list or None,
        "system_message": str,
        "grounded": bool,
        "grounding_text": str or list[str]
    }
    client_opts (dict): Optional Groq client settings:
    {
        "base_url": str | URL | None,
        "timeout": float | Timeout | None,
        "max_retries": int,
        "default_headers": Mapping[str, str] | None,
        "default_query": Mapping[str, object] | None,
        "http_client": Client | None,
        "_strict_response_validation": bool
    }
    Returns generated text.
    """
    client_opts = client_opts or {}
    client = Groq(api_key=config.GROQ_API_KEY, **client_opts)

    try:
        prompt = request.get("prompt", "")
        grounded = request.get("grounded", False)
        grounding_text = request.get("grounding_text", None)

        if grounded and grounding_text:
            if isinstance(grounding_text, list):
                grounding_text = "\n\n".join(grounding_text)
            prompt = f"{prompt}\n\n{grounding_text}"

        model = request.get("model")
        temperature = request.get("temperature")
        max_tokens = request.get("max_tokens")
        top_p = request.get("top_p")
        stream = request.get("stream")
        stop = request.get("stop")
        system_message = request.get("system_message")

        response_text = client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": system_message},
                {"role": "user", "content": prompt},
            ],
            temperature=temperature,
            max_completion_tokens=max_tokens,
            top_p=top_p,
            stream=stream,
            stop=stop,
        ).choices[0].message.content

        return response_text

    except Exception as e:
        log_err(e)
        return None


def format_time_ago(created_at: str) -> str:
    """
    Format a datetime string into a human-readable 'time ago' format.
    Handles timezone-aware and naive datetime objects.

    Args:
        created_at_str: The ISO-formatted datetime string.
    Returns:
        str: A formatted string like "(posted 5h 10m ago)" or an empty string on error.
    """
    if not created_at:
        return ""

    try:
        created_at = date_parse.parse(created_at)
        now = datetime.now(timezone.utc)

        if created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=timezone.utc)

        delta = now - created_at
        if delta.total_seconds() < 0:
            return "(posted in the future?)"

        days = delta.days
        hours, remainder = divmod(delta.seconds, 3600)
        minutes, _ = divmod(remainder, 60)

        parts = []
        if days > 0:
            parts.append(f"{days}d")
        if hours > 0:
            parts.append(f"{hours}h")
        if days == 0 and minutes > 0:
            parts.append(f"{minutes}m")

        if not parts:
            return "(posted just now)"

        return f"(posted {' '.join(parts)} ago)"

    except (date_parse.ParserError, TypeError, ValueError) as e:
        log_err(e)
        return ""


def impersonated_request(method: cffi_requests.HttpMethod, url: str,
                         impersonate: cffi_requests.BrowserTypeLiteral = "chrome",
                         timeout: int = 30, **kwargs) -> \
        Optional[cffi_requests.Response]:
    """
    Performs an HTTP request using curl_cffi with browser TLS/HTTP2 impersonation.

    This impersonates a real browser's TLS (JA3/JA4), HTTP/2 fingerprint, and
    default headers (e.g., "chrome"), which helps avoid passive fingerprint-based
    blocks that reject standard Python HTTP clients. It does not execute
    JavaScript and will not solve interactive CAPTCHA or JS challenges.

    Note: ``stream=True`` is not supported because the underlying Session closes
    before the Response is returned.

    Args:
        method (HttpMethod): The HTTP method (e.g., 'GET', 'POST').
        url (str): The full URL to request.
        impersonate (BrowserTypeLiteral): Browser profile to impersonate.
            Defaults to "chrome" (latest supported Chrome profile).
            Other examples: "firefox", "safari", "edge".
        timeout (int): The request timeout in seconds. Defaults to 30.
        **kwargs: Additional keyword arguments passed directly to
            ``Session.request`` (e.g., headers, params, json, data).

    Returns:
        Optional[cffi_requests.Response]: The curl_cffi Response object on success,
            or None if a CurlError or other exception occurs.
    """
    try:
        with cffi_requests.Session() as s:
            res = s.request(
                method=method,
                url=url,
                impersonate=impersonate,
                timeout=timeout,
                **kwargs
            )
        return res

    except curl_cffi.curl.CurlError as e:
        print(f"A curl-cffi specific error occurred for URL: {url}")
        log_err(e)
        return None

    except Exception as e:
        print(f"An unexpected error occurred during the impersonated request to {url}")
        log_err(e)
        return None
