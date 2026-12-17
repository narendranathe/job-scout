"""Message delivery for the digest and the alarms.

* Reuses the senders in ``alerts/notifier.py`` (``_send_discord_message``,
  ``_send_telegram``) by import; nothing here talks HTTP itself.
* Splits text to the channel limits (Discord 2000, Telegram 4096) on line
  boundaries.
* Retries each message (default 3 attempts, exponential backoff through an
  injectable ``sleep``), records every outcome in ``scheduler_deliveries`` and
  NEVER raises: a delivery problem must not crash a sweep.  Only the exception
  class name is recorded or logged (exception text can contain the webhook URL).
* ``dry_run`` prints to ``out`` instead of sending and records nothing.

``notifier._send_discord_message`` returns ``None`` and swallows every error, so
it cannot say whether Discord accepted the message.  ``_send_discord`` below
wraps the call with a spy on ``requests.post`` to read the HTTP status, which
keeps the "mark digested only after successful delivery" rule honest.
"""

from __future__ import annotations

import logging
import sqlite3
import sys
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Optional, Sequence, TextIO
from unittest import mock

from direct.scheduler import state

log = logging.getLogger(__name__)

DISCORD_LIMIT = 2000
TELEGRAM_LIMIT = 4096
_PART_PREFIX_RESERVE = 10  # room for "[12/12] "


# --------------------------------------------------------------------------- #
# Formatting per channel
# --------------------------------------------------------------------------- #

_TELEGRAM_SPECIAL = ("\\", "_", "*", "`", "[")


def escape_telegram(text: str) -> str:
    """Escape Telegram *legacy Markdown* control characters (the notifier uses parse_mode=Markdown)."""
    for ch in _TELEGRAM_SPECIAL:
        text = text.replace(ch, "\\" + ch)
    return text


class Fmt:
    """Tiny per-channel text formatter: ``b`` bold, ``t`` plain text, ``url`` link."""

    flavor = "discord"

    def b(self, text: str) -> str:
        return f"**{text}**"

    def t(self, text: str) -> str:
        return text

    def url(self, url: str) -> str:
        return f"<{url}>"  # angle brackets stop Discord from unfurling a preview per role


class TelegramFmt(Fmt):
    flavor = "telegram"

    def b(self, text: str) -> str:
        return f"*{escape_telegram(text)}*"

    def t(self, text: str) -> str:
        return escape_telegram(text)

    def url(self, url: str) -> str:
        return escape_telegram(url)


FORMATTERS: dict[str, Fmt] = {"discord": Fmt(), "telegram": TelegramFmt()}


def formatter(flavor: str) -> Fmt:
    return FORMATTERS.get(flavor, FORMATTERS["discord"])


# --------------------------------------------------------------------------- #
# Splitting
# --------------------------------------------------------------------------- #


def split_message(text: str, limit: int) -> list[str]:
    """Split ``text`` into chunks of at most ``limit`` characters.

    Splits on blank lines first, then single lines, then (only for a pathological
    line longer than the limit) hard-cuts.  When more than one chunk results each
    gets a ``[i/n] `` prefix, and the limit already accounts for it.
    """
    text = text.strip("\n")
    if not text.strip():
        return []
    if len(text) <= limit:
        return [text]
    room = max(limit - _PART_PREFIX_RESERVE, 16)
    pieces: list[str] = []
    for block in text.split("\n\n"):
        if len(block) <= room:
            pieces.append(block)
            continue
        for line in block.split("\n"):
            while len(line) > room:
                pieces.append(line[:room])
                line = line[room:]
            pieces.append(line)
    # re-pack greedily; a piece boundary inside a block is joined with "\n", between blocks "\n\n"
    chunks: list[str] = []
    current = ""
    for piece in pieces:
        if not current:
            current = piece
        elif len(current) + 2 + len(piece) <= room:
            current += "\n\n" + piece
        else:
            chunks.append(current)
            current = piece
    if current:
        chunks.append(current)
    if len(chunks) == 1:
        return chunks
    n = len(chunks)
    return [f"[{i}/{n}] {chunk}" for i, chunk in enumerate(chunks, start=1)]


# --------------------------------------------------------------------------- #
# Senders
# --------------------------------------------------------------------------- #


@dataclass
class Sender:
    """One delivery channel.  ``send(text) -> bool`` (True = accepted)."""

    name: str
    limit: int
    send: Callable[[str], bool]
    flavor: str = ""

    def __post_init__(self) -> None:
        if not self.flavor:
            self.flavor = self.name


def _send_discord(text: str) -> bool:
    """Discord through ``notifier._send_discord_message``; True only on a 2xx answer."""
    from alerts import notifier  # lazy: pulls in requests

    if not notifier.DISCORD_WEBHOOK:
        return False
    seen: dict[str, Any] = {}
    real_post = notifier.requests.post

    def spy(*args: Any, **kwargs: Any):
        try:
            resp = real_post(*args, **kwargs)
        except Exception as exc:  # the notifier swallows it; remember that it happened
            seen["exc"] = type(exc).__name__
            raise
        seen["status"] = getattr(resp, "status_code", None)
        return resp

    with mock.patch.object(notifier.requests, "post", spy):
        notifier._send_discord_message(text)
    status = seen.get("status")
    return isinstance(status, int) and 200 <= status < 300


def _send_telegram(text: str) -> bool:
    from alerts import notifier

    return bool(notifier._send_telegram(text))


def default_senders() -> list[Sender]:
    """Channels that are configured in the environment (free channels only)."""
    try:
        from alerts import notifier
    except Exception as exc:  # noqa: BLE001 - e.g. requests missing; delivery must not crash
        log.warning("alert senders unavailable: %s", type(exc).__name__)
        return []
    senders: list[Sender] = []
    if notifier.DISCORD_WEBHOOK:
        senders.append(Sender("discord", DISCORD_LIMIT, _send_discord))
    if notifier.TELEGRAM_TOKEN and notifier.TELEGRAM_CHAT_ID:
        senders.append(Sender("telegram", TELEGRAM_LIMIT, _send_telegram))
    return senders


# --------------------------------------------------------------------------- #
# Delivery
# --------------------------------------------------------------------------- #


@dataclass
class ChannelResult:
    channel: str
    ok: bool
    chunks_sent: int = 0
    chunks_total: int = 0
    attempts: int = 0
    error: Optional[str] = None


@dataclass
class DeliveryResult:
    """``ok`` is True when at least one channel received every chunk (or on a dry run)."""

    ok: bool
    dry_run: bool = False
    reason: str = ""
    channels: list[ChannelResult] = field(default_factory=list)

    def summary(self) -> str:
        if self.dry_run:
            return "dry run (nothing sent)"
        if not self.channels:
            return f"not delivered ({self.reason or 'no channels configured'})"
        parts = []
        for c in self.channels:
            parts.append(f"{c.channel}={'ok' if c.ok else 'FAILED'}"
                         f"({c.chunks_sent}/{c.chunks_total}" + (f", {c.error}" if c.error else "") + ")")
        return ("delivered: " if self.ok else "NOT delivered: ") + ", ".join(parts)


def _send_chunk(sender: Sender, chunk: str, retries: int, backoff: float, sleep: Callable[[float], None]) -> tuple[bool, int, Optional[str]]:
    error: Optional[str] = None
    attempts = 0
    for attempt in range(1, max(retries, 1) + 1):
        attempts = attempt
        try:
            if sender.send(chunk):
                return True, attempts, None
            error = "rejected"
        except Exception as exc:  # noqa: BLE001 - never leak exception text (may hold a webhook URL)
            error = type(exc).__name__
        if attempt < retries:
            try:
                sleep(backoff * (2 ** (attempt - 1)))
            except Exception:  # noqa: BLE001
                pass
    return False, attempts, error


def deliver(
    texts: Mapping[str, str],
    senders: Optional[Sequence[Sender]],
    *,
    kind: str,
    conn: Optional[sqlite3.Connection] = None,
    now: Any = None,
    retries: int = 3,
    backoff: float = 2.0,
    sleep: Callable[[float], None] = time.sleep,
    dry_run: bool = False,
    out: Optional[TextIO] = None,
) -> DeliveryResult:
    """Deliver ``texts[flavor]`` to every sender.  Never raises.

    ``texts`` maps a flavor (``discord`` / ``telegram``) to the rendered message;
    a sender whose flavor is missing falls back to the ``discord`` text.
    """
    out = out or sys.stdout
    now = now if now is not None else state.iso(state.to_dt(time.time()))
    try:
        if not any((t or "").strip() for t in texts.values()):
            return DeliveryResult(False, dry_run, "empty message (never sent)")
        if dry_run:
            return _dry_run(texts, senders, kind, out)
        if not senders:
            return DeliveryResult(False, False, "no channels configured")
        result = DeliveryResult(False)
        for sender in senders:
            text = texts.get(sender.flavor) or texts.get("discord") or next(iter(texts.values()))
            chunks = split_message(text, sender.limit)
            res = ChannelResult(sender.name, True, 0, len(chunks))
            for chunk in chunks:
                ok, attempts, error = _send_chunk(sender, chunk, retries, backoff, sleep)
                res.attempts += attempts
                if not ok:
                    res.ok, res.error = False, error
                    break
                res.chunks_sent += 1
            result.channels.append(res)
            state.record_delivery(conn, kind, sender.name, now, ok=res.ok, chunks_sent=res.chunks_sent,
                                  chunks_total=res.chunks_total, attempts=res.attempts, error=res.error)
            if not res.ok:
                log.warning("delivery of %s via %s failed after %d attempt(s): %s", kind, sender.name,
                            res.attempts, res.error)
        result.ok = any(c.ok for c in result.channels)
        return result
    except Exception as exc:  # noqa: BLE001 - belt and braces: the sweep must never crash on delivery
        log.error("delivery crashed (%s); continuing", type(exc).__name__)
        return DeliveryResult(False, dry_run, f"internal error: {type(exc).__name__}")


def _dry_run(texts: Mapping[str, str], senders: Optional[Sequence[Sender]], kind: str, out: TextIO) -> DeliveryResult:
    virtual = list(senders) if senders else [Sender("discord", DISCORD_LIMIT, lambda _t: True),
                                             Sender("telegram", TELEGRAM_LIMIT, lambda _t: True)]
    shown = False
    for sender in virtual:
        text = texts.get(sender.flavor) or texts.get("discord") or next(iter(texts.values()))
        chunks = split_message(text, sender.limit)
        if not shown:
            for i, chunk in enumerate(chunks, start=1):
                print(f"--- dry run: {kind} -> {sender.name} message {i}/{len(chunks)} ({len(chunk)} chars) ---", file=out)
                print(chunk, file=out)
            shown = True
        else:
            print(f"--- dry run: {kind} -> {sender.name}: {len(chunks)} message(s), "
                  f"{sum(len(c) for c in chunks)} chars ---", file=out)
    return DeliveryResult(True, True, "dry run")
