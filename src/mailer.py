"""SMTP sending with safeguards: STARTTLS/SSL, throttling, daily cap, unsubscribe footer."""

from __future__ import annotations

import re
import smtplib
import socket
import ssl
import time
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid, parseaddr
from typing import Any, Callable, Dict, List, Optional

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


def _single_line(text: str) -> str:
    """Collapse line breaks and repeated whitespace so a value is safe in a header."""
    return " ".join((text or "").split())


def default_subject(channel_name: str, brand_name: str) -> str:
    name = _single_line(channel_name) or "your channel"
    brand = _single_line(brand_name)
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
    msg["Subject"] = _single_line(subject)
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=cfg.username.split("@")[-1] or None)
    if cfg.reply_to:
        msg["Reply-To"] = cfg.reply_to
    unsubscribe_to = parseaddr(cfg.reply_to)[1] or cfg.username
    msg["List-Unsubscribe"] = f"<mailto:{unsubscribe_to}?subject=unsubscribe>"
    msg.set_content(body.rstrip() + "\n" + build_footer(cfg))
    return msg


def friendly_error(exc: Exception) -> str:
    if isinstance(exc, MailError):
        return str(exc)
    if isinstance(exc, smtplib.SMTPAuthenticationError):
        return "Login failed. Check email/password (Gmail and Outlook need an App Password)."
    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        return "Recipient address was refused by the server."
    if isinstance(exc, smtplib.SMTPSenderRefused):
        return "Sender address was refused by the server."
    if isinstance(exc, smtplib.SMTPDataError):
        return f"Server rejected the message (possible rate limit or spam block): {exc}"
    if isinstance(exc, (smtplib.SMTPConnectError, ConnectionRefusedError)):
        return "Could not connect to the SMTP server. Check host and port."
    if isinstance(exc, socket.gaierror):
        return "SMTP host not found. Check the host name."
    if isinstance(exc, (socket.timeout, TimeoutError)):
        return "Connection to the SMTP server timed out."
    if isinstance(exc, ssl.SSLError):
        return "TLS/SSL error. Try port 587 (STARTTLS) or 465 (SSL)."
    if isinstance(exc, smtplib.SMTPServerDisconnected):
        return "The server closed the connection unexpectedly."
    return f"{type(exc).__name__}: {exc}"


def _connect(cfg: SmtpConfig) -> smtplib.SMTP:
    context = ssl.create_default_context()
    if int(cfg.port) == 465:
        server: smtplib.SMTP = smtplib.SMTP_SSL(cfg.host, int(cfg.port), timeout=30, context=context)
        server.ehlo()
    else:
        server = smtplib.SMTP(cfg.host, int(cfg.port), timeout=30)
        server.ehlo()
        server.starttls(context=context)
        server.ehlo()
    server.login(cfg.username, cfg.password)
    return server


def test_connection(cfg: SmtpConfig) -> None:
    """Open a connection and log in. Raises MailError with a readable reason."""
    if not cfg.configured:
        raise MailError("SMTP settings are incomplete.")
    try:
        server = _connect(cfg)
        server.quit()
    except Exception as exc:  # noqa: BLE001
        raise MailError(friendly_error(exc)) from exc


def send_one(cfg: SmtpConfig, to_addr: str, subject: str, body: str) -> None:
    if not cfg.configured:
        raise MailError("SMTP settings are incomplete.")
    msg = build_message(cfg, to_addr, subject, body)
    try:
        server = _connect(cfg)
        try:
            server.send_message(msg)
        finally:
            try:
                server.quit()
            except Exception:  # noqa: BLE001
                pass
    except MailError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise MailError(friendly_error(exc)) from exc


def send_many(
    cfg: SmtpConfig,
    items: List[Dict[str, Any]],
    delay_seconds: int = 15,
    max_to_send: Optional[int] = None,
    on_progress: Optional[Callable[[int, int, str], None]] = None,
    on_result: Optional[Callable[[Dict[str, Any]], None]] = None,
    sleep: Callable[[float], None] = time.sleep,
) -> List[Dict[str, Any]]:
    """
    Send items one by one with a delay between messages.

    Each item: {"channel_id", "channel_name", "to", "subject", "body"}.
    Returns one result dict per attempted item:
      {"channel_id", "to", "ok": bool, "error": str}
    Items beyond `max_to_send` are skipped (daily cap) and reported as skipped.
    `on_result` fires right after every attempt so callers can persist status immediately
    (an interrupted batch never leaves sent mail unrecorded).
    """
    results: List[Dict[str, Any]] = []
    cap = len(items) if max_to_send is None else max(0, int(max_to_send))
    attempts = 0
    for index, item in enumerate(items):
        base = {"channel_id": item["channel_id"], "to": item["to"], "channel_name": item.get("channel_name", "")}
        if attempts >= cap:
            skipped = {**base, "ok": False, "skipped": True, "error": "Daily send limit reached"}
            results.append(skipped)
            if on_result:
                on_result(skipped)
            continue
        if on_progress:
            on_progress(index, len(items), f"Sending to {item['to']}…")
        try:
            send_one(cfg, item["to"], item["subject"], item["body"])
            outcome = {**base, "ok": True, "skipped": False, "error": ""}
        except MailError as exc:
            outcome = {**base, "ok": False, "skipped": False, "error": str(exc)}
        except Exception as exc:  # noqa: BLE001 - one bad item must not abort the batch
            outcome = {**base, "ok": False, "skipped": False, "error": friendly_error(exc)}
        results.append(outcome)
        if on_result:
            on_result(outcome)
        attempts += 1
        if delay_seconds > 0 and index < len(items) - 1 and attempts < cap:
            sleep(delay_seconds)
    if on_progress:
        on_progress(len(items), len(items), "Done")
    return results
