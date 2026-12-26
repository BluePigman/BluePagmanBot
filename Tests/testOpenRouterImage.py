import base64
import os

import config
from Commands.generate_image import OPENROUTER_IMAGE_MODEL, openrouter_generate_image
from Utils.utils import DEFAULT_UPLOADER, proxy_request, upload_file

EDIT_SOURCE_URL = "https://imagesfuncreat.s-ul.eu/ZCOQflhH"


def _require_openrouter_key() -> None:
    if not getattr(config, "OPENROUTER_KEY", None):
        raise RuntimeError("Set OPENROUTER_KEY in config.py before running this test.")


def _upload_and_print(image_path: str) -> str:
    extension = os.path.splitext(image_path)[1].lstrip(".")
    result = upload_file(DEFAULT_UPLOADER, image_path, extension, delete_file=True)
    if not result["success"]:
        raise RuntimeError(f"Image upload failed: {result['message']}")

    link = result["message"]
    print(f"Generated with {OPENROUTER_IMAGE_MODEL}: {link}")
    return link


def generate_and_upload_image() -> str:
    _require_openrouter_key()
    image_path = openrouter_generate_image("a sea of darkness")
    return _upload_and_print(image_path)


def edit_and_upload_image() -> str:
    _require_openrouter_key()
    response = proxy_request("GET", EDIT_SOURCE_URL)
    response.raise_for_status()

    mime_type = response.headers.get("Content-Type", "").split(";", 1)[0].strip()
    if not mime_type.startswith("image/"):
        raise RuntimeError(f"Edit source URL did not return an image (content type: {mime_type or 'unknown'}).")

    image_b64 = base64.b64encode(response.content).decode("ascii")
    image_path = openrouter_generate_image(
        "Add a dog and cat on a boat to this image.",
        [(mime_type, image_b64)],
    )
    return _upload_and_print(image_path)


if __name__ == "__main__":
    generate_and_upload_image()
    edit_and_upload_image()
