"""In-app fetchers for GIF search results and Telegram sticker packs."""

import html
import json
import os
import re
import urllib.parse
import urllib.request

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)
COMBOT_STICKERS_URL = "https://combot.org/stickers"
COMBOT_PACK_JSON_URL = "https://combot.org/stickers/{pack}/json"
GIPHY_SEARCH_URL = "https://giphy.com/search/{query}"
# combot's pseudo "packs" used for category browsing, not real packs.
COMBOT_VIRTUAL_PACK_IDS = {"trending", "top30"}


def _get(url: str, referer: str | None = None) -> str:
    request = urllib.request.Request(url)
    request.add_header("User-Agent", USER_AGENT)
    request.add_header("Accept-Language", "en-US,en;q=0.9")
    if referer:
        request.add_header("Referer", referer)
    with urllib.request.urlopen(request, timeout=15) as response:
        return response.read().decode("utf-8", errors="replace")


def search_gifs(query: str, limit: int = 24) -> list[dict]:
    """Search Giphy in-app by scraping the public search page."""
    query = query.strip()
    if not query:
        return []
    url = GIPHY_SEARCH_URL.format(query=urllib.parse.quote(query))
    page = _get(url)
    pattern = re.compile(
        r'<img[^>]+src="(https://media[^"]+/giphy\.gif)"[^>]*'
        r'(?:alt="([^"]*)")?',
        re.IGNORECASE,
    )
    results: list[dict] = []
    seen: set[str] = set()
    for match in pattern.finditer(page):
        src = html.unescape(match.group(1))
        title = html.unescape(match.group(2) or "").removesuffix(" GIF").strip()
        if src in seen:
            continue
        seen.add(src)
        results.append({"url": src, "title": title or query})
        if len(results) >= limit:
            break
    return results


def _pack_name_from_listing(page: str, pack_id: str) -> str:
    """Best-effort display name for one pack from a combot listing page."""
    match = re.search(
        r'href="/stickers/' + re.escape(pack_id) + r'"[^>]*>(.*?)</a>',
        page,
        re.DOTALL | re.IGNORECASE,
    )
    if match:
        text = html.unescape(re.sub(r"<[^>]+>", " ", match.group(1)))
        text = re.sub(r"\s+", " ", text).strip()
        if text:
            return text[:80]
    return pack_id.replace("_", " ").title()


def _extract_pack_id(query: str) -> str | None:
    """Return a Telegram sticker pack id if the query is a URL or @name."""
    query = query.strip()
    if not query:
        return None
    # t.me/addstickers/<pack> or telegram.me/addstickers/<pack>
    match = re.search(
        r"(?:t\.me|telegram\.me)/addstickers/([A-Za-z0-9_\-]+)", query,
        re.IGNORECASE,
    )
    if match:
        return match.group(1).lower()
    # combot.org/stickers/<pack>
    match = re.search(r"combot\.org/stickers/([A-Za-z0-9_\-]+)", query,
                      re.IGNORECASE)
    if match:
        return match.group(1).lower()
    # Bare @packname
    if query.startswith("@") and re.fullmatch(r"@?[A-Za-z0-9_\-]{2,}", query):
        return query.lstrip("@").lower()
    return None


def sticker_pack_url(pack_id: str) -> str:
    """Return a shareable Telegram URL for a sticker pack id."""
    normalized = pack_id.strip().lower()
    if not normalized:
        raise ValueError("Sticker pack id is required.")
    return f"https://t.me/addstickers/{urllib.parse.quote(normalized, safe='')}"


def list_sticker_packs(query: str = "", limit: int = 40) -> list[dict]:
    """List Telegram sticker packs from the combot catalog, optionally searched."""
    query = query.strip()
    # A pasted URL / @name resolves to that single pack directly.
    direct_id = _extract_pack_id(query)
    if direct_id:
        pack = fetch_sticker_pack(direct_id)
        return [{"id": pack.get("id", direct_id),
                 "name": pack.get("title", direct_id)}]
    url = COMBOT_STICKERS_URL
    if query:
        url = COMBOT_STICKERS_URL + "?q=" + urllib.parse.quote(query)
    page = _get(url)
    packs: list[dict] = []
    seen: set[str] = set()
    for match in re.finditer(r'href="/stickers/([a-z0-9_\-]+)"', page):
        pack_id = match.group(1)
        if pack_id in seen or pack_id in COMBOT_VIRTUAL_PACK_IDS:
            continue
        seen.add(pack_id)
        packs.append({"id": pack_id, "name": _pack_name_from_listing(page, pack_id)})
        if len(packs) >= limit:
            break
    return packs


def fetch_sticker_pack(pack_id: str) -> dict:
    """Fetch one Telegram sticker pack's metadata and sticker images."""
    normalized_id = pack_id.strip().lower()
    if not normalized_id:
        raise ValueError("Sticker pack id is required.")
    bot_token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if bot_token:
        request = urllib.request.Request(
            f"https://api.telegram.org/bot{bot_token}/getStickerSet"
            f"?name={urllib.parse.quote(pack_id, safe='')}",
            headers={"User-Agent": USER_AGENT},
        )
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = json.loads(response.read().decode("utf-8"))
        if not payload.get("ok"):
            raise ValueError(
                payload.get("description") or "Telegram sticker pack not found."
            )
        pack = payload["result"]
        stickers = pack.get("stickers") or []
        images = []
        emojis = []
        for sticker in stickers:
            emojis.append(str(sticker.get("emoji") or ""))
            file_id = str(sticker.get("file_id") or "")
            if not file_id:
                continue
            get_file_request = urllib.request.Request(
                f"https://api.telegram.org/bot{bot_token}/getFile"
                f"?file_id={urllib.parse.quote(file_id, safe='')}",
                headers={"User-Agent": USER_AGENT},
            )
            with urllib.request.urlopen(
                get_file_request, timeout=30
            ) as file_response:
                file_payload = json.loads(
                    file_response.read().decode("utf-8")
                )
            if not file_payload.get("ok"):
                raise ValueError(
                    file_payload.get("description")
                    or f"Telegram could not resolve sticker file {file_id}."
                )
            file_path = file_payload["result"].get("file_path")
            if not file_path:
                raise ValueError(
                    f"Telegram returned no file path for sticker {file_id}."
                )
            images.append(
                f"https://api.telegram.org/file/bot{bot_token}/"
                f"{urllib.parse.quote(file_path, safe='/')}"
            )
        return {
            "id": normalized_id,
            "title": str(pack.get("title") or pack_id),
            "emojis": emojis,
            "images": images,
        }
    encoded_id = urllib.parse.quote(normalized_id, safe="")
    data = json.loads(_get(COMBOT_PACK_JSON_URL.format(pack=encoded_id)))
    packs = data.get("result") or []
    if not packs:
        raise ValueError(f"Sticker pack {normalized_id!r} was not found.")
    pack = packs[0]
    title = str(pack.get("title") or normalized_id).strip()
    emojis = [str(emoji) for emoji in pack.get("stickers") or []]
    page = _get(f"https://combot.org/stickers/{encoded_id}")
    images: list[str] = []
    for match in re.finditer(
        r'https://[^"\s]+?/webp/[^"\s]+?\.webp', page
    ):
        images.append(html.unescape(match.group(0)))
    # De-duplicate while preserving order.
    unique_images: list[str] = []
    seen: set[str] = set()
    for image in images:
        if image not in seen:
            seen.add(image)
            unique_images.append(image)
    return {
        "id": normalized_id,
        "title": title,
        "emojis": emojis,
        "images": unique_images,
    }