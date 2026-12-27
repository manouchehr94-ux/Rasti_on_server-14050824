"""Verify that a hostname really serves THIS deployment for THIS store (D-08), before and after activation.

Uses only the shared safe-network boundary (``netsafe``): pinned public addresses, SNI + certificate verification, no redirects.
The proof is an HMAC over (hostname, store, nonce) served by ``DynamicHostAdmissionMiddleware``; it reveals nothing about the store.
"""

import hmac
import json
import secrets
from dataclasses import dataclass

from apps.stores.middleware import DOMAIN_CHECK_PATH, domain_identity_proof
from apps.stores.services import netsafe

OK = "ok"
UNREACHABLE = "unreachable"
REDIRECT = "redirect"
WRONG_STATUS = "wrong_status"
BAD_RESPONSE = "bad_response"
WRONG_STORE = "wrong_store"


@dataclass(frozen=True)
class IdentityResult:
    ok: bool
    code: str
    detail: str = ""  # operator-only

    @property
    def customer_message(self) -> str:
        return {
            OK: "اتصال دامنه به فروشگاه شما تأیید شد.",
            UNREACHABLE: "هنوز نمی‌توانیم از طریق این دامنه به فروشگاه شما برسیم؛ بررسی را خودکار ادامه می‌دهیم.",
            REDIRECT: "دامنه شما به نشانی دیگری هدایت می‌شود. تنظیم تغییر مسیر (Redirect) را در سرویس‌دهنده بررسی کنید.",
            WRONG_STATUS: "پاسخ دامنه هنوز درست نیست؛ بررسی را خودکار ادامه می‌دهیم.",
            BAD_RESPONSE: "پاسخ دامنه هنوز درست نیست؛ بررسی را خودکار ادامه می‌دهیم.",
            WRONG_STORE: "این دامنه به فروشگاه دیگری یا سرویس دیگری متصل است.",
        }[self.code]


def verify_storefront_identity(domain, policy: netsafe.ProbePolicy | None = None, *, nonce: str | None = None) -> IdentityResult:
    nonce = nonce or secrets.token_hex(16)
    result = netsafe.http_get(domain.hostname, f"{DOMAIN_CHECK_PATH}?nonce={nonce}", policy)
    if not result.ok:
        return IdentityResult(False, UNREACHABLE, result.category)
    if result.is_redirect:
        return IdentityResult(False, REDIRECT, result.headers.get("location", "")[:200])
    if result.status != 200:
        return IdentityResult(False, WRONG_STATUS, str(result.status))
    try:
        payload = json.loads(result.body.decode("utf-8"))
        proof = str(payload["proof"])
    except (UnicodeDecodeError, ValueError, KeyError, TypeError):
        return IdentityResult(False, BAD_RESPONSE, "not the expected JSON")
    expected = domain_identity_proof(domain.hostname, domain.store, nonce)
    if not hmac.compare_digest(proof.encode("utf-8"), expected.encode("utf-8")):
        return IdentityResult(False, WRONG_STORE, "proof mismatch")
    return IdentityResult(True, OK)
