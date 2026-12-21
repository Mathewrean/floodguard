"""Read-only mirror of the WMO-listed Kenya Met public CAP feed."""
from datetime import datetime, timedelta
import re
from xml.etree import ElementTree

import requests
from redis.exceptions import RedisError
from django.core.cache import cache
from django.utils import timezone

FEED_URL = "https://meteo.go.ke/api/cap/rss.xml"
WARNINGS_URL = "https://meteo.go.ke/weather-warnings/"
CACHE_KEY = "kenya-official-cap-v1"
FRESH_FOR = timedelta(minutes=20)
MAX_DOCUMENT = 2 * 1024 * 1024
MAX_RECORDS = 8
NS = {"cap": "urn:oasis:names:tc:emergency:cap:1.2"}
DETAIL_URL = re.compile(r"https://meteo\.go\.ke/api/cap/[a-f0-9-]{36}\.xml")
PUBLIC_URL = re.compile(r"https://meteo\.go\.ke/weather-warnings/[a-zA-Z0-9-]+/?")


def _fetch_xml(url):
    # The caller uses the fixed feed URL or a fullmatch-validated detail URL.
    with requests.get(url, timeout=(3, 7), stream=True, allow_redirects=False) as response:
        if response.status_code != 200:
            raise ValueError("KMD HTTP response was not successful")
        chunks = bytearray()
        for chunk in response.iter_content(chunk_size=8192):
            chunks.extend(chunk)
            if len(chunks) > MAX_DOCUMENT:
                raise ValueError("KMD XML exceeds the size limit")
        xml = chunks.decode("utf-8-sig")
    if re.search(r"<!\s*(DOCTYPE|ENTITY)\b", xml, re.IGNORECASE) or "\x00" in xml:
        raise ValueError("Unsupported XML declaration")
    return ElementTree.fromstring(xml)


def _time(value):
    value = datetime.fromisoformat(value)
    if timezone.is_naive(value):
        raise ValueError("CAP timestamp has no time zone")
    return value


def _message(root, url):
    if root.tag != "{" + NS["cap"] + "}alert":
        raise ValueError("Not a CAP 1.2 alert")
    value = lambda tag: root.findtext("cap:" + tag, "", NS).strip()
    if value("status") != "Actual" or value("scope") != "Public":
        return None
    sender, identifier = value("sender"), value("identifier")
    sent = _time(value("sent"))
    kind = value("msgType")
    if not sender or not identifier or kind not in {"Alert", "Update", "Cancel", "Ack", "Error"}:
        raise ValueError("Incomplete CAP envelope")
    if kind in {"Ack", "Error"}:
        return None
    references = []
    for ref in value("references").split():
        parts = ref.split(",")
        if len(parts) != 3 or not all(parts):
            raise ValueError("Invalid CAP reference")
        references.append((parts[0], parts[1], _time(parts[2])))
    if kind in {"Cancel", "Update"} and not references:
        raise ValueError("CAP update or cancellation has no reference")
    advisories = []
    if kind != "Cancel":
        for info in root.findall("cap:info", NS):
            field = lambda tag: info.findtext("cap:" + tag, "", NS).strip()
            if (field("language") or "en").lower().split("-")[0] != "en":
                continue
            effective = _time(field("effective")) if field("effective") else sent
            expires = _time(field("expires"))
            onset = _time(field("onset")) if field("onset") else None
            if expires <= max(sent, effective) or (onset and onset >= expires):
                raise ValueError("Inconsistent CAP validity")
            headline = field("headline") or field("event")
            if not headline:
                raise ValueError("CAP alert is missing its title")
            areas = list(dict.fromkeys(
                a.text.strip()[:240] for a in info.findall("cap:area/cap:areaDesc", NS)
                if a.text and a.text.strip()
            ))[:12]
            public = field("web")
            advisories.append({
                "headline": headline[:400], "areas": areas, "severity": field("severity")[:40],
                "instruction": field("instruction")[:3000], "sent": sent,
                "effective": effective, "onset": onset, "expires": expires,
                "source_url": public if PUBLIC_URL.fullmatch(public) else url,
            })
    return {"key": (sender, identifier, sent), "sent": sent, "references": references, "advisories": advisories}


def refresh_official_advisories(now=None):
    now = now or timezone.now()
    status = {"checked_at": now, "complete": False, "records": [], "count": 0}
    try:
        feed = _fetch_xml(FEED_URL)
        channel = feed.find("channel") if feed.tag == "rss" else None
        if channel is None:
            raise ValueError("Not the expected KMD feed")
        # Preserve publisher ordering, but don't pretend to have checked everything if capped.
        links = list(dict.fromkeys(
            item.findtext("link", "").strip() for item in channel.findall("item")
        ))
        if len(links) > MAX_RECORDS or any(not DETAIL_URL.fullmatch(url) for url in links):
            raise ValueError("KMD feed contains unverified or too many references")
        messages = [_message(_fetch_xml(url), url) for url in links]
        suppress = {
            ref for msg in messages if msg and msg["sent"] <= now
            for ref in msg["references"]
        }
        status.update(
            complete=True, count=len(links),
            records=[
                item for msg in messages if msg and msg["key"] not in suppress
                for item in msg["advisories"]
            ],
        )
    except (requests.RequestException, ValueError, ElementTree.ParseError):
        pass  # Deliberately fail closed; never replay a possibly superseded bulletin.
    cache.set(CACHE_KEY, status, 3600)
    return official_snapshot(now)


def official_snapshot(now=None):
    now = now or timezone.now()
    try:
        data = cache.get(CACHE_KEY) or {}
    except (OSError, ValueError, RedisError):
        data = {}
    checked = data.get("checked_at")
    current = bool(checked and timedelta() <= now - checked <= FRESH_FOR and data.get("complete"))
    active = [
        row for row in data.get("records", [])
        if current and row["sent"] <= now and row["effective"] <= now < row["expires"]
    ]
    return {
        "state": "current" if current else "unavailable", "checked_at": checked,
        "records_checked": data.get("count", 0), "warnings_url": WARNINGS_URL,
        "advisories": sorted(active, reverse=True, key=lambda row: row["sent"]),
    }
