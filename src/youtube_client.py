"""YouTube lead sourcing: geo-rotating API search, contact extraction, scoring, scraper fallback."""

from __future__ import annotations

import re
from typing import Dict, Optional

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
