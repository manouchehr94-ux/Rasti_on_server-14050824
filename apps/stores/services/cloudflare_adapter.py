"""Cloudflare DNS adapter (Phase 7): the official REST API only, a scoped token, minimum-change plans. Standard library only.

STATUS: built to the provider's documented contract and covered by contract tests against a local fake of that API. It has NOT yet been run
against a real Cloudflare account (no credentials were available), so it is deliberately NOT registered in ``REGISTRY``: the provider keeps
its ``generic_guidance`` level until a reviewed run with an authorized test zone is recorded (see ``PENDING_REAL_VERIFICATION``).

What it guarantees (each covered by a test):

* the host is fixed (``api.cloudflare.com``, TLS verified, port 443). No URL, host or path fragment ever comes from a customer; the
  only variable parts are the zone id / record id returned by Cloudflare itself (validated as 32-hex) and URL-encoded query values;
* the token is used only as ``Authorization: Bearer``; it is never logged, never put in an error, a result, ``repr`` or ``str``, and
  never persisted by this module. ``revoke_access`` forgets it in memory and the adapter refuses all further calls;
* every write runs inside the ``write_guard`` (the assisted-connection authorization, see ``domain_assist_service.guarded_write``) and
  FAILS CLOSED: an adapter built without a guard refuses every create, update and delete. A record outside the merchant's approved zone,
  scope, operation or expected value is never sent, even by a bug in the caller;
* before an update or a delete the live record is read back by id: its type and name must be the ones expected, an update must find the
  value the caller last saw (otherwise ``conflict``: an independent edit is never overwritten) and a delete must find the value that was
  written. Records the plan did not name are never touched;
* writes are limited to ``TXT``/``A``/``AAAA``/``CNAME``; protected records are never touched (``plan_changes`` plus a second guard here);
  nothing is ever deleted except a record this very run created and is rolling back;
* a client-side request budget and the provider's own limits (429 + ``Retry-After``) are honoured; transient failures of idempotent
  reads are retried with backoff, writes are retried only when the provider says it did not process them (429);
* provider errors are normalised to ``AdapterError`` categories with a short, sanitised message (code + truncated text).
"""

from __future__ import annotations

import http.client
import json
import re
import ssl
import time
from urllib.parse import quote, urlencode

from apps.stores.services.dns_provider_adapters import (
    AdapterError, Capability, DnsRecord, ProviderAdapter, SupportLevel, canonical_name, canonical_value, is_protected,
)

API_HOST = "api.cloudflare.com"
API_PREFIX = "/client/v4"
MAX_BODY_BYTES = 2 * 1024 * 1024
PAGE_SIZE = 100
MAX_PAGES = 50
WRITABLE_TYPES = frozenset({"TXT", "A", "AAAA", "CNAME"})
_ID = re.compile(r"^[0-9a-f]{32}$")
_HOSTNAME = re.compile(r"^(?=.{1,253}$)([a-z0-9_]([a-z0-9_-]{0,61}[a-z0-9_])?\.)+[a-z]{2,63}$")
_ZONE_NAME = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")

#: what must happen before this adapter may be registered and offered to customers
PENDING_REAL_VERIFICATION = (
    "run once against an authorized Cloudflare test zone with a zone-scoped DNS:Edit token",
    "confirm TXT content quoting on read and write against the live API",
    "confirm the 429 / Retry-After behaviour is as documented",
    "record the run (date, zone, request ids) in docs/domains and then register the adapter",
)


class Transport:
    """Fixed-host HTTPS transport. Tests may pass an explicit insecure local endpoint; production code cannot (see ``insecure_endpoint``)."""

    def __init__(self, *, timeout: float = 10.0, insecure_endpoint: tuple | None = None):
        self.timeout = timeout
        self.insecure_endpoint = insecure_endpoint  # (host, port) over plain HTTP: FOR TESTS ONLY

    def request(self, method: str, path: str, headers: dict, body: bytes | None) -> tuple[int, dict, bytes]:
        if self.insecure_endpoint:
            host, port = self.insecure_endpoint
            conn = http.client.HTTPConnection(host, port, timeout=self.timeout)
        else:
            conn = http.client.HTTPSConnection(API_HOST, 443, timeout=self.timeout, context=ssl.create_default_context())
        try:
            conn.request(method, path, body=body, headers=headers)
            response = conn.getresponse()
            data = response.read(MAX_BODY_BYTES + 1)
            return response.status, {k.lower(): v for k, v in response.getheaders()}, data
        except (OSError, http.client.HTTPException) as exc:
            raise AdapterError("outage", f"network error ({type(exc).__name__})") from None
        finally:
            conn.close()


class CloudflareAdapter(ProviderAdapter):
    code = "cloudflare"
    support_level = SupportLevel.FULL_AUTOMATION   # the level it WILL have once verified; ``REGISTRY`` stays empty until then
    capabilities = frozenset({
        Capability.IDENTIFY, Capability.READ_RECORDS, Capability.CREATE_RECORD, Capability.UPDATE_RECORD, Capability.DELETE_RECORD,
        Capability.VERIFY, Capability.REVOKE_ACCESS,
    })

    def __init__(self, token: str, *, write_guard=None, transport: Transport | None = None, sleeper=time.sleep, clock=time.monotonic,
                 max_requests_per_minute: int = 120, max_retries: int = 2, max_sleep_seconds: float = 30.0):
        token = (token or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9_\-]{20,100}", token):
            raise AdapterError("auth", "the API token has an unexpected shape")
        self.__token = token
        self.write_guard = write_guard   # callable(operation, record, previous) -> context manager yielding a dict; None = writes refused
        self.transport = transport or Transport()
        self.sleeper, self.clock = sleeper, clock
        self.max_requests_per_minute, self.max_retries, self.max_sleep = max_requests_per_minute, max_retries, max_sleep_seconds
        self._sent: list[float] = []
        self._zone_ids: dict[str, str] = {}
        self.requests_made = 0

    def __repr__(self) -> str:
        return f"<CloudflareAdapter token={'revoked' if self.__token is None else 'set'} requests={self.requests_made}>"

    __str__ = __repr__

    def __getstate__(self):
        raise TypeError("the adapter holds a credential and cannot be pickled or serialised")

    # ---- plumbing ------------------------------------------------------------------------------------------------------------
    def _budget(self) -> None:
        now = self.clock()
        self._sent = [t for t in self._sent if now - t < 60]
        if len(self._sent) >= self.max_requests_per_minute:
            wait = 60 - (now - self._sent[0])
            raise AdapterError("rate_limited", "local request budget exhausted", retry_after=max(1, int(wait) + 1))
        self._sent.append(now)

    def _call(self, method: str, path: str, *, query: dict | None = None, payload: dict | None = None) -> dict:
        if self.__token is None:
            raise AdapterError("auth", "access was revoked; create a new adapter with a new token")
        full = API_PREFIX + path + (("?" + urlencode(query)) if query else "")
        body = json.dumps(payload, separators=(",", ":")).encode() if payload is not None else None
        headers = {"Authorization": f"Bearer {self.__token}", "Accept": "application/json", "User-Agent": "RastiSi-DNS-adapter/1"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        attempt = 0
        while True:
            attempt += 1
            self._budget()
            self.requests_made += 1
            try:
                status, response_headers, data = self.transport.request(method, full, headers, body)
            except AdapterError as exc:
                if method == "GET" and attempt <= self.max_retries and exc.category == "outage":
                    self._backoff(attempt, None)
                    continue
                raise
            if status == 429:
                retry_after = self._retry_after(response_headers)
                if attempt <= self.max_retries and retry_after is not None and retry_after <= self.max_sleep:
                    self.sleeper(retry_after)
                    continue  # the provider did not process a 429: safe to repeat even a write
                raise AdapterError("rate_limited", "the provider is rate limiting this token", retry_after=int(retry_after or 60))
            if status >= 500:
                if method == "GET" and attempt <= self.max_retries:
                    self._backoff(attempt, None)
                    continue
                raise AdapterError("outage", f"provider error {status}")
            return self._parse(status, data)

    def _backoff(self, attempt: int, retry_after) -> None:
        self.sleeper(min(self.max_sleep, 0.5 * (2 ** (attempt - 1))))

    @staticmethod
    def _retry_after(headers: dict):
        value = headers.get("retry-after")
        try:
            return max(0, int(float(value))) if value is not None else None
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _parse(status: int, data: bytes) -> dict:
        if len(data) > MAX_BODY_BYTES:
            raise AdapterError("invalid", "the provider response was too large")
        try:
            doc = json.loads(data.decode("utf-8")) if data else {}
        except (UnicodeDecodeError, ValueError):
            raise AdapterError("outage" if status >= 500 else "invalid", "the provider response was not valid JSON") from None
        if not isinstance(doc, dict):
            raise AdapterError("invalid", "unexpected response shape")
        if 200 <= status < 300 and doc.get("success", True) is not False:
            return doc
        errors = doc.get("errors") if isinstance(doc.get("errors"), list) else []
        first = errors[0] if errors and isinstance(errors[0], dict) else {}
        code = str(first.get("code", ""))[:12]
        text = re.sub(r"[^\w\s.,:;()/'\-]", "", str(first.get("message", "")))[:120]
        if status in (401, 403) or code in ("10000", "9109", "9103"):
            category = "auth"
        elif status == 404:
            category = "not_found"
        elif status in (409,) or code in ("81057", "81058", "81053"):
            category = "conflict"
        elif status in (400, 422):
            category = "invalid"
        else:
            category = "unknown"
        raise AdapterError(category, f"provider code {code or status}: {text}".strip())

    # ---- identity and zone ---------------------------------------------------------------------------------------------------
    def verify_token(self) -> bool:
        """True only for an ACTIVE token. Says nothing about which zones it can edit: ``find_zone`` proves that."""
        result = self._call("GET", "/user/tokens/verify").get("result") or {}
        return result.get("status") == "active"

    def find_zone(self, hostname: str) -> str:
        """The zone (registrable name) that contains ``hostname`` AND that this token can see. Raises ``not_found`` otherwise."""
        name = (hostname or "").lower().rstrip(".")
        if not _HOSTNAME.match(name):
            raise AdapterError("invalid", "not a valid host name")
        labels = name.split(".")
        for start in range(0, max(1, len(labels) - 1)):
            candidate = ".".join(labels[start:])
            if not _ZONE_NAME.match(candidate):
                continue
            if candidate in self._zone_ids:
                return candidate
            result = self._call("GET", "/zones", query={"name": candidate, "per_page": 1}).get("result") or []
            if result and isinstance(result[0], dict) and _ID.match(str(result[0].get("id", ""))) and str(result[0].get("name", "")).lower() == candidate:
                self._zone_ids[candidate] = result[0]["id"]
                return candidate
        raise AdapterError("not_found", "this token cannot see a zone that contains the domain")

    def _zone_id(self, zone: str) -> str:
        zone = (zone or "").lower().rstrip(".")
        if zone not in self._zone_ids:
            self.find_zone(zone)
        if zone not in self._zone_ids:
            raise AdapterError("not_found", "unknown zone for this token")
        return self._zone_ids[zone]

    # ---- records -------------------------------------------------------------------------------------------------------------
    @staticmethod
    def _from_api(item: dict) -> DnsRecord:
        rtype = str(item.get("type", "")).upper()
        content = canonical_value(rtype, str(item.get("content", "")))
        proxied = item.get("proxied") if isinstance(item.get("proxied"), bool) else None
        comment = item.get("comment") if isinstance(item.get("comment"), str) else None
        raw_ttl = item.get("ttl")
        ttl = 1 if raw_ttl in (None, "", 0, 1) else int(raw_ttl)
        return DnsRecord(
            rtype,
            canonical_name(str(item.get("name", ""))),
            content,
            ttl,
            str(item.get("id", "")),
            proxied=proxied,
            comment=comment,
        )

    def list_records(self, zone: str) -> list[DnsRecord]:
        zone_id, out = self._zone_id(zone), []
        pages, seen = None, set()
        for page in range(1, MAX_PAGES + 1):
            doc = self._call("GET", f"/zones/{zone_id}/dns_records", query={"page": page, "per_page": PAGE_SIZE})
            info, items = doc.get("result_info"), doc.get("result")
            if (not isinstance(info, dict) or not isinstance(items, list) or info.get("page") != page
                    or type(info.get("total_pages")) is not int or info["total_pages"] < page
                    or (pages is not None and pages != info["total_pages"])
                    or info.get("count", len(items)) != len(items)):
                raise AdapterError("invalid", "incomplete zone listing")
            pages = info["total_pages"]
            for item in items:
                if (not isinstance(item, dict) or not _ID.fullmatch(str(item.get("id", "")))
                        or item["id"] in seen or not item.get("type") or not item.get("name")
                        or not isinstance(item.get("content"), str) or type(item.get("ttl")) is not int
                        or item["ttl"] <= 0 or not isinstance(item.get("comment"), (str, type(None)))
                        or not isinstance(item.get("proxied"), (bool, type(None)))):
                    raise AdapterError("invalid", "incomplete zone record")
                seen.add(item["id"])
                out.append(self._from_api(item))
            if page == pages:
                if info.get("total_count", len(out)) != len(out):
                    raise AdapterError("invalid", "zone record count changed")
                break
        else:
            raise AdapterError("invalid", "the zone has more records than this adapter will read")
        return out

    def _guard_write(self, operation: str, record: DnsRecord, previous: DnsRecord | None = None):
        """The context manager every write runs in. Raises before anything is sent when the record is not writable or no guard exists."""
        rtype = record.type.upper()
        if rtype not in WRITABLE_TYPES or is_protected(record):
            raise AdapterError("invalid", f"refusing to write a {rtype} record")
        if self.write_guard is None:
            raise AdapterError("auth", "writes are refused: no authorization guard is configured for this adapter")
        return self.write_guard(operation, record, previous)

    def _read_one(self, zone_id: str, record_id: str) -> DnsRecord:
        item = self._call("GET", f"/zones/{zone_id}/dns_records/{quote(record_id, safe='')}").get("result")
        if not isinstance(item, dict) or str(item.get("id", "")) != record_id:
            raise AdapterError("invalid", "the provider returned a different record than the one asked for")
        return self._from_api(item)

    def _check_identity(
        self,
        zone_id: str,
        record: DnsRecord,
        *,
        expected_value: str | None,
        expected_proxied: bool | None = None,
        expected_ttl: int | None = None,
        expected_comment: str | None = None,
        check_comment: bool = False,
    ) -> DnsRecord:
        live = self._read_one(zone_id, record.record_id)
        if live.type.upper() != record.type.upper() or canonical_name(live.name) != canonical_name(record.name):
            raise AdapterError("conflict", "the record at this id is not the one that was planned")
        if expected_value is not None and canonical_value(live.type, live.value) != canonical_value(record.type, expected_value):
            raise AdapterError("conflict", "the record was changed independently; reconcile it instead of overwriting")
        if expected_proxied is not None and live.proxied != expected_proxied:
            raise AdapterError("conflict", "the record proxy setting was changed independently; reconcile it instead of overwriting")
        if expected_ttl is not None and live.ttl != expected_ttl:
            raise AdapterError("conflict", "the record TTL was changed independently; reconcile it instead of overwriting")
        if check_comment and (live.comment or None) != (expected_comment or None):
            raise AdapterError("conflict", "the record comment was changed independently; reconcile it instead of overwriting")
        return live

    @staticmethod
    def _body(record: DnsRecord, *, live: DnsRecord | None = None, is_create: bool = True) -> dict:
        rtype = record.type.upper()
        raw_ttl = record.ttl if record.ttl is not None else (live.ttl if live is not None else 300)
        ttl = 1 if int(raw_ttl) == 1 else max(60, int(raw_ttl))
        body: dict = {
            "type": rtype,
            "name": canonical_name(record.name),
            "content": canonical_value(rtype, record.value),
            "ttl": ttl,
        }
        if rtype in ("A", "AAAA", "CNAME"):
            if record.proxied is not None:
                body["proxied"] = bool(record.proxied)
            elif live is not None and live.proxied is not None:
                body["proxied"] = bool(live.proxied)
            elif is_create:
                body["proxied"] = False  # DNS-only default on create when unspecified
        if record.comment is not None:
            body["comment"] = record.comment
        elif live is not None and live.comment is not None:
            body["comment"] = live.comment
        return body

    def create_record(self, zone: str, record: DnsRecord) -> DnsRecord:
        with self._guard_write("create", record) as written:
            item = self._call("POST", f"/zones/{self._zone_id(zone)}/dns_records", payload=self._body(record, is_create=True)).get("result")
            if not isinstance(item, dict) or not _ID.match(str(item.get("id", ""))):
                raise AdapterError("invalid", "the provider did not return the created record")
            rec_out = self._from_api(item)
            written["record_id"] = rec_out.record_id
            written["ttl"] = rec_out.ttl
            written["proxied"] = rec_out.proxied
            written["comment"] = rec_out.comment
            return rec_out

    def update_record(self, zone: str, record: DnsRecord, previous: DnsRecord | None = None) -> DnsRecord:
        with self._guard_write("update", record, previous) as written:
            if not _ID.match(record.record_id or ""):
                raise AdapterError("invalid", "a record id is required to update")
            zone_id = self._zone_id(zone)
            live = self._check_identity(
                zone_id,
                record,
                expected_value=previous.value if previous is not None else None,
                expected_proxied=previous.proxied if previous is not None else None,
                expected_ttl=previous.ttl if previous is not None else None,
                expected_comment=previous.comment if previous is not None else None,
                check_comment=previous is not None,
            )
            body = self._body(record, live=live, is_create=False)
            patch: dict = {"content": body["content"], "ttl": body["ttl"]}
            if "proxied" in body:
                patch["proxied"] = body["proxied"]
            if "comment" in body:
                patch["comment"] = body["comment"]
            item = self._call("PATCH", f"/zones/{zone_id}/dns_records/{quote(record.record_id, safe='')}", payload=patch).get("result")
            if not isinstance(item, dict):
                raise AdapterError("invalid", "the provider did not return the updated record")
            rec_out = self._from_api(item)
            written["record_id"] = rec_out.record_id
            written["ttl"] = rec_out.ttl
            written["proxied"] = rec_out.proxied
            written["comment"] = rec_out.comment
            return rec_out

    def delete_record(self, zone: str, record: DnsRecord) -> None:
        with self._guard_write("delete", record) as written:
            if not _ID.match(record.record_id or ""):
                raise AdapterError("invalid", "a record id is required to delete")
            zone_id = self._zone_id(zone)
            self._check_identity(
                zone_id,
                record,
                expected_value=record.value,
                expected_proxied=record.proxied,
                expected_ttl=record.ttl,
                expected_comment=record.comment,
                check_comment=True,
            )
            self._call("DELETE", f"/zones/{zone_id}/dns_records/{quote(record.record_id, safe='')}")
            written["record_id"] = record.record_id

    def revoke_access(self) -> None:
        """Forget the credential. (Revoking the token itself is the merchant's action in their Cloudflare dashboard: a DNS-edit token
        cannot and should not be allowed to delete itself.)"""
        self.__token = None
        self._zone_ids.clear()
