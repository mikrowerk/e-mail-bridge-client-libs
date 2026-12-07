from __future__ import annotations

import json

import pytest

from email_bridge_client import (
    Delivery,
    InvalidWebhookPayload,
    WebhookPayload,
    is_test_mode,
    parse_webhook_payload,
    parse_webhook_request,
    verify_bearer_token,
)

VALID_UUID = "01890a5d-ac96-774b-bcce-b302099a8057"
DELIVERY_ID = "01936f3e-5b2a-7c4d-8e9f-0a1b2c3d4e5f"


class TestParseWebhookPayload:
    @pytest.mark.parametrize(
        ("name", "body", "expected"),
        [
            ("single uuid", json.dumps({"uuids": [VALID_UUID]}), [VALID_UUID]),
            ("empty uuids (test ping)", json.dumps({"uuids": []}), []),
            ("bytes body", json.dumps({"uuids": [VALID_UUID]}).encode(), [VALID_UUID]),
            (
                "extra keys ignored",
                json.dumps({"uuids": [VALID_UUID], "future_field": 1}),
                [VALID_UUID],
            ),
        ],
    )
    def test_valid(self, name: str, body: bytes | str, expected: list[str]):
        assert parse_webhook_payload(body) == expected

    @pytest.mark.parametrize(
        ("name", "body"),
        [
            ("not json", "{nope"),
            ("not an object", json.dumps([VALID_UUID])),
            ("missing uuids", json.dumps({"ids": [VALID_UUID]})),
            ("uuids not a list", json.dumps({"uuids": VALID_UUID})),
            ("non-string entry", json.dumps({"uuids": [42]})),
            ("invalid uuid", json.dumps({"uuids": ["not-a-uuid"]})),
            ("invalid utf-8 bytes", b"\xff\xfe"),
        ],
    )
    def test_invalid(self, name: str, body: bytes | str):
        with pytest.raises(InvalidWebhookPayload):
            parse_webhook_payload(body)


class TestIsTestMode:
    @pytest.mark.parametrize(
        ("query", "expected"),
        [
            ("mode=test", True),
            ("?mode=test", True),
            ("mode=test&x=1", True),
            ("mode=live", False),
            ("", False),
            (None, False),
            ({"mode": "test"}, True),
            ({"mode": ["test"]}, True),
            ({"mode": "live"}, False),
            ({}, False),
        ],
    )
    def test_cases(self, query, expected: bool):
        assert is_test_mode(query) is expected


class TestVerifyBearerToken:
    @pytest.mark.parametrize(
        ("header", "expected_token", "ok"),
        [
            ("Bearer s3cret", "s3cret", True),
            ("bearer s3cret", "s3cret", True),  # scheme is case-insensitive
            ("Bearer wrong", "s3cret", False),
            ("Basic s3cret", "s3cret", False),
            ("s3cret", "s3cret", False),  # missing scheme
            ("", "s3cret", False),
            (None, "s3cret", False),
            ("Bearer s3cret", "", False),  # empty expected token never matches
        ],
    )
    def test_cases(self, header, expected_token: str, ok: bool):
        assert verify_bearer_token(header, expected_token) is ok


class TestParseWebhookRequest:
    @pytest.mark.parametrize(
        ("name", "body", "expected"),
        [
            (
                "regular delivery, flag absent",
                json.dumps({"uuids": [VALID_UUID]}),
                WebhookPayload(uuids=[VALID_UUID], force_import=False),
            ),
            (
                "forced delivery",
                json.dumps({"uuids": [VALID_UUID], "force_import": True}),
                WebhookPayload(uuids=[VALID_UUID], force_import=True),
            ),
            (
                "explicit false",
                json.dumps({"uuids": [VALID_UUID], "force_import": False}),
                WebhookPayload(uuids=[VALID_UUID], force_import=False),
            ),
            ("test ping", json.dumps({"uuids": []}), WebhookPayload(uuids=[], force_import=False)),
            (
                "with deliveries",
                json.dumps(
                    {
                        "uuids": [VALID_UUID],
                        "deliveries": [{"uuid": VALID_UUID, "delivery_id": DELIVERY_ID}],
                    }
                ),
                WebhookPayload(
                    uuids=[VALID_UUID],
                    deliveries=[Delivery(uuid=VALID_UUID, delivery_id=DELIVERY_ID)],
                ),
            ),
            (
                "test ping with empty deliveries",
                json.dumps({"uuids": [], "deliveries": []}),
                WebhookPayload(uuids=[]),
            ),
        ],
    )
    def test_valid(self, name: str, body: str, expected: WebhookPayload):
        assert parse_webhook_request(body) == expected

    @pytest.mark.parametrize(
        ("name", "body"),
        [
            ("force_import not a bool", json.dumps({"uuids": [VALID_UUID], "force_import": "yes"})),
            ("force_import int", json.dumps({"uuids": [VALID_UUID], "force_import": 1})),
            ("invalid uuid", json.dumps({"uuids": ["nope"], "force_import": True})),
            ("not an object", json.dumps([VALID_UUID])),
            ("deliveries not a list", json.dumps({"uuids": [], "deliveries": {}})),
            ("delivery not an object", json.dumps({"uuids": [], "deliveries": [DELIVERY_ID]})),
            (
                "delivery without delivery_id",
                json.dumps({"uuids": [VALID_UUID], "deliveries": [{"uuid": VALID_UUID}]}),
            ),
            (
                "delivery_id not a uuid",
                json.dumps(
                    {
                        "uuids": [VALID_UUID],
                        "deliveries": [{"uuid": VALID_UUID, "delivery_id": "x"}],
                    }
                ),
            ),
        ],
    )
    def test_invalid(self, name: str, body: str):
        with pytest.raises(InvalidWebhookPayload):
            parse_webhook_request(body)

    def test_legacy_parser_ignores_deliveries(self):
        body = json.dumps(
            {
                "uuids": [VALID_UUID],
                "deliveries": [{"uuid": VALID_UUID, "delivery_id": DELIVERY_ID}],
            }
        )
        assert parse_webhook_payload(body) == [VALID_UUID]

    def test_legacy_parser_ignores_flag(self):
        assert parse_webhook_payload(json.dumps({"uuids": [VALID_UUID], "force_import": True})) == [
            VALID_UUID
        ]
