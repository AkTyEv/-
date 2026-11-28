"""xRocket Pay webhook endpoint (aiohttp).

Signature (docs: /api/pay/webhooks/signature):
  headers Signature (hex), Signature-Version (v1), Signature-Timestamp (unix ms)
  Signature = hex(HMAC_SHA256(webhook_secret, "{Signature-Timestamp}.{raw_body}"))
Replay protection: reject |now - timestamp| > 5 min, and de-duplicate deliveries on the envelope `id`.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
from typing import Awaitable, Callable

from aiohttp import web
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from config import Settings
from database.models import Payment, WebhookEvent

from .processing import Outcome, apply_invoice_state
from .xrocket import parse_invoice

log = logging.getLogger(__name__)
TOLERANCE_MS = 5 * 60 * 1000
MAX_BODY = 256 * 1024


class SignatureError(Exception):
    pass


def sign(secret: str, timestamp: str, raw_body: bytes) -> str:
    return hmac.new(secret.encode(), timestamp.encode() + b"." + raw_body, hashlib.sha256).hexdigest()


def verify_signature(secret: str, headers, raw_body: bytes, now_ms: int | None = None) -> None:
    signature = headers.get("Signature")
    version = headers.get("Signature-Version")
    timestamp = headers.get("Signature-Timestamp")
    if not (signature and version and timestamp):
        raise SignatureError("missing signature headers")
    if version != "v1":
        raise SignatureError("unsupported signature version")
    if not timestamp.isdigit():
        raise SignatureError("bad timestamp")
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    if abs(now_ms - int(timestamp)) > TOLERANCE_MS:
        raise SignatureError("stale webhook")
    if not secret:
        raise SignatureError("webhook secret not configured")
    expected = sign(secret, timestamp, raw_body)
    if not hmac.compare_digest(expected, signature.strip().lower()):
        raise SignatureError("invalid signature")


OutcomeHandler = Callable[[Outcome], Awaitable[None]]


async def process_event(sessionmaker: async_sessionmaker[AsyncSession], settings: Settings, event: dict,
                        on_outcome: OutcomeHandler | None) -> str:
    event_id = str(event.get("id") or "")
    if not event_id:
        return "ignored:no-id"
    if event.get("type") != "invoice":
        return "ignored:type"
    data = event.get("data") or {}
    async with sessionmaker() as session:
        try:
            async with session.begin_nested():
                session.add(WebhookEvent(provider="xrocket", event_id=event_id[:128],
                                         event_type=str(data.get("event", ""))[:64]))
                await session.flush()
        except IntegrityError:
            return "duplicate"
        if data.get("event") != "invoice_status_changed":
            # payment_status_changed is informational; the invoice status drives fulfilment
            await session.commit()
            return "ignored:event"
        state = parse_invoice(data.get("invoice"))
        payment = await session.scalar(select(Payment).where(Payment.provider == "xrocket",
                                                             Payment.external_id == state.external_id))
        if payment is None:
            await session.commit()
            log.warning("webhook for unknown xRocket invoice %s", state.external_id)
            return "ignored:unknown-invoice"
        outcome = await apply_invoice_state(session, settings, payment, state)
        await session.commit()
    if on_outcome:
        try:
            await on_outcome(outcome)
        except Exception:  # noqa: BLE001 - state is committed; a notification failure must not trigger a retry
            log.exception("post-payment side effects failed for order %s", payment.order_id)
    return outcome.kind


def create_webhook_app(sessionmaker: async_sessionmaker[AsyncSession], settings: Settings,
                       on_outcome: OutcomeHandler | None = None) -> web.Application:
    async def handle(request: web.Request) -> web.Response:
        raw = await request.read()
        if len(raw) > MAX_BODY:
            return web.Response(status=413)
        try:
            verify_signature(settings.xrocket_webhook_secret, request.headers, raw)
        except SignatureError as e:
            log.warning("rejected xRocket webhook: %s", e)
            return web.Response(status=401, text=str(e))
        try:
            event = json.loads(raw)
            if not isinstance(event, dict):
                raise ValueError
        except ValueError:
            return web.Response(status=400, text="bad json")
        try:
            result = await process_event(sessionmaker, settings, event, on_outcome)
        except Exception:  # noqa: BLE001 - non-2xx makes xRocket retry the delivery
            log.exception("xRocket webhook processing failed")
            return web.Response(status=500)
        return web.Response(status=200, text=result)

    async def health(_: web.Request) -> web.Response:
        return web.Response(text="ok")

    app = web.Application(client_max_size=MAX_BODY)
    app.router.add_post(settings.webhook_path, handle)
    app.router.add_get("/health", health)
    return app
