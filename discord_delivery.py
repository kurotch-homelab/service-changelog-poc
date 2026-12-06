"""Render queued digest and notice blocks for Discord incoming webhooks."""
import json
import os
import re
import urllib.request

from html_source import Problem


def chunks(body):
    """Pack complete lines where possible, counting astral characters conservatively."""
    lines = []
    for block in json.loads(body)["blocks"]:
        if "text" in block:
            lines.extend(block["text"]["text"].splitlines())
        else:
            link = block["elements"][0]["text"].removeprefix("<").removesuffix("|公式リリース>")
            lines.append(f"<{link}>")

    current = ""
    units = 0
    for line in lines:
        size = len(line.encode("utf-16-le")) // 2
        if current and units + 1 + size > 2000:
            yield current
            current, units = "", 0
        if current:
            current += "\n"
            units += 1
        for char in line:
            width = 1 + (ord(char) > 0xffff)
            if units + width > 2000:
                yield current
                current, units = "", 0
            current += char
            units += width
    if current:
        yield current


def post(content, action, request):
    key = "DISCORD_WEBHOOK_URL"
    if action and os.environ.get("DISCORD_ACTION_WEBHOOK_URL"):
        key = "DISCORD_ACTION_WEBHOOK_URL"
    url = os.environ.get(key, "")
    if not re.fullmatch(r"https://discord\.com/api/(?:v[0-9]+/)?webhooks/[0-9]+/[\w-]+", url, re.ASCII):
        raise Problem(f"{key} missing or invalid")
    payload = {"content": content, "allowed_mentions": {"parse": []}}
    data, _ = request(urllib.request.Request(url + "?wait=true", data=json.dumps(payload).encode(),
                                            headers={"Content-Type": "application/json"}))
    try:
        message = json.loads(data)
    except (ValueError, UnicodeError):
        message = None
    if not isinstance(message, dict) or not re.fullmatch(r"[0-9]+", str(message.get("id", ""))):
        raise Problem("unexpected Discord acknowledgement")
