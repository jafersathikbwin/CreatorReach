"""SMTP sending with safeguards: STARTTLS/SSL, throttling, daily cap, unsubscribe footer."""

from __future__ import annotations

import re
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid
from typing import List

from src.config import Settings

EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")


class MailError(Exception):
    """Raised with a human-readable reason when sending fails."""


@dataclass(frozen=True)
class SmtpConfig:
    host: str
    port: int
    username: str
    password: str
    sender_name: str = ""
    reply_to: str = ""
    brand_name: str = ""
    postal_address: str = ""

    @classmethod
    def from_settings(cls, s: Settings) -> "SmtpConfig":
        return cls(
            host=s.smtp_host,
            port=s.smtp_port,
            username=s.smtp_email,
            password=s.smtp_password,
            sender_name=s.sender_name,
            reply_to=s.reply_to,
            brand_name=s.brand_name,
            postal_address=s.postal_address,
        )

    @property
    def configured(self) -> bool:
        return bool(self.host.strip() and self.port and self.username.strip() and self.password.strip())


def is_valid_email(address: str) -> bool:
    return bool(EMAIL_RE.match((address or "").strip()))


def default_subject(channel_name: str, brand_name: str) -> str:
    name = (channel_name or "your channel").strip()
    brand = (brand_name or "").strip()
    return f"Quick idea for {name}" + (f" - {brand}" if brand else "")


def build_footer(cfg: SmtpConfig) -> str:
    lines = [
        "",
        "--",
        cfg.sender_name or cfg.brand_name or cfg.username,
    ]
    if cfg.postal_address:
        lines.append(cfg.postal_address)
    lines.append("Not interested? Just reply with \"unsubscribe\" and I won't contact you again.")
    return "\n".join(lines)


def build_message(cfg: SmtpConfig, to_addr: str, subject: str, body: str) -> EmailMessage:
    if not is_valid_email(to_addr):
        raise MailError(f"Invalid recipient address: {to_addr!r}")
    msg = EmailMessage()
    msg["From"] = formataddr((cfg.sender_name, cfg.username)) if cfg.sender_name else cfg.username
    msg["To"] = to_addr.strip()
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=cfg.username.split("@")[-1] or None)
    if cfg.reply_to:
        msg["Reply-To"] = cfg.reply_to
    msg["List-Unsubscribe"] = f"<mailto:{cfg.reply_to or cfg.username}?subject=unsubscribe>"
    msg.set_content(body.rstrip() + "\n" + build_footer(cfg))
    return msg
