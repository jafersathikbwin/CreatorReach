"""YouTube lead sourcing: geo-rotating API search, contact extraction, scoring, scraper fallback."""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Set

try:  # google client is only needed for live API calls
    from googleapiclient.discovery import build
    from googleapiclient.errors import HttpError
except ImportError:  # pragma: no cover - lets pure helpers be imported without the SDK
    build = None  # type: ignore[assignment]

    class HttpError(Exception):  # type: ignore[no-redef]
        """Placeholder when google-api-python-client is not installed."""


from src.config import get_settings
from src.database import TARGET_REGION_CODES, calculate_lead_score, priority_for_score, upsert_pitch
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
