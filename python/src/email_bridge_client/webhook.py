"""Receiver-side helpers for the E-Mail-Bridge webhook.

Framework-free pure functions, usable from any HTTP receiver (Odoo
``http.Controller``, Flask, tests). The dispatcher POSTs
``{"uuids": ["<message-uuid>", ...]}`` (up to 50 per batch) and sends
validation pings as ``?mode=test`` with an empty ``uuids`` array; when the
Action is configured with bearer/JWT auth it adds
``Authorization: Bearer <token>``.

Since spec 0.20.0 a *forced* delivery (a user override in the bridge GUI)
is sent as its own request ``{"uuids": [...], "force_import": true}`` —
never mixed with regular UUIDs. The receiver must import those messages
without applying its own import filter. Regular deliveries omit the key.
Use :func:`parse_webhook_request` to read the flag;
:func:`parse_webhook_payload` keeps returning the bare UUID list.

Since bridge TOM-260 every request also carries ``"deliveries"``: one
``{"uuid": "<message-uuid>", "delivery_id": "<id>"}`` per UUID. Delivery is
at-least-once — the same entry may arrive again after a timeout or a
restart of the bridge, always with the same ``delivery_id``. A receiver
that remembers delivery IDs can drop such repeats. The ID is a UUID
version 7, so it also orders deliveries by age. A reprocess in the bridge
sends a new delivery ID for the same message. Older bridges omit the key.
"""

from __future__ import annotations

import hmac
import json
import uuid as uuidlib
from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import parse_qs

from .exceptions import InvalidWebhookPayload


@dataclass(frozen=True, slots=True)
class Delivery:
    """One delivery of a message: the same ``delivery_id`` on every retry."""

    uuid: str
    delivery_id: str


@dataclass(frozen=True, slots=True)
class WebhookPayload:
    """A parsed webhook request body (spec 0.20.0, bridge TOM-260).

    ``force_import`` is ``True`` for a forced delivery — the bridge asks the
    receiver to bypass its own import filter for these UUIDs.
    ``deliveries`` pairs each UUID with its delivery ID; empty when the
    bridge does not send them.
    """

    uuids: list[str]
    force_import: bool = False
    deliveries: list[Delivery] = field(default_factory=list)


def parse_webhook_request(body: bytes | str) -> WebhookPayload:
    """Validate a webhook request body and return UUIDs, force flag and deliveries.

    Raises :class:`InvalidWebhookPayload` for anything that is not a JSON
    object with a ``uuids`` array of UUID strings, whose ``force_import`` is
    present but not a boolean, or whose ``deliveries`` is present but not an
    array of objects with UUID strings ``uuid`` and ``delivery_id``. An absent
    ``force_import`` means ``False``, absent ``deliveries`` an empty list.
    """
    data = _load_object(body)
    uuids = _uuids_from(data)
    force = data.get("force_import", False)
    if not isinstance(force, bool):
        raise InvalidWebhookPayload(f"force_import must be a boolean, got {type(force).__name__}")
    return WebhookPayload(uuids=uuids, force_import=force, deliveries=_deliveries_from(data))


def parse_webhook_payload(body: bytes | str) -> list[str]:
    """Validate a webhook request body and return the message UUIDs.

    An empty list is a valid result (test ping). Raises
    :class:`InvalidWebhookPayload` for anything that is not a JSON object
    with a ``uuids`` array of UUID strings. Ignores ``force_import``; use
    :func:`parse_webhook_request` when the flag matters.
    """
    return _uuids_from(_load_object(body))


def _load_object(body: bytes | str) -> dict:
    try:
        data = json.loads(body)
    except (ValueError, UnicodeDecodeError) as exc:
        raise InvalidWebhookPayload(f"body is not valid JSON: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("uuids"), list):
        raise InvalidWebhookPayload('body must be a JSON object with a "uuids" array')
    return data


def _uuids_from(data: Mapping[str, object]) -> list[str]:
    uuids: list[str] = []
    for item in data["uuids"]:  # type: ignore[index]
        if not isinstance(item, str):
            raise InvalidWebhookPayload(f"uuids entries must be strings, got {type(item).__name__}")
        uuids.append(_checked_uuid(item))
    return uuids


def _deliveries_from(data: Mapping[str, object]) -> list[Delivery]:
    raw = data.get("deliveries", [])
    if not isinstance(raw, list):
        raise InvalidWebhookPayload(f"deliveries must be an array, got {type(raw).__name__}")
    deliveries: list[Delivery] = []
    for item in raw:
        if not isinstance(item, dict):
            raise InvalidWebhookPayload(
                f"deliveries entries must be objects, got {type(item).__name__}"
            )
        uuid, delivery_id = item.get("uuid"), item.get("delivery_id")
        if not isinstance(uuid, str) or not isinstance(delivery_id, str):
            raise InvalidWebhookPayload('deliveries entries need string "uuid" and "delivery_id"')
        deliveries.append(
            Delivery(uuid=_checked_uuid(uuid), delivery_id=_checked_uuid(delivery_id))
        )
    return deliveries


def _checked_uuid(value: str) -> str:
    try:
        uuidlib.UUID(value)
    except ValueError as exc:
        raise InvalidWebhookPayload(f"invalid UUID {value!r}") from exc
    return value


def is_test_mode(query: str | Mapping[str, object] | None) -> bool:
    """Detect the dispatcher's validation ping (``?mode=test``).

    Accepts a raw query string (``"mode=test"``, with or without leading
    ``?``) or a parsed parameter mapping whose values may be strings or lists
    of strings (as produced by common web frameworks).
    """
    if query is None:
        return False
    if isinstance(query, str):
        values = parse_qs(query.lstrip("?")).get("mode", [])
        return "test" in values
    value = query.get("mode")
    if isinstance(value, (list, tuple)):
        return "test" in value
    return value == "test"


def verify_bearer_token(authorization_header: str | None, expected_token: str) -> bool:
    """Constant-time check of an ``Authorization: Bearer <token>`` header."""
    if not authorization_header or not expected_token:
        return False
    scheme, _, token = authorization_header.strip().partition(" ")
    if scheme.lower() != "bearer" or not token:
        return False
    return hmac.compare_digest(token.strip().encode(), expected_token.encode())
