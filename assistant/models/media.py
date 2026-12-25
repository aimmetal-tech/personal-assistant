import base64


def image_block(raw, mime="image/png"):
    return {
        "type": "image",
        "source": {"type": "base64", "media_type": mime, "data": base64.b64encode(raw).decode()},
    }
