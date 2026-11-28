"""telegram: a post's embed page and a channel's t.me/s/ feed."""

import re


_TELEGRAM_POST = re.compile(r"^/(?:s/)?([A-Za-z0-9_]{4,32})/(\d+)/?$")
_TELEGRAM_CHANNEL = re.compile(r"^/([A-Za-z0-9_]{4,32})/?$")
_TELEGRAM_RESERVED = {"share", "addstickers", "joinchat", "proxy", "socks", "login", "addtheme", "setlanguage", "iv"}


def _telegram_embed(parts):
    channel, post = _TELEGRAM_POST.match(parts.path).groups()
    return f"https://t.me/{channel}/{post}?embed=1"


def _telegram_channel(parts):
    m = _TELEGRAM_CHANNEL.match(parts.path)
    return m.group(1) if m and m.group(1).lower() not in _TELEGRAM_RESERVED else None
