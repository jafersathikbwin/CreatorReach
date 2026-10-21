"""YouTube lead sourcing: geo-rotating API search, contact extraction, scoring, scraper fallback."""

from __future__ import annotations

import json
import re
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

try:  # google client is only needed for live API calls
    from googleapiclient.discovery import build
    from googleapiclient.errors import HttpError
except ImportError:  # pragma: no cover - lets pure helpers be imported without the SDK
    build = None  # type: ignore[assignment]

    class HttpError(Exception):  # type: ignore[no-redef]
        """Placeholder when google-api-python-client is not installed."""


from src.config import get_settings
from src.database import (
    TARGET_REGION_CODES,
    calculate_lead_score,
    insert_lead,
    known_channel_ids,
    mark_search_completed,
    priority_for_score,
    save_search_paused,
    upsert_pitch,
)
from src.llm_pipeline import generate_pitches_bulk

EMAIL_REGEX = re.compile(r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}", re.IGNORECASE)
LINKEDIN_REGEX = re.compile(
    r"(?:https?://)?(?:www\.)?linkedin\.com/(?:in|company|pub)/[A-Za-z0-9_\-/%+.]+", re.IGNORECASE
)
INSTAGRAM_REGEX = re.compile(r"(?:https?://)?(?:www\.)?instagram\.com/[A-Za-z0-9_.]+/?", re.IGNORECASE)
TWITTER_REGEX = re.compile(
    r"(?:https?://)?(?:www\.)?(?:twitter\.com|x\.com)/[A-Za-z0-9_]+/?", re.IGNORECASE
)

# Things that look like emails but are not usable contacts
_BAD_EMAIL_SUFFIXES = (
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".css", ".js", ".ico", ".mp4",
)
_BAD_EMAIL_DOMAINS = {"example.com", "sentry.io", "wixpress.com", "domain.com", "email.com"}
_BAD_EMAIL_LOCALS = ("noreply", "no-reply", "donotreply", "do-not-reply", "mailer-daemon")

QUOTA_EXCEEDED = "QUOTA_EXCEEDED"
DEFAULT_MIN_SUBS = 5_000
DEFAULT_MAX_SUBS = 500_000
GEO_REGION_CODES = TARGET_REGION_CODES
MAX_SEARCH_PAGES = 40  # hard stop so one search can never burn the whole daily quota


class QuotaExceededError(Exception):
    """Raised when the official API quota is exhausted and the scraper fallback also fails."""

    def __init__(
        self,
        message: str = "Quota exceeded - resume tomorrow",
        leads: Optional[List[Dict[str, Any]]] = None,
        next_page_token: Optional[str] = None,
    ) -> None:
        super().__init__(message)
        self.code = QUOTA_EXCEEDED
        self.leads = leads or []
        self.next_page_token = next_page_token


# --------------------------------------------------------------------------- #
# Contact extraction
# --------------------------------------------------------------------------- #
def _deobfuscate(text: str) -> str:
    text = re.sub(r"\s*[\[\(]\s*at\s*[\]\)]\s*", "@", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*[\[\(]\s*dot\s*[\]\)]\s*", ".", text, flags=re.IGNORECASE)
    return text


def _email_ok(email: str) -> bool:
    lowered = email.lower()
    local, _, domain = lowered.partition("@")
    if lowered.endswith(_BAD_EMAIL_SUFFIXES):
        return False
    if domain in _BAD_EMAIL_DOMAINS:
        return False
    if any(local.startswith(bad) for bad in _BAD_EMAIL_LOCALS):
        return False
    return True


def extract_email(text: str) -> Optional[str]:
    """First usable email in the text (skips image filenames, noreply and placeholder domains)."""
    if not text:
        return None
    for match in EMAIL_REGEX.finditer(_deobfuscate(text)):
        candidate = match.group(0).strip(".").lower()
        if _email_ok(candidate):
            return candidate
    return None


def _normalize_url(url: str) -> str:
    url = (url or "").strip()
    if not url:
        return ""
    if url.startswith("//"):
        url = "https:" + url
    if not re.match(r"^https?://", url, re.IGNORECASE):
        url = "https://" + url
    return url.rstrip("/")


def extract_contacts(text: str, extra_links: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """Contact hierarchy: email, LinkedIn, Instagram, Twitter/X."""
    blob = text or ""
    if extra_links:
        blob = "\n".join([blob] + [f"{k}\n{v}" for k, v in extra_links.items()])

    email = extract_email(blob) or ""
    linkedin = instagram = twitter = ""
    if m := LINKEDIN_REGEX.search(blob):
        linkedin = _normalize_url(m.group(0))
    if m := INSTAGRAM_REGEX.search(blob):
        instagram = _normalize_url(m.group(0))
    if m := TWITTER_REGEX.search(blob):
        twitter = _normalize_url(m.group(0))

    if extra_links:
        for key, value in extra_links.items():
            combined = f"{key} {value}".lower()
            url = _normalize_url(value)
            if not linkedin and "linkedin" in combined:
                linkedin = url
            if not instagram and "instagram" in combined:
                instagram = url
            if not twitter and ("twitter" in combined or "x.com" in combined):
                twitter = url

    return {"email": email, "linkedin": linkedin, "instagram": instagram, "twitter": twitter}


def has_contact(contacts: Dict[str, str]) -> bool:
    return any((contacts.get(k) or "").strip() for k in ("email", "linkedin", "instagram", "twitter"))


# Whole-word matching: "store" must not match "restore", "shop" must not match "workshop".
MONETIZATION_REGEX = re.compile(
    r"\b(?:buy|shop|store|merch|merchandise|courses?|consulting|consultancy|"
    r"business\s+(?:inquir(?:y|ies)|enquir(?:y|ies))|sponsor(?:s|ed|ship|ships)?|"
    r"patreon|gumroad)\b",
    re.IGNORECASE,
)


def detect_monetization(
    description: str,
    extra_links: Optional[Dict[str, str]] = None,
    contacts: Optional[Dict[str, str]] = None,
) -> int:
    """Return 1 when the description/links show commercial intent."""
    parts = [description or ""]
    if extra_links:
        for k, v in extra_links.items():
            parts.extend([str(k), str(v)])
    if contacts:
        parts.extend(str(v) for v in contacts.values())
    # Split URLs on punctuation so "store.example.com" counts but "shopify.com" does not
    blob = re.sub(r"[/._\-]", " ", " ".join(parts))
    return 1 if MONETIZATION_REGEX.search(blob) else 0


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _is_quota_error(error: Exception) -> bool:
    resp = getattr(error, "resp", None)
    if resp is None:
        return False
    status = int(getattr(resp, "status", 0) or 0)
    if status not in (403, 429):
        return False
    try:
        raw = error.content  # type: ignore[attr-defined]
        content = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
    except Exception:  # noqa: BLE001
        content = str(error)
    lowered = content.lower()
    return status == 429 or any(
        token in lowered for token in ("quota", "exceeded", "daily limit", "ratelimitexceeded", "rate limit")
    )


def _get_youtube():
    if build is None:
        raise RuntimeError("google-api-python-client is not installed. Run: pip install -r requirements.txt")
    key = get_settings().youtube_api_key
    if not key:
        raise ValueError("YOUTUBE_API_KEY is not configured. Add it in Settings.")
    return build("youtube", "v3", developerKey=key, cache_discovery=False)


def _parse_int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _extract_country(channel: Dict[str, Any]) -> str:
    branding = (channel.get("brandingSettings") or {}).get("channel") or {}
    country = branding.get("country") or channel.get("snippet", {}).get("country") or ""
    return str(country).strip().upper()


def _build_lead(
    *,
    channel_id: str,
    channel_name: str,
    subscriber_count: int,
    avg_views: int,
    description: str,
    contacts: Dict[str, str],
    country: str = "",
    region_hint: str = "",
    total_views: int = 0,
    extra_links: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    monetized = detect_monetization(description, extra_links=extra_links, contacts=contacts)
    score = calculate_lead_score(
        subscriber_count=subscriber_count,
        total_views=total_views,
        avg_views=avg_views,
        country=country,
        has_monetization=monetized,
        region_hint=region_hint,
        has_email=bool(contacts.get("email")),
    )
    return {
        "channel_id": channel_id,
        "channel_name": channel_name or "Unknown",
        "subscriber_count": int(subscriber_count or 0),
        "avg_views": int(avg_views or 0),
        "total_views": int(total_views or 0),
        "email": contacts.get("email") or "",
        "linkedin": contacts.get("linkedin") or "",
        "instagram": contacts.get("instagram") or "",
        "twitter": contacts.get("twitter") or "",
        "country": (country or "").upper(),
        "region_hint": (region_hint or "").upper(),
        "lead_score": score,
        "priority": priority_for_score(score),
        "has_monetization": monetized,
        "description": description or "",
        "pitch_draft": "",
        "email_status": "pending",
        "stage": "new",
    }


def _finalize_batch(leads: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Generate pitches (emailable leads only, in parallel), persist them, return best-first."""
    if not leads:
        return []
    needs_pitch = [
        lead for lead in leads if (lead.get("email") or "").strip() and not (lead.get("pitch_draft") or "").strip()
    ]
    for channel_id, payload in generate_pitches_bulk(needs_pitch).items():
        lead = next(item for item in leads if item["channel_id"] == channel_id)
        lead["pitch_draft"] = payload["pitch"]
        lead["_pitch_fallback"] = bool(payload["fallback"])
        lead["_pitch_error"] = payload["error"]
        upsert_pitch(channel_id, payload["pitch"])
    return sorted(leads, key=lambda x: int(x.get("lead_score") or 0), reverse=True)


# --------------------------------------------------------------------------- #
# Geo / region handling
# --------------------------------------------------------------------------- #
COUNTRY_NAME_TO_CODE: Dict[str, str] = {
    "United States": "US",
    "United Kingdom": "GB",
    "Canada": "CA",
    "Australia": "AU",
    "Ireland": "IE",
    "New Zealand": "NZ",
    "India": "IN",
    "Germany": "DE",
    "Singapore": "SG",
    "France": "FR",
    "Netherlands": "NL",
    "Sweden": "SE",
    "United Arab Emirates": "AE",
    "South Africa": "ZA",
    "Philippines": "PH",
    "Brazil": "BR",
}


def map_geo_to_region_codes(geo_values: Optional[List[str]]) -> List[str]:
    """Map UI country names or raw ISO codes to YouTube regionCode values."""
    codes: List[str] = []
    for value in geo_values or []:
        raw = str(value or "").strip()
        if not raw:
            continue
        if raw in COUNTRY_NAME_TO_CODE:
            cc = COUNTRY_NAME_TO_CODE[raw]
        elif len(raw) == 2 and raw.isalpha():
            cc = raw.upper()
        else:
            cc = next((c for n, c in COUNTRY_NAME_TO_CODE.items() if n.lower() == raw.lower()), "")
        if cc and cc not in codes:
            codes.append(cc)
    return codes


def _normalize_regions(region_codes: Optional[List[str]]) -> List[str]:
    return map_geo_to_region_codes(region_codes) or list(GEO_REGION_CODES)


def _decode_state(raw: Optional[str], regions: List[str]) -> Dict[str, Any]:
    """Resume state: {'tokens': {region: pageToken}, 'exhausted': [region, ...]}."""
    state: Dict[str, Any] = {"tokens": {}, "exhausted": []}
    raw = (raw or "").strip()
    if not raw:
        return state
    if raw.startswith("{"):
        try:
            data = json.loads(raw)
            state["tokens"] = {k: v for k, v in (data.get("tokens") or {}).items() if isinstance(v, str) and v}
            state["exhausted"] = [r for r in (data.get("exhausted") or []) if isinstance(r, str)]
            return state
        except (ValueError, AttributeError):
            return state
    state["tokens"] = {regions[0]: raw}  # legacy single-token format
    return state


def _encode_state(tokens: Dict[str, str], exhausted: Set[str]) -> Optional[str]:
    if not tokens and not exhausted:
        return None
    return json.dumps({"tokens": tokens, "exhausted": sorted(exhausted)})


# --------------------------------------------------------------------------- #
# Official API
# --------------------------------------------------------------------------- #
def _fetch_via_official_api(
    query: str,
    min_subs: int,
    max_subs: int,
    max_results: int,
    page_token: Optional[str],
    start_page: int,
    progress_callback: Optional[Callable[[float, str], None]],
    region_codes: Optional[List[str]] = None,
) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    youtube = _get_youtube()
    regions = _normalize_regions(region_codes)
    state = _decode_state(page_token, regions)
    tokens: Dict[str, str] = dict(state["tokens"])
    exhausted: Set[str] = set(state["exhausted"]) & set(regions)

    known = known_channel_ids()
    found: List[Dict[str, Any]] = []
    seen: Set[str] = set()
    scanned = skipped_known = pages = 0
    turn = 0
    target = max(1, max_results)
    snapshot = _encode_state(tokens, exhausted)

    def report(pct: float, msg: str) -> None:
        if progress_callback:
            progress_callback(min(pct, 1.0), msg)

    report(0.02, f"Official API · markets {', '.join(regions)}")

    try:
        while len(found) < target and pages < MAX_SEARCH_PAGES:
            active = [r for r in regions if r not in exhausted]
            if not active:
                break
            region = active[turn % len(active)]  # round-robin across selected markets
            turn += 1
            pages += 1
            snapshot = _encode_state(tokens, exhausted)  # state *before* this request
            current_token = tokens.get(region)

            request: Dict[str, Any] = {
                "part": "snippet",
                "type": "channel",
                "q": query,
                "maxResults": 50,
                "regionCode": region,
                "relevanceLanguage": "en",
            }
            if current_token:
                request["pageToken"] = current_token

            response = youtube.search().list(**request).execute()
            next_token = response.get("nextPageToken")
            items = response.get("items", [])

            ids: List[str] = []
            for item in items:
                cid = (item.get("snippet") or {}).get("channelId") or (item.get("id") or {}).get("channelId")
                if cid and cid not in seen:
                    ids.append(cid)

            channels: List[Dict[str, Any]] = []
            if ids:
                channels = (
                    youtube.channels()
                    .list(part="snippet,statistics,brandingSettings", id=",".join(ids), maxResults=50)
                    .execute()
                    .get("items", [])
                )

            stopped_midpage = False
            for position, channel in enumerate(channels):
                scanned += 1
                cid = channel.get("id") or ""
                if not cid or cid in seen:
                    continue
                seen.add(cid)
                if cid in known:
                    skipped_known += 1
                    continue
                stats = channel.get("statistics", {})
                snippet = channel.get("snippet", {})
                subs = _parse_int(stats.get("subscriberCount"))
                if subs < min_subs or subs > max_subs:
                    continue
                description = snippet.get("description") or ""
                contacts = extract_contacts(description)
                if not has_contact(contacts):
                    continue

                view_count = _parse_int(stats.get("viewCount"))
                video_count = max(_parse_int(stats.get("videoCount")), 1)
                lead = _build_lead(
                    channel_id=cid,
                    channel_name=snippet.get("title") or "Unknown",
                    subscriber_count=subs,
                    avg_views=view_count // video_count,
                    description=description,
                    contacts=contacts,
                    country=_extract_country(channel),
                    region_hint=region,
                    total_views=view_count,
                )
                insert_lead(lead)
                found.append(lead)
                report(
                    0.05 + 0.85 * (len(found) / target),
                    f"{len(found)}/{target} leads · market {region} · scanned {scanned} · already saved {skipped_known}",
                )
                if len(found) >= target:
                    # Only a "mid-page" stop if unread channels remain on this page.
                    stopped_midpage = position < len(channels) - 1
                    break

            if stopped_midpage:
                # Keep this page's token so the remaining channels on it are not skipped on resume.
                if current_token:
                    tokens[region] = current_token
                else:
                    tokens.pop(region, None)  # first page: resume restarts it; known leads are skipped
                break
            if next_token:
                tokens[region] = next_token
            else:
                tokens.pop(region, None)
                exhausted.add(region)
            if len(found) >= target:
                break
    except HttpError as exc:
        if _is_quota_error(exc):
            exc.resume_token = snapshot  # type: ignore[attr-defined]
            exc.resume_page = start_page + pages  # type: ignore[attr-defined]
            exc.partial_leads = list(found)  # type: ignore[attr-defined]
        raise

    report(0.92, f"Writing pitches for {len(found)} lead(s)…")
    ranked = _finalize_batch(found)
    report(1.0, f"Done - {len(ranked)} new lead(s), {skipped_known} already in your database.")
    if set(regions) <= exhausted:
        return ranked, None  # every market fully paged: nothing left to resume
    remaining = {r: t for r, t in tokens.items() if r not in exhausted}
    return ranked, _encode_state(remaining, exhausted)


# --------------------------------------------------------------------------- #
# Scraper fallback
# --------------------------------------------------------------------------- #
def _fetch_via_ytscrape(
    query: str,
    min_subs: int,
    max_subs: int,
    max_results: int,
    regions: List[str],
    progress_callback: Optional[Callable[[float, str], None]],
) -> List[Dict[str, Any]]:
    """Quota-free InnerTube fallback (optional dependency, unofficial, may break)."""
    try:
        from ytscrape import SearchFilter, YouTube
    except ImportError as exc:
        raise RuntimeError(
            "Scraper fallback needs the optional 'ytscrape' package: pip install -r requirements-optional.txt"
        ) from exc

    known = known_channel_ids()
    found: List[Dict[str, Any]] = []
    scanned = 0
    search_cap = max(max_results * 8, 40)
    region = regions[0] if regions else "US"

    def report(pct: float, msg: str) -> None:
        if progress_callback:
            progress_callback(min(pct, 1.0), msg)

    report(0.05, f"Scraper fallback active · region {region}")

    with YouTube(language="en", region=region) as yt:
        for channel in yt.search(query, filter=SearchFilter.CHANNELS, max_results=search_cap):
            if len(found) >= max_results:
                break
            scanned += 1
            channel_id = getattr(channel, "channel_id", None) or ""
            if not channel_id or channel_id in known:
                continue  # skip channels we already saved
            try:
                details = yt.channel(channel_id)
            except Exception:  # noqa: BLE001
                continue

            subs = _parse_int(getattr(details, "subscribers", None))
            if subs < min_subs or subs > max_subs:
                continue
            description = getattr(details, "description", None) or ""
            links = getattr(details, "links", None) or {}
            if not isinstance(links, dict):
                links = {}
            contacts = extract_contacts(description, extra_links=links)
            if not has_contact(contacts):
                continue

            view_count = _parse_int(getattr(details, "view_count", None))
            video_count = max(_parse_int(getattr(details, "video_count", None)), 1)
            lead = _build_lead(
                channel_id=channel_id,
                channel_name=getattr(details, "title", None) or getattr(channel, "title", None) or "Unknown",
                subscriber_count=subs,
                avg_views=view_count // video_count if view_count else 0,
                description=description,
                contacts=contacts,
                country=str(getattr(details, "country", None) or "").strip().upper(),
                region_hint=region,
                total_views=view_count,
                extra_links=links,
            )
            insert_lead(lead)
            found.append(lead)
            report(
                0.1 + 0.75 * (len(found) / max(1, max_results)),
                f"Scraper · {len(found)} contactable · scanned {scanned}",
            )

    report(0.9, f"Writing pitches for {len(found)} lead(s)…")
    return _finalize_batch(found)


# --------------------------------------------------------------------------- #
# Public entry point
# --------------------------------------------------------------------------- #
def fetch_leads(
    query: str,
    min_subs: int = DEFAULT_MIN_SUBS,
    max_subs: int = DEFAULT_MAX_SUBS,
    max_results: int = 50,
    page_token: Optional[str] = None,
    start_page: int = 1,
    region_codes: Optional[List[str]] = None,
    progress_callback: Optional[Callable[[float, str], None]] = None,
) -> Tuple[List[Dict[str, Any]], Optional[str], bool]:
    """
    Search YouTube for contactable channels, score them and write pitches.

    Returns (new_leads, resume_state, used_fallback). Channels already in the database
    are skipped, so every run only returns genuinely new leads.
    """
    min_subs = max(int(min_subs), 0)
    max_subs = max(int(max_subs), min_subs)
    regions = _normalize_regions(region_codes)

    def report(pct: float, msg: str) -> None:
        if progress_callback:
            progress_callback(min(pct, 1.0), msg)

    try:
        leads, next_state = _fetch_via_official_api(
            query=query,
            min_subs=min_subs,
            max_subs=max_subs,
            max_results=max_results,
            page_token=page_token,
            start_page=start_page,
            progress_callback=progress_callback,
            region_codes=regions,
        )
        mark_search_completed(query=query)
        return leads, next_state, False

    except HttpError as exc:
        if not _is_quota_error(exc):
            raise

        resume_state = getattr(exc, "resume_token", page_token)
        resume_page = getattr(exc, "resume_page", start_page)
        partial = list(getattr(exc, "partial_leads", []) or [])

        save_search_paused(
            query=query,
            next_page_token=resume_state,
            page_number=max(1, int(resume_page or 1)),
            min_subs=min_subs,
            max_subs=max_subs,
            regions=regions,
        )
        report(0.2, "Quota exceeded - switching to scraper fallback…")

        finalized_partial = _finalize_batch(partial) if partial else []
        try:
            remaining = max(max_results - len(finalized_partial), 0)
            scraped = (
                _fetch_via_ytscrape(query, min_subs, max_subs, remaining, regions, progress_callback)
                if remaining
                else []
            )
            merged: Dict[str, Dict[str, Any]] = {lead["channel_id"]: lead for lead in finalized_partial}
            merged.update({lead["channel_id"]: lead for lead in scraped})
            ordered = sorted(merged.values(), key=lambda x: int(x.get("lead_score") or 0), reverse=True)
            return ordered, resume_state, True
        except Exception as scrape_exc:  # noqa: BLE001
            raise QuotaExceededError(
                f"Quota exceeded - resume tomorrow. Scraper fallback unavailable: {scrape_exc}",
                leads=finalized_partial,
                next_page_token=resume_state,
            ) from scrape_exc
