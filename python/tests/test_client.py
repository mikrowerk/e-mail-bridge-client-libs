from __future__ import annotations

import pytest
import requests
import responses
from conftest import (
    BASE_URL,
    CONNECTED_SYSTEM_ID,
    EXTERNAL_UUID,
    MAILBOX_ID,
    MESSAGE_ID,
    TENANT_ID,
    TOKEN,
)

from email_bridge_client import (
    ApiError,
    AuthenticationError,
    ForbiddenError,
    IngestionClient,
    NotFoundError,
    RecordLink,
    ServerError,
    TransportError,
    fetch_client_config,
)
from email_bridge_client.client import VERIFY_TIMEOUT

MSG_URL = f"{BASE_URL}/messages/{MESSAGE_ID}"
CS_URL = f"{BASE_URL}/tenants/{TENANT_ID}/connected_systems"


class TestRequestBasics:
    @responses.activate
    def test_sends_bearer_token(self, client: IngestionClient, message_detail_payload: dict):
        responses.get(MSG_URL, json=message_detail_payload)
        client.get_message(MESSAGE_ID)
        assert responses.calls[0].request.headers["Authorization"] == f"Bearer {TOKEN}"

    def test_repr_masks_token(self, client: IngestionClient):
        assert TOKEN not in repr(client)

    def test_retry_adapter_configured_for_gets_only(self, client: IngestionClient):
        retry = client._session.get_adapter(BASE_URL).max_retries
        assert retry.total == 3
        assert retry.allowed_methods == frozenset({"GET"})
        assert 429 in retry.status_forcelist and 503 in retry.status_forcelist

    def test_injected_session_is_not_closed(self, message_detail_payload: dict):
        session = requests.Session()
        with IngestionClient(BASE_URL, TOKEN, session=session):
            pass
        # Session still usable after the client is closed.
        assert session.adapters

    @responses.activate
    def test_connection_error_raises_transport_error(self, client: IngestionClient):
        responses.get(MSG_URL, body=requests.ConnectionError("boom"))
        with pytest.raises(TransportError):
            client.get_message(MESSAGE_ID)

    @responses.activate
    def test_message_id_is_path_quoted(self, client: IngestionClient):
        responses.get(f"{BASE_URL}/messages/..%2Fadmin", json={}, status=404)
        with pytest.raises(NotFoundError):
            client.get_message("../admin")


class TestErrorMapping:
    @pytest.mark.parametrize(
        ("status", "exc"),
        [
            (400, ApiError),
            (401, AuthenticationError),
            (403, ForbiddenError),
            (404, NotFoundError),
            (500, ServerError),
            (503, ServerError),
        ],
    )
    @responses.activate
    def test_status_to_exception(
        self, client: IngestionClient, error_payload: dict, status: int, exc: type
    ):
        responses.get(MSG_URL, json=error_payload, status=status)
        with pytest.raises(exc) as excinfo:
            client.get_message(MESSAGE_ID)
        assert excinfo.value.status_code == status
        assert excinfo.value.body == error_payload
        assert "message not found" in str(excinfo.value)

    @responses.activate
    def test_non_json_error_body(self, client: IngestionClient):
        responses.get(MSG_URL, body="plain text failure", status=500)
        with pytest.raises(ServerError) as excinfo:
            client.get_message(MESSAGE_ID)
        assert excinfo.value.body == "plain text failure"


class TestEndpoints:
    @responses.activate
    def test_get_message(self, client: IngestionClient, message_detail_payload: dict):
        responses.get(MSG_URL, json=message_detail_payload)
        m = client.get_message(MESSAGE_ID)
        assert m.subject == "Invoice 2026-0815"

    @responses.activate
    def test_list_parsed_documents(self, client: IngestionClient, parsed_document_payload: dict):
        responses.get(f"{MSG_URL}/parsed-documents", json=[parsed_document_payload])
        docs = client.list_parsed_documents(MESSAGE_ID)
        assert len(docs) == 1 and docs[0].id == 42

    @responses.activate
    def test_get_parsed_document(self, client: IngestionClient, parsed_document_payload: dict):
        responses.get(f"{MSG_URL}/parsed-documents/42", json=parsed_document_payload)
        assert client.get_parsed_document(MESSAGE_ID, 42).document_type == "invoice"

    @responses.activate
    def test_list_attachments(self, client: IngestionClient, attachment_payload: dict):
        responses.get(f"{MSG_URL}/attachments", json=[attachment_payload])
        atts = client.list_attachments(MESSAGE_ID)
        assert len(atts) == 1 and atts[0].id == 7

    @responses.activate
    def test_get_attachment(self, client: IngestionClient, attachment_payload: dict):
        responses.get(f"{MSG_URL}/attachments/7", json=attachment_payload)
        assert client.get_attachment(MESSAGE_ID, 7).filename == "invoice.pdf"

    @responses.activate
    def test_download_attachment(self, client: IngestionClient):
        responses.get(
            f"{MSG_URL}/attachments/7/content",
            body=b"%PDF-1.7 fake",
            content_type="application/pdf",
            headers={"Content-Disposition": 'attachment; filename="invoice.pdf"'},
        )
        content = client.download_attachment(MESSAGE_ID, 7)
        assert content.content == b"%PDF-1.7 fake"
        assert content.filename == "invoice.pdf"
        assert content.mime_type == "application/pdf"

    @responses.activate
    def test_download_attachment_without_disposition(self, client: IngestionClient):
        responses.get(
            f"{MSG_URL}/attachments/7/content",
            body=b"bytes",
            content_type="application/octet-stream",
        )
        content = client.download_attachment(MESSAGE_ID, 7)
        assert content.filename is None
        assert content.content == b"bytes"

    @responses.activate
    def test_list_thread(self, client: IngestionClient, thread_payload: list[dict]):
        responses.get(f"{MSG_URL}/thread", json=thread_payload)
        members = client.list_thread(MESSAGE_ID)
        assert len(members) == 2
        assert members[0].id == members[0].thread_id  # thread root first
        assert all(m.thread_id == members[0].thread_id for m in members)
        assert members[1].id == MESSAGE_ID and members[1].is_thread


class TestDiscovery:
    @responses.activate
    def test_get_client_config(self, client: IngestionClient, client_config_payload: dict):
        responses.get(f"{BASE_URL}/.well-known/client-config", json=client_config_payload)
        cfg = client.get_client_config()
        assert cfg.is_remote
        assert cfg.audience in cfg.scope

    @responses.activate
    def test_fetch_client_config_needs_no_token(self, client_config_payload: dict):
        responses.get(f"{BASE_URL}/.well-known/client-config", json=client_config_payload)
        cfg = fetch_client_config(BASE_URL)
        assert cfg.token_endpoint == "https://auth.test/oauth/v2/token"
        assert "Authorization" not in responses.calls[0].request.headers

    @responses.activate
    def test_fetch_client_config_local_jwt(self):
        responses.get(
            f"{BASE_URL}/.well-known/client-config",
            json={"auth_provider_type": "local_jwt"},
        )
        cfg = fetch_client_config(BASE_URL)
        assert not cfg.is_remote
        assert cfg.scope is None and cfg.token_endpoint is None

    @responses.activate
    def test_fetch_client_config_transport_error(self):
        responses.get(
            f"{BASE_URL}/.well-known/client-config",
            body=requests.ConnectionError("boom"),
        )
        with pytest.raises(TransportError):
            fetch_client_config(BASE_URL)


class TestSkippedStatus:
    @responses.activate
    def test_report_skipped_posts_reason_without_links(
        self, client: IngestionClient, skipped_status_payload: dict
    ):
        rsp = responses.post(
            f"{MSG_URL}/connected_system_status",
            json=skipped_status_payload,
            status=201,
        )
        cs = client.report_skipped(
            MESSAGE_ID, EXTERNAL_UUID, "not_whitelisted", "partner: no match; record: none"
        )
        assert cs.status == "skipped"
        assert cs.reason_code == "not_whitelisted"
        assert cs.reason_detail == "partner: no match; record: none; labels: news"
        assert cs.links == ()
        import json

        assert json.loads(rsp.calls[0].request.body) == {
            "external_uuid": EXTERNAL_UUID,
            "status": "skipped",
            "reason_code": "not_whitelisted",
            "reason_detail": "partner: no match; record: none",
        }

    @responses.activate
    def test_report_skipped_omits_empty_detail(
        self, client: IngestionClient, skipped_status_payload: dict
    ):
        rsp = responses.post(
            f"{MSG_URL}/connected_system_status",
            json=skipped_status_payload,
            status=201,
        )
        client.report_skipped(MESSAGE_ID, EXTERNAL_UUID, "not_whitelisted")
        import json

        assert json.loads(rsp.calls[0].request.body) == {
            "external_uuid": EXTERNAL_UUID,
            "status": "skipped",
            "reason_code": "not_whitelisted",
        }

    def test_report_skipped_requires_reason_code(self, client: IngestionClient):
        with pytest.raises(ValueError, match="reason_code"):
            client.report_skipped(MESSAGE_ID, EXTERNAL_UUID, "")

    @responses.activate
    def test_report_skipped_400_raises_api_error(self, client: IngestionClient):
        responses.post(
            f"{MSG_URL}/connected_system_status",
            json={"code": "BAD_REQUEST", "message": "a skipped status cannot carry links"},
            status=400,
        )
        with pytest.raises(ApiError) as excinfo:
            client.report_skipped(MESSAGE_ID, EXTERNAL_UUID, "not_whitelisted")
        assert excinfo.value.status_code == 400


class TestConnectedSystemStatus:
    @responses.activate
    def test_report_imported_posts_full_state(
        self, client: IngestionClient, connected_system_status_payload: dict
    ):
        rsp = responses.post(
            f"{MSG_URL}/connected_system_status",
            json=connected_system_status_payload,
            status=201,
        )
        cs = client.report_imported(
            MESSAGE_ID,
            EXTERNAL_UUID,
            links=[
                RecordLink(
                    url="https://odoo.example.com/odoo/invoices/42",
                    kind="created",
                    title="Invoice INV/2026/0042",
                ),
            ],
        )
        assert cs.status == "imported" and cs.connected_system_name == "Odoo Prod"
        assert rsp.calls[0].request.headers["Content-Type"] == "application/json"
        import json

        assert json.loads(rsp.calls[0].request.body) == {
            "external_uuid": EXTERNAL_UUID,
            "status": "imported",
            "links": [
                {
                    "url": "https://odoo.example.com/odoo/invoices/42",
                    "kind": "created",
                    "title": "Invoice INV/2026/0042",
                }
            ],
        }

    @responses.activate
    def test_report_imported_allows_empty_links(
        self, client: IngestionClient, connected_system_status_payload: dict
    ):
        rsp = responses.post(
            f"{MSG_URL}/connected_system_status",
            json=connected_system_status_payload,
            status=201,
        )
        client.report_imported(MESSAGE_ID, EXTERNAL_UUID)
        import json

        assert json.loads(rsp.calls[0].request.body) == {
            "external_uuid": EXTERNAL_UUID,
            "status": "imported",
            "links": [],
        }

    def test_link_validation(self, client: IngestionClient):
        with pytest.raises(ValueError, match=r"links\[0\]: url"):
            client.report_imported(
                MESSAGE_ID, EXTERNAL_UUID, links=[RecordLink(url="", kind="created")]
            )
        with pytest.raises(ValueError, match=r"links\[0\]: kind"):
            client.add_links(
                MESSAGE_ID, EXTERNAL_UUID, links=[RecordLink(url="https://x/1", kind="imported")]
            )

    @responses.activate
    def test_list_status(self, client: IngestionClient, connected_system_status_payload: dict):
        responses.get(f"{MSG_URL}/connected_system_status", json=[connected_system_status_payload])
        items = client.list_status(MESSAGE_ID)
        assert len(items) == 1 and items[0].external_uuid == EXTERNAL_UUID
        assert items[0].links[0].path == "/odoo/invoices/42"

    @responses.activate
    def test_add_links_posts_expected_body(
        self, client: IngestionClient, connected_system_status_payload: dict
    ):
        rsp = responses.post(
            f"{MSG_URL}/connected_system_links",
            json=connected_system_status_payload,
            status=200,
        )
        cs = client.add_links(
            MESSAGE_ID,
            EXTERNAL_UUID,
            links=[RecordLink(url="https://odoo.example.com/odoo/contacts/7", kind="related")],
        )
        assert cs.links
        import json

        assert json.loads(rsp.calls[0].request.body) == {
            "external_uuid": EXTERNAL_UUID,
            "links": [{"url": "https://odoo.example.com/odoo/contacts/7", "kind": "related"}],
        }

    @responses.activate
    def test_remove_links_posts_paths(self, client: IngestionClient):
        rsp = responses.post(f"{MSG_URL}/connected_system_links/remove", status=204)
        result = client.remove_links(MESSAGE_ID, EXTERNAL_UUID, ["/odoo/invoices/42"])
        assert result is None
        import json

        assert json.loads(rsp.calls[0].request.body) == {
            "external_uuid": EXTERNAL_UUID,
            "paths": ["/odoo/invoices/42"],
        }


class TestTenants:
    @responses.activate
    def test_list_own_tenants(self, client: IngestionClient, tenant_master_data_payload: dict):
        responses.get(f"{BASE_URL}/tenants/self", json=[tenant_master_data_payload])
        items = client.list_own_tenants()
        assert len(items) == 1
        assert items[0].id == tenant_master_data_payload["id"]
        assert items[0].address is not None
        assert items[0].address.vat_id == "DE128237446"

    @responses.activate
    def test_list_own_tenants_empty(self, client: IngestionClient):
        responses.get(f"{BASE_URL}/tenants/self", json=[])
        assert client.list_own_tenants() == []


class TestConnectedSystems:
    @responses.activate
    def test_list(self, client: IngestionClient, connected_system_payload: dict):
        responses.get(f"{CS_URL}", json=[connected_system_payload])
        items = client.list_connected_systems(TENANT_ID)
        assert len(items) == 1 and items[0].name == "Odoo Prod"

    @responses.activate
    def test_create_posts_expected_body(
        self, client: IngestionClient, connected_system_payload: dict
    ):
        rsp = responses.post(CS_URL, json=connected_system_payload, status=201)
        cs = client.create_connected_system(
            TENANT_ID,
            name="Odoo Prod",
            external_uuid=connected_system_payload["external_uuid"],
            base_web_url="https://odoo.example.com",
            description="Company ERP",
        )
        assert cs.id == connected_system_payload["id"]
        import json

        assert json.loads(rsp.calls[0].request.body) == {
            "name": "Odoo Prod",
            "external_uuid": connected_system_payload["external_uuid"],
            "base_web_url": "https://odoo.example.com",
            "description": "Company ERP",
        }

    @responses.activate
    def test_create_omits_absent_description(
        self, client: IngestionClient, connected_system_payload: dict
    ):
        rsp = responses.post(CS_URL, json=connected_system_payload, status=201)
        client.create_connected_system(
            TENANT_ID,
            name="Odoo Prod",
            external_uuid=connected_system_payload["external_uuid"],
            base_web_url="https://odoo.example.com",
        )
        import json

        assert "description" not in json.loads(rsp.calls[0].request.body)

    @responses.activate
    def test_get(self, client: IngestionClient, connected_system_payload: dict):
        responses.get(f"{CS_URL}/{CONNECTED_SYSTEM_ID}", json=connected_system_payload)
        cs = client.get_connected_system(TENANT_ID, CONNECTED_SYSTEM_ID)
        assert cs.base_web_url == "https://odoo.example.com"

    @responses.activate
    def test_update_echoes_external_uuid(
        self, client: IngestionClient, connected_system_payload: dict
    ):
        rsp = responses.put(f"{CS_URL}/{CONNECTED_SYSTEM_ID}", json=connected_system_payload)
        client.update_connected_system(
            TENANT_ID,
            CONNECTED_SYSTEM_ID,
            name="Odoo Prod",
            base_web_url="https://odoo.example.com",
            external_uuid=connected_system_payload["external_uuid"],
        )
        import json

        body = json.loads(rsp.calls[0].request.body)
        assert body["external_uuid"] == connected_system_payload["external_uuid"]

    @responses.activate
    def test_delete(self, client: IngestionClient):
        responses.delete(f"{CS_URL}/{CONNECTED_SYSTEM_ID}", status=204)
        client.delete_connected_system(TENANT_ID, CONNECTED_SYSTEM_ID)

    @responses.activate
    def test_conflict_raises_api_error(self, client: IngestionClient):
        responses.post(
            CS_URL,
            json={"code": "ALREADY_EXISTS", "message": "external UUID already registered"},
            status=409,
        )
        with pytest.raises(ApiError) as excinfo:
            client.create_connected_system(
                TENANT_ID,
                name="Odoo Prod",
                external_uuid="b7f0d1c2-4a5e-7f60-8123-456789abcdef",
                base_web_url="https://odoo.example.com",
            )
        assert excinfo.value.status_code == 409


class TestImportedMessageLink:
    @responses.activate
    def test_report_imported_carries_imported_message_kind(
        self, client: IngestionClient, connected_system_status_payload: dict
    ):
        rsp = responses.post(
            f"{MSG_URL}/connected_system_status",
            json=connected_system_status_payload,
            status=201,
        )
        cs = client.report_imported(
            MESSAGE_ID,
            EXTERNAL_UUID,
            links=[
                RecordLink(
                    url="https://odoo.example.com/odoo/mail/7",
                    kind="imported_message",
                    title="Imported e-mail",
                ),
            ],
        )
        assert any(link.kind == "imported_message" for link in cs.links)
        import json

        body = json.loads(rsp.calls[0].request.body)
        assert body["links"][0]["kind"] == "imported_message"

    def test_unknown_kind_still_rejected(self, client: IngestionClient):
        with pytest.raises(ValueError, match=r"links\[0\]: kind"):
            client.add_links(
                MESSAGE_ID,
                EXTERNAL_UUID,
                links=[RecordLink(url="https://x/1", kind="mail")],
            )


class TestVerifyMailbox:
    URL = f"{BASE_URL}/tenants/{TENANT_ID}/mailboxes/{MAILBOX_ID}/verify"

    @responses.activate
    def test_failed(self, client: IngestionClient, mailbox_failed_payload: dict):
        responses.post(self.URL, json=mailbox_failed_payload)
        result = client.verify_mailbox(TENANT_ID, MAILBOX_ID)
        assert not result.accessible
        assert (result.status, result.failure) == ("failed", "credential_invalid")
        assert result.reason == "client secret expired"
        assert result.warnings == ()
        assert responses.calls[0].request.req_kwargs["timeout"] == VERIFY_TIMEOUT

    @responses.activate
    def test_warning(self, client: IngestionClient, mailbox_warning_payload: dict):
        responses.post(self.URL, json=mailbox_warning_payload)
        result = client.verify_mailbox(TENANT_ID, MAILBOX_ID, timeout=5)
        assert result.accessible
        assert result.failure is None
        assert [w.code for w in result.warnings] == ["imap_move_unsupported"]
        assert responses.calls[0].request.req_kwargs["timeout"] == 5

    @responses.activate
    def test_forbidden(self, client: IngestionClient, error_payload: dict):
        responses.post(self.URL, json=error_payload, status=403)
        with pytest.raises(ForbiddenError):
            client.verify_mailbox(TENANT_ID, MAILBOX_ID)
