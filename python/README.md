# email_bridge_client

Python client for the E-Mail-Bridge (AI Documents Ingestion) REST API — built
for external message consumers such as an Odoo 17 addon: receive the webhook,
fetch the parsed e-mail and its attachments, report the import outcome.

- Python ≥ 3.10, single runtime dependency: `requests`.
- Covers the simplified `/messages/{messageId}` endpoint family plus
  `connected_system_status`; see `spec/business-document-api.yaml` (the
  vendored OpenAPI spec this release is verified against — `SPEC_VERSION`).
- Since spec 0.13.0 the `data` payload of JSON parsed-document records is the
  canonical **BusinessDocument** schema (EN 16931);
  `ParsedDocument.business_document()` returns the typed view with monetary
  amounts as `decimal.Decimal`. Check `document_source`: `xml-*` documents
  are faithful XML parses, `llm-*` documents are best-effort extractions —
  apply your own validation before booking. A paid invoice carries the
  deterministic `[PAID]` suffix on `payment_terms` (`BusinessDocument.is_paid`).
- Since spec 0.14.0 messages carry **thread fields** (`thread_id` groups a
  conversation; `message_id_hdr`/`in_reply_to`/`references` for own
  correlation), `client.list_thread(uuid)` returns all members of a
  conversation, and the public **discovery endpoint** provides the OAuth
  client configuration (`fetch_client_config`, see below).
- Since spec 0.15.0 **duplicates are signalled by presence of
  `deduplicated_by_index`** — an absent value means not a duplicate; the
  former `is_deduplicated_by` boolean is gone (breaking).
  `stage_result.documents[]` now includes dedup placeholders pointing to the
  canonical attachment (`deduplicated_by_name`,
  `deduplicated_by_attachment_id`); skip entries where
  `StageResultDocument.is_duplicate` / `ParsedDocument.is_duplicate` is true
  when importing documents.
- Since spec 0.20.0 a connected system can report **`skipped`**
  (`client.report_skipped(uuid, MY_SYSTEM_UUID, reason_code, reason_detail)`):
  the message was evaluated and deliberately not imported, e.g. by an import
  whitelist. `ConnectedSystemStatus` carries `reason_code`/`reason_detail`
  (empty for imported). The bridge GUI shows skipped mail and lets a user
  **force the import**: such a delivery arrives as its own webhook request
  with `"force_import": true` — read it with `parse_webhook_request` and
  bypass your import filter for those UUIDs.
- Since client 0.10.0 (bridge TOM-260) `parse_webhook_request` also returns
  `payload.deliveries`: one `Delivery(uuid, delivery_id)` per UUID. Delivery
  is at-least-once; a repeated delivery keeps its `delivery_id`, so a receiver
  that remembers delivery IDs can skip repeats. A reprocess in the bridge
  sends a new `delivery_id`. Older bridges send no `deliveries` (empty list).
- Since bridge TOM-267 (client 0.10.1, no API change) a **reprocess replaces
  all parsed documents** of a message once the new run is processed: their
  IDs change and an earlier `ParsedDocument.id` answers 404. Do not store
  parsed document IDs across a reprocess; list the documents of the message
  again (`client.list_parsed_documents(uuid)`) instead.
- Since bridge TOM-268 (API 0.25.0, client 0.10.2, no change in the client)
  every mailbox has **owners**. Only an owner changes the settings of a
  mailbox, starts polling and grants access to its messages, in the web
  client. `POST /users/{userId}/roles` is gone; a service account with
  `tenant_admin` creates a mailbox paused and changes only `credential_id`
  and `active: false` on an existing one (`403` otherwise). This client never
  called these routes.
- Since bridge TOM-268 stage 2b (API 0.26.0, client 0.10.3, no change in the
  client) a mailbox credential belongs to the tenant or to exactly one
  mailbox: `mailbox_id` on `POST /tenants/{tenantId}/mailbox-credentials` and
  in its answers. Assigning the credential of another mailbox is answered
  with `409`. This client never called these routes.
- Since bridge TOM-267 (API 0.27.0, client 0.10.4, no change in the client) a
  mailbox credential of the tenant is a mail provider: its `name` is required
  and unique within the tenant (`409` for a taken one). Only an IMAP mailbox
  has a credential of its own: `mailbox_id` with the type `outlook` or `gmail`
  is answered with `422`, and so is a new `imap` credential without
  `mailbox_id`. A mailbox takes only a credential made for its type (`409`),
  and a credential a mailbox uses cannot be deleted (`409`). This client never
  called these routes.
- Since bridge TOM-267 step 3 (API 0.29.0, client 0.10.5, no change in the
  client) an IMAP mailbox connects with two credentials: an `imap` credential
  without `mailbox_id` is a mail provider and holds the server only (`host`,
  `port`, `ssl`, `tls`); one with `mailbox_id` is the login of that mailbox
  (`username`, `password`). A field of the other part is answered with `422`
  (`IMAP_FIELD_OF_OTHER_PART`), and the `credential_id` of an IMAP mailbox
  names the mail provider. This client never called these routes.
- Since bridge TOM-280 (API 0.30.0, client 0.11.0) a mailbox has a
  **verification status**. A change of a mailbox (credential, address,
  folders) or of a credential it uses stops the mailbox until a test
  succeeded: call `client.verify_mailbox(tenant_id, mailbox_id)` afterwards,
  see below. Older bridges went on fetching.

## Install

Until the package is published to PyPI, install from git:

```sh
pip install "git+https://<host>/<org>/e-mail-bridge-client-libs.git@<tag>#subdirectory=python"
```

## Usage

### Receiving the webhook

The dispatcher POSTs `{"uuids": ["<message-uuid>", ...]}` (up to 50 per
batch) and sends validation pings as `?mode=test` with an empty array.
A forced delivery (user override in the bridge) comes as a separate request
`{"uuids": [...], "force_import": true}`. Each request also lists
`"deliveries": [{"uuid": "<message-uuid>", "delivery_id": "<id>"}, ...]`; the
delivery ID stays the same when the bridge repeats a delivery and is a UUID
version 7 (orders deliveries by age). Acknowledge fast (2xx), persist the
UUIDs, process asynchronously.

```python
from email_bridge_client import parse_webhook_request, is_test_mode, verify_bearer_token

def handle_webhook(request):  # framework-agnostic sketch
    if not verify_bearer_token(request.headers.get("Authorization"), SHARED_TOKEN):
        return 401
    payload = parse_webhook_request(request.body)  # raises InvalidWebhookPayload
    if is_test_mode(request.query_string):
        return 200                                 # validation ping
    for d in payload.deliveries:  # empty for older bridges
        if already_seen(d.delivery_id):
            continue  # repeated delivery
        queue_for_import(d.uuid, force=payload.force_import, delivery_id=d.delivery_id)
    return 200
```

`parse_webhook_payload(body)` (returns only the UUID list) stays available.

### Fetching and reporting (async worker)

```python
from email_bridge_client import IngestionClient, RecordLink

with IngestionClient("https://host/api/v1", token=PAT) as client:
    message = client.get_message(uuid)
    for record in client.list_parsed_documents(uuid):
        invoice = record.business_document()      # typed EN 16931 view, None for binary
        if invoice is not None:
            total = invoice.legal_monetary_total.payable_amount  # decimal.Decimal
    for attachment in client.list_attachments(uuid):
        content = client.download_attachment(uuid, attachment.id)
        save(content.filename, content.content)
    client.report_imported(uuid, MY_SYSTEM_UUID, links=[
        RecordLink(url="https://odoo.example.com/odoo/mail/1234",
                   title=message.subject, kind="imported_message"),
        RecordLink(url="https://odoo.example.com/odoo/invoices/42",
                   title="Invoice INV/2026/0042", kind="created"),
    ])
```

`MY_SYSTEM_UUID` is the `external_uuid` this system is registered with in the
bridge's connected-systems registry. The `imported_message` link points to the
record that IS the imported e-mail — the bridge renders it as
"Open E-Mail in <system>"; post exactly one per message (re-posting one
replaces it, even under a different path). A re-report replaces the previous
entry and all of its links (full-state semantics); records connected later can
be maintained with `client.add_links(...)` / `client.remove_links(...)` —
both idempotent.

When the message is evaluated but deliberately not imported (e.g. it fails
your import whitelist), report that instead — the bridge shows the reason and
offers a forced re-delivery:

```python
    client.report_skipped(uuid, MY_SYSTEM_UUID, "not_whitelisted",
                          "partner: no match; record: none; labels: news")
```

`token` is a personal access token of a service account with role
`mailbox_user`. All errors derive from `IngestionClientError`
(`ApiError` with `status_code`/`body`, or `TransportError`).

### E-mail threads

A reply usually quotes the whole prior conversation. Use the thread fields to
avoid importing the same content once per reply — e.g. import the newest
member and mark the older ones `related`:

```python
message = client.get_message(uuid)
if message.is_thread:
    members = client.list_thread(uuid)            # oldest first, all mailboxes of the tenant
    newest = members[-1]
    if message.id != newest.id:
        client.report_imported(uuid, MY_SYSTEM_UUID,
                               links=[RecordLink(url=..., kind="related")])
```

### Managing connected systems (tenant admin)

Connected systems normalize the base web URLs under which backlinks are
resolved (spec 0.17.0+, role `tenant_admin` or `global_tenant_admin`). The
`external_uuid` is supplied by the external system, is unique across all
tenants of the bridge, and cannot be changed after registration:

```python
cs = client.create_connected_system(
    tenant_id,
    name="Odoo Prod",
    external_uuid=my_system_uuid,
    base_web_url="https://odoo.example.com",   # scheme + host only, DNS-validated
)
systems = client.list_connected_systems(tenant_id)
client.update_connected_system(tenant_id, cs.id, name="Odoo", base_web_url=cs.base_web_url)
client.delete_connected_system(tenant_id, cs.id)
```

### Testing a mailbox (tenant admin)

After a change of a mailbox or its credential the bridge fetches the mailbox
only once a test succeeded (spec 0.30.0+, role `tenant_admin`):

```python
result = client.verify_mailbox(tenant_id, mailbox_id)   # waits up to 60 s
if not result.accessible:
    print(result.failure, result.reason)   # e.g. "credential_invalid", ...
for warning in result.warnings:
    print(warning.code, warning.message)
```

### Discovering the OAuth client configuration

The server publishes the values needed to obtain API tokens (token endpoint,
grant type, audience, the exact scope string) on a **public** endpoint — no
token required, ideal for bootstrap/self-configuration:

```python
from email_bridge_client import fetch_client_config

cfg = fetch_client_config("https://host/api/v1")
if cfg.is_remote:
    request_token(cfg.token_endpoint, grant_type=cfg.grant_type, scope=cfg.scope)
```

Use `cfg.scope` verbatim — it is composed server-side from the configured
audience (see the server repo's
`.features/.specs/odoo-client-config-discovery.md` for the recommended
caching / 401-self-healing behaviour in Odoo).

## Development

```sh
cd python
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/pytest
.venv/bin/ruff check src tests
```

The contract tests in `tests/test_contract.py` validate the test fixtures
against the vendored OpenAPI spec; update `spec/business-document-api.yaml`
and `SPEC_VERSION` together, deliberately, per release.
