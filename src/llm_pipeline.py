"""Pitch generation: Groq with multi-key / multi-model failover and an honest template fallback."""

from __future__ import annotations

import re
from collections import Counter
from typing import List

from src.config import get_settings

STOPWORDS = {
    "about", "after", "also", "been", "being", "between", "channel", "check", "click",
    "collab", "collaboration", "contact", "content", "creator", "daily", "email", "every",
    "follow", "from", "have", "here", "https", "into", "just", "like", "link", "make",
    "more", "official", "please", "subscribe", "their", "there", "these", "this", "that",
    "video", "videos", "watch", "website", "welcome", "what", "when", "where", "with",
    "would", "your", "yours", "youtube", "business", "free", "best", "new", "get",
    "http", "www", "com", "org", "net", "mail", "gmail", "outlook", "hello", "thanks",
    "inquiries", "inquiry", "enquiries", "business", "instagram", "twitter", "facebook",
}

NICHE_SEEDS = {
    "fitness", "health", "workout", "nutrition", "tech", "saas", "software", "startup",
    "marketing", "agency", "finance", "fintech", "crypto", "web3", "reviews", "gaming",
    "education", "coaching", "realestate", "ecommerce", "brand", "growth", "b2b",
    "podcast", "ai", "devtools", "productivity", "design", "travel", "beauty",
}


def extract_niche_keywords(channel_description: str, limit: int = 3) -> List[str]:
    """Pull up to `limit` niche keywords from a channel description."""
    text = (channel_description or "").lower()
    text = re.sub(r"https?://\S+|www\.\S+|[\w.+-]+@[\w.-]+", " ", text)
    tokens = re.findall(r"[a-z][a-z0-9+]{2,}", text)

    counts: Counter[str] = Counter()
    for tok in tokens:
        if tok in STOPWORDS or tok.isdigit():
            continue
        counts[tok] += 3 if tok in NICHE_SEEDS else 1

    ranked = [w for w, _ in counts.most_common(12)]
    keywords: List[str] = []
    for word in ranked:
        if word in NICHE_SEEDS and word not in keywords:
            keywords.append(word)
        if len(keywords) >= limit:
            break
    if len(keywords) < 2:
        for word in ranked:
            if word not in keywords:
                keywords.append(word)
            if len(keywords) >= limit:
                break
    return keywords[:limit]


def template_pitch(channel_name: str, channel_description: str) -> str:
    """Fallback 3-sentence email. Makes no claims about the recipient we cannot back up."""
    s = get_settings()
    kws = extract_niche_keywords(channel_description, limit=2)
    name = (channel_name or "your channel").strip()
    if len(kws) >= 2:
        topic = f"{kws[0]} and {kws[1]}"
    elif kws:
        topic = kws[0]
    else:
        topic = ""
    opener = (
        f"I came across {name} while researching channels in the {topic} space."
        if topic
        else f"I came across {name} while researching creators in your niche."
    )
    return (
        f"{opener} "
        f"{s.brand_name} is {s.brand_description}, and I think it could be a good fit for a channel like yours. "
        "If it's useful, I'd be glad to share a short walkthrough - would you be open to a quick reply or call?"
    )
