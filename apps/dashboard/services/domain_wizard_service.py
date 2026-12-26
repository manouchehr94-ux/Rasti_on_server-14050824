"""The customer's step-by-step domain wizard inside the merchant panel (Phase 4): pure presentation, no network, no state change.

Everything shown here is derived from data the platform already holds: the ``StoreDomain`` statuses, the ``DomainInfrastructure`` row
and the last snapshot written by the DNS monitor (``dns_last_summary``). A page render therefore never performs a DNS lookup, never
touches the edge and cannot be used to probe third-party domains. It only reuses ``domain_customer_plan`` (the minimum external DNS
actions) and ``dns_providers`` (honest provider identification), so the merchant, the operations center and the monitor agree.

Honesty rules, each covered by tests:
* a provider is named as a fact only for a HIGH detection; a MEDIUM one is "appears to be"; a LOW one (owner-reported evidence) is never
  shown to a customer at all;
* there is no provider-specific guide unless a verified one exists, and the page says that the generic guide is being shown;
* a failure of this module must never break the page: ``build`` returns ``None`` and the legacy block renders.
"""

from __future__ import annotations

import logging
from datetime import datetime

from django.conf import settings
from django.utils import timezone

from apps.stores.models import DomainInfrastructure, StoreDomain
from apps.stores.services import dns_diagnostics as dd
from apps.stores.services import domain_customer_plan as plan_mod
from apps.stores.services import dns_providers

logger = logging.getLogger(__name__)

V = StoreDomain.VerificationStatus
ACTION_LABEL = {"create": "ایجاد رکورد", "update": "اصلاح رکورد", "remove": "حذف رکورد"}
ACTION_TONE = {"create": "info", "update": "warn", "remove": "danger"}


def _strings(value, limit: int = 8) -> tuple:
    """A bounded tuple of strings from a stored JSON value; anything that is not a list is treated as empty."""
    if not isinstance(value, (list, tuple)):
        return ()
    return tuple(str(v) for v in value[:limit])


def discovery_from_summary(summary: dict | None, hostname: str) -> dd.DomainDiscovery | None:
    """Rebuild the few fields the plan needs from the monitor's stored snapshot. ``None`` when the domain was never checked."""
    if not summary or not isinstance(summary, dict) or "zone" not in summary:
        return None
    ns = _strings(summary.get("ns"))
    return dd.DomainDiscovery(
        hostname=hostname, zone=str(summary.get("zone") or ""), ns_names=ns,
        terminal_a=_strings(summary.get("a")), terminal_aaaa=_strings(summary.get("aaaa")), cname_chain=_strings(summary.get("cname")),
        signed=bool(summary.get("signed")), provider=dns_providers.identify(ns),
    )


def issues_from_summary(summary: dict | None) -> list:
    out = []
    raw = (summary or {}).get("issues")
    for item in raw if isinstance(raw, list) else []:
        try:
            out.append(dd.DnsIssue(str(item["code"]), str(item.get("severity", "info"))))
        except (KeyError, TypeError):
            continue
    return out


def _stepper(domain: StoreDomain) -> list[dict]:
    verified = domain.ownership_proved
    connected = domain.routing_status == StoreDomain.RoutingStatus.CONNECTED and domain.tls_status == StoreDomain.TlsStatus.READY
    active = bool(domain.is_primary and verified)
    marks = [
        ("ثبت دامنه", "done"),
        ("تأیید مالکیت", "done" if verified else "current"),
        ("اتصال و گواهی امن", "done" if connected else ("current" if verified else "todo")),
        ("تأیید نهایی", "done" if active else ("current" if verified and connected else "todo")),
    ]
    labels = {"done": "انجام شد", "current": "مرحله فعلی", "todo": "بعداً"}
    return [{"n": i + 1, "title": title, "state": state, "state_label": labels[state]} for i, (title, state) in enumerate(marks)]


def _provider_note(provider: dns_providers.ProviderGuess) -> dict:
    """Customer-safe provider statement. LOW (owner-reported) evidence is never shown; MEDIUM is phrased as a probability."""
    if provider.code and provider.is_verified_fact:
        return {"certainty": "fact", "text": f"DNS دامنه شما نزد «{provider.name_fa}» مدیریت می‌شود."}
    if provider.code and provider.confidence == dns_providers.MEDIUM and not provider.mixed:
        return {"certainty": "likely", "text": f"به نظر می‌رسد DNS دامنه شما نزد «{provider.name_fa}» است؛ اگر این‌طور نیست، راهنمای عمومی زیر همچنان درست است."}
    return {"certainty": "none", "text": ""}


def dns_mode_info() -> dict:
    """What the person must be told about HOW «بررسی وضعیت» checks in this process, so the button never over-promises:

    * real DNS and the background monitor on: nothing special to say;
    * real DNS, monitor off: the button is the only check, and it asks the real DNS at that moment;
    * simulated preview: the answer is a simulated scenario, NOT the real DNS, and the active scenario is named.
    """
    from apps.stores.services import dns_simulation, dns_verification_mode
    from apps.stores.services.connection_targets import load_connection_targets

    automatic = bool(getattr(settings, "RASTISI_DNS_MONITOR_ENABLED", False))
    if dns_verification_mode.is_simulated():
        scenario = dns_simulation.txt_scenario()
        return {
            "simulated": True, "automatic": False, "scenario": scenario, "scenario_label": dns_simulation.scenario_label(scenario),
            "banner": dns_simulation.SIMULATION_BANNER,
            "check_note": "در پیش‌نمایش بررسی خودکار اجرا نمی‌شود و دکمهٔ «بررسی وضعیت» DNS واقعی را نمی‌پرسد؛ نتیجهٔ سناریوی شبیه‌سازی‌شدهٔ فعال را نشان می‌دهد.",
            "target_note": dns_simulation.SIMULATED_TARGET_NOTE if load_connection_targets().simulated else "",
        }
    return {
        "simulated": False, "automatic": automatic, "scenario": "", "scenario_label": "", "banner": "", "target_note": "",
        "check_note": "" if automatic else "بررسی خودکار در این محیط فعال نیست. دکمهٔ «بررسی وضعیت» فقط در لحظهٔ فشردن، DNS را یک بار می‌پرسد و خودش بعداً دوباره بررسی نمی‌کند.",
    }


def _timing(infra: DomainInfrastructure | None, now: datetime) -> dict:
    automatic = bool(getattr(settings, "RASTISI_DNS_MONITOR_ENABLED", False))
    out = {"automatic": automatic, "last_checked_at": None, "next_check_at": None, "expired": False, "attempts": 0}
    if infra is None:
        return out
    out["last_checked_at"] = infra.dns_last_checked_at
    out["attempts"] = infra.dns_check_attempts
    if infra.dns_monitor_state == "waiting" and infra.dns_next_check_at:
        out["next_check_at"] = infra.dns_next_check_at if infra.dns_next_check_at > now else now
    out["expired"] = infra.dns_monitor_state == "expired"
    return out


def build(domain: StoreDomain, *, can_manage: bool, now: datetime | None = None) -> dict | None:
    """Everything the wizard block needs for one custom domain, or ``None`` if it cannot be computed (the page then falls back)."""
    try:
        now = now or timezone.now()
        infra = DomainInfrastructure.objects.filter(domain=domain).first()
        summary = infra.dns_last_summary if infra else {}
        discovery = discovery_from_summary(summary, domain.hostname)
        issues = issues_from_summary(summary)
        timing = _timing(infra, now)
        state = plan_mod.customer_state(domain, infra, issues, monitor_expired=timing["expired"], discovered=discovery is not None)
        plan = plan_mod.build_connection_plan(domain, discovery, issues)
        # progressive disclosure: one step at a time, ownership before routing
        pending = [s for s in plan.steps if s.status != "ok"]
        if not domain.ownership_proved:
            pending = [s for s in pending if s.key == "ownership"]  # the routing record is not asked for before ownership is proven
        current = pending[0] if pending else None
        steps_view = []
        if current is not None and can_manage:
            steps_view.append({
                "key": current.key, "title": current.title, "status": current.status,
                "records": [{
                    "action": r.action, "action_label": ACTION_LABEL.get(r.action, ""), "tone": ACTION_TONE.get(r.action, "info"),
                    "type": r.type, "host": r.host, "host_full": r.host_full, "value": r.value, "replaces": r.replaces,
                    "note": r.note, "ttl_note": r.ttl_note,
                } for r in current.records],
                "conflict": current.status == "conflict",
            })
        provider = _provider_note(discovery.provider) if discovery is not None else {"certainty": "none", "text": ""}
        return {
            "state": {"code": state.code, "title": state.title, "detail": state.detail, "action_required": state.action_required,
                      "offer_assistance": state.offer_assistance},
            "stepper": _stepper(domain),
            "steps": steps_view,
            "has_records": any(s["records"] for s in steps_view),
            "guide": {"title": plan.guide_title, "lines": plan.guide_lines, "provider_specific": plan.guide_is_provider_specific,
                      "note": "" if plan.guide_is_provider_specific else "راهنمای اختصاصی برای این سرویس هنوز تأیید نشده؛ راهنمای عمومی نمایش داده می‌شود."},
            "provider": provider,
            "name_server_note": plan.name_server_note,
            "platform_error": plan.platform_error,
            "timing": timing,
            "collapsed": state.code == "active",
            "can_manage": can_manage,
            "problems": [i.customer_message for i in issues if i.severity in ("error", "warning")][:3] if can_manage else [],
            "assist": _safe_assist(domain, can_manage=can_manage, offer=state.offer_assistance),
            "provider_guide": _provider_guide(domain, infra, discovery, steps_view, can_manage=can_manage),
        }
    except Exception:  # noqa: BLE001 - presentation must never take the settings page down
        logger.exception("domain wizard could not be built for domain %s", getattr(domain, "pk", None))
        return None


def _provider_guide(domain, infra, discovery, steps_view, *, can_manage: bool) -> dict | None:
    """The provider-specific guide for the current step. The customer's own choice wins over detection; a LOW (owner-reported) detection is
    never used; a provider without a verified guide gets the generic steps and says so (``domain_provider_guides``). Automation is never
    offered here: it is not available to customers until a provider has been verified against a real zone."""
    if not can_manage:
        return None
    try:
        from apps.stores.services import domain_provider_guides as guides

        provider = discovery.provider if discovery is not None else dns_providers.UNKNOWN
        records = steps_view[0]["records"] if steps_view else []
        return guides.build_view(
            hostname=domain.hostname, customer_choice=(infra.customer_provider_code if infra else ""), detected_code=provider.code,
            detected_confidence=provider.confidence, records=records,
        )
    except Exception:  # noqa: BLE001 - an optional guide must never take the wizard down
        logger.exception("provider guide could not be built for domain %s", getattr(domain, "pk", None))
        return None


def assist_view(domain: StoreDomain, *, can_manage: bool, offer: bool) -> dict | None:
    """The assisted-connection panel: the active (or latest) request with its conversation, or the request form when help is offered."""
    from apps.stores.models import DomainAssistRequest
    from apps.stores.services import domain_assist_service as assist

    from apps.stores.services import domain_provider_connection as conn

    req = assist.latest_request(domain)
    active = req is not None and req.status in DomainAssistRequest.ACTIVE_STATUSES
    recovery_items = assist.historical_recovery_items(domain)
    offer = offer or (not domain.is_primary and not domain.retired_at and not domain.released_at)
    if req is None and not recovery_items and not (offer and can_manage):
        return None
    if req is not None and not active and not (offer and can_manage):
        return {
            "request": req, "active": False, "messages": list(req.messages.all()[:30]), "can_request": False, "methods": [],
            "revocation_pending": bool(can_manage and req.external_access == DomainAssistRequest.ExternalAccess.REVOCATION_REQUIRED), "last_closed": req,
            "recovery_items": recovery_items,
        }
    available = [code for code in conn.REQUEST_ADAPTERS if conn.automation_available(code)]
    methods = [
        {"value": DomainAssistRequest.Method.DELEGATED_ACCESS.value, "label": DomainAssistRequest.Method.DELEGATED_ACCESS.label,
         "hint": "پیشنهاد اول: شما در سرویس DNS خودتان به یک کاربر راستیسی دسترسی محدود می‌دهید و هر زمان بخواهید آن را برمی‌دارید."},
        {"value": DomainAssistRequest.Method.SCOPED_API.value, "label": DomainAssistRequest.Method.SCOPED_API.label,
         "disabled": not available,
         "hint": ("اجرای خودکار با تأیید شما و دسترسی محدود برای " + "، ".join(available)) if available else
                 "این روش فعلاً فعال نیست. از راهنمای دستی یا کمک کارشناس استفاده کنید."},
        {"value": DomainAssistRequest.Method.SCREEN_SESSION.value, "label": DomainAssistRequest.Method.SCREEN_SESSION.label,
         "hint": "یک کارشناس در تماس تصویری شما را قدم‌به‌قدم راهنمایی می‌کند؛ خودتان وارد حساب می‌شوید."},
    ]
    return {
        "zone": assist.approved_zone_for(domain) if active and not req.approved_zone else "",
        **({"verified_providers": conn.available_for(req)} if active and can_manage else {}),
        "request": req if active else None, "active": active, "messages": list(req.messages.all()[:60]) if active else [],
        "can_request": bool(offer and can_manage and not active), "methods": methods, "last_closed": req if (req is not None and not active) else None,
        # a closed request whose external access (a delegated user, a token, a screen share) the customer has not yet confirmed removing
        "revocation_pending": bool(req is not None and not active and req.external_access == DomainAssistRequest.ExternalAccess.REVOCATION_REQUIRED and can_manage),
        "recovery_items": recovery_items,
    }


def _safe_assist(domain, *, can_manage: bool, offer: bool):
    try:
        return assist_view(domain, can_manage=can_manage, offer=offer)
    except Exception:  # noqa: BLE001 - the optional help panel must never take the wizard down
        logger.exception("assist panel could not be built for domain %s", getattr(domain, "pk", None))
        return None


def _next_action_for(state_code: str, *, suspended_reason: str = "") -> str:
    if suspended_reason == "disconnected":
        return "reconnect"
    return {
        "request_received": "verify_ownership",
        "awaiting_confirmation": "wait_propagation",
        "action_required": "configure_dns",
        "checking": "wait_propagation",
        "preparing_domain": "wait_ssl",
        "preparing_secure": "wait_ssl",
        "ready_for_confirmation": "confirm_activation",
        "active": "none",
        "degraded": "contact_support",
        "resolving_problem": "wait_ssl",
        "support_required": "contact_support",
    }.get(state_code, "none")


def contract_payload(domain: StoreDomain, *, can_manage: bool = False, now: datetime | None = None) -> dict:
    """Canonical backend state/action contract for UX frontends: no DNS lookup, no credentials."""
    from apps.stores.services import dns_verification_mode
    from apps.stores.services import domain_provider_connection as provider_conn

    now = now or timezone.now()
    infra = DomainInfrastructure.objects.filter(domain=domain).first()
    wizard = build(domain, can_manage=can_manage, now=now) or {}
    timing = wizard.get("timing") or {}
    state_code = (wizard.get("state") or {}).get("code", "")
    suspended = bool(infra and infra.suspended_at is not None)
    suspended_reason = infra.suspension_reason if infra else ""
    summary = (infra.dns_last_summary or {}) if infra else {}
    steps = wizard.get("steps") or []
    truly_active = bool(
        state_code == "active"
        and domain.is_primary
        and domain.ownership_proved
        and domain.retired_at is None
        and not suspended
        and (domain.tls_certificate_expires_at is None or domain.tls_certificate_expires_at > now)
        and (infra is None or (
            infra.health_state not in ("down", "degraded")
            and infra.state not in (
                DomainInfrastructure.State.FAILED,
                DomainInfrastructure.State.REMOVING,
                DomainInfrastructure.State.REMOVED,
            )
        ))
    )
    return {
        "state": state_code,
        "next_action": _next_action_for(state_code, suspended_reason=suspended_reason),
        "verification": domain.verification_status,
        "routing": domain.routing_status,
        "tls": domain.tls_status,
        "active": truly_active,
        "suspended": suspended,
        "suspension_reason": suspended_reason,
        "health_state": infra.health_state if infra else "",
        "edge_cleanup_pending": bool(summary.get("pending_edge_cleanup")),
        "simulated": dns_verification_mode.is_simulated(),
        "records": steps[0]["records"] if (can_manage and steps) else [],
        "can_cancel": bool(not domain.ownership_proved and not domain.is_primary and domain.released_at is None),
        "can_disconnect": bool(domain.ownership_proved and not suspended and domain.retired_at is None),
        "can_reconnect": bool(
            suspended and suspended_reason == "disconnected"
            and domain.ownership_proved
            and not summary.get("pending_edge_cleanup")
            and (infra is None or infra.state in (DomainInfrastructure.State.REMOVED, DomainInfrastructure.State.NOT_PROVISIONED))
        ),
        "can_activate": state_code == "ready_for_confirmation",
        "provider_capabilities": {"cloudflare": provider_conn.automation_status("cloudflare")},
        "last_checked_at": timing["last_checked_at"].isoformat() if timing.get("last_checked_at") else "",
        "next_check_at": timing["next_check_at"].isoformat() if timing.get("next_check_at") else "",
        "infra": infra.state if infra else "",
    }


def status_payload(domain: StoreDomain, *, now: datetime | None = None) -> dict:
    """Tiny JSON for the page's silent status polling: exact 8-key schema, no DNS lookup, no secrets."""
    full = contract_payload(domain, can_manage=False, now=now)
    return {k: full[k] for k in ("state", "verification", "routing", "tls", "active", "last_checked_at", "next_check_at", "infra")}
