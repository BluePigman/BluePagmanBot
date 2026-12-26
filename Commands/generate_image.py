import base64
import mimetypes
import os
import tempfile
import uuid

import config

from Utils.utils import (
    fetch_cmd_data,
    SingleWord,
    DEFAULT_UPLOADER,
    proxy_request,
    upload_file,
    check_cooldown,
    download_bytes,
    is_url,
    log_err,
)

OPENROUTER_IMAGE_MODEL = "meta/muse-image-2"


def openrouter_generate_image(prompt: str, input_images: list[tuple[str, str]] | None = None) -> str:
    input_references = [
        {
            "type": "image_url",
            "image_url": {"url": f"data:{mime_type};base64,{image_b64}"},
        }
        for mime_type, image_b64 in (input_images or [])
    ]
    response = proxy_request(
        "POST",
        "https://openrouter.ai/api/v1/images",
        headers={
            "Authorization": f"Bearer {config.OPENROUTER_KEY}",
            "Content-Type": "application/json",
        },
        json={
            "model": OPENROUTER_IMAGE_MODEL,
            "prompt": prompt,
            "n": 1,
            "response_format": "b64_json",
            **({"input_references": input_references} if input_references else {}),
        },
        timeout=180,
        bypass_proxy=True,
    )
    try:
        payload = response.json()
    except ValueError as error:
        response.raise_for_status()
        raise RuntimeError("OpenRouter returned a non-JSON response.") from error

    if not isinstance(payload, dict):
        response.raise_for_status()
        raise RuntimeError("OpenRouter returned an unexpected response format.")

    api_error = payload.get("error")
    if api_error:
        if isinstance(api_error, dict):
            api_error = api_error.get("message") or api_error.get("code") or api_error
        raise RuntimeError(f"OpenRouter image request failed: {api_error}")

    response.raise_for_status()

    images = payload.get("data")
    if not isinstance(images, list) or not images:
        detail = payload.get("message") or payload.get("detail")
        response_fields = ", ".join(sorted(payload))
        message = f"OpenRouter response did not contain image data (HTTP {response.status_code}"
        if response_fields:
            message += f"; fields: {response_fields}"
        if detail:
            message += f"; detail: {detail}"
        raise RuntimeError(message + ").")

    image = images[0]
    if not isinstance(image, dict):
        raise RuntimeError("OpenRouter returned an invalid image entry.")
    image_b64 = image.get("b64_json")
    if image_b64:
        image_bytes = base64.b64decode(image_b64, validate=True)
    elif image.get("url"):
        downloaded_b64 = download_bytes(image["url"])
        if not downloaded_b64:
            raise ValueError("OpenRouter returned an image URL that could not be downloaded.")
        image_bytes = base64.b64decode(downloaded_b64, validate=True)
    else:
        raise ValueError("OpenRouter response did not contain generated image data.")

    extension = mimetypes.guess_extension(image.get("media_type") or "image/png") or ".png"
    output_dir = os.path.join(tempfile.gettempdir(), "openrouter_generated_images")
    os.makedirs(output_dir, exist_ok=True)
    image_path = os.path.join(output_dir, f"generated_image_{uuid.uuid4().hex}{extension}")
    with open(image_path, "wb") as image_file:
        image_file.write(image_bytes)

    return image_path


def reply_with_generate(self, message):
    arg_types = {
        ('uploader', 'u'): SingleWord
    }
    cmd = fetch_cmd_data(self, message, split_params=True, arg_types=arg_types)

    if not check_cooldown(cmd.state, cmd.nick, cmd.cooldown):
        return

    params = cmd.params
    args = cmd.args
    print(args)

    if not params:
        self.send_privmsg(
            cmd.channel,
            f"{cmd.username}, Please provide a prompt to generate an image, or use image links in the prompt to edit them, model: {OPENROUTER_IMAGE_MODEL}"
        )
        return

    if not getattr(config, "OPENROUTER_KEY", None):
        self.send_privmsg(cmd.channel, f"{cmd.username}, OpenRouter API key has not been set in config.py.")
        return

    try:
        input_images = []
        url_map = {}
        prompt_parts = []

        for param in params:
            if not is_url(param):
                prompt_parts.append(param)
                continue

            res = proxy_request("GET", param)
            if not res.headers.get("Content-Type", "").startswith('image/'):
                prompt_parts.append(param)
                continue

            img_bytes = download_bytes(param)
            if not img_bytes:
                prompt_parts.append(param)
                continue

            mime_type = res.headers["Content-Type"].split(";", 1)[0].strip()
            input_images.append((mime_type, img_bytes))
            url_map[param] = f"(image {len(input_images)})"
            prompt_parts.append(url_map[param])

        prompt = ' '.join(prompt_parts).strip()
        image_path = openrouter_generate_image(prompt, input_images or None)

        upload_service = args.get("uploader", DEFAULT_UPLOADER)
        image_extension = os.path.splitext(image_path)[1].lstrip(".")
        result = upload_file(upload_service, image_path, image_extension, delete_file=True)
        
        if not result["success"]:
            self.send_privmsg(cmd.channel, f"{cmd.username}, {result['message']}")
            return

        prefix = "Edited image: " if input_images else ""
        self.send_privmsg(cmd.channel, f"{cmd.username}, {prefix}{result['message']}")

    except Exception as e:
        self.send_privmsg(cmd.channel, f"{cmd.username}, Unexpected Error occurred; Image generation failed")
        log_err(e)
