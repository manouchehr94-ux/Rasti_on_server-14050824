"""Audited alert notification delivery for the RastiSi Operations & Release Center.

Delivers operational alerts via configured Django email (``OpsAutomationConfig.alert_email``)
and/or webhook (``OpsAutomationConfig.alert_webhook_url``), with:
- Automatic suppression of external network calls in ``local_preview`` mode.
- Secret redaction on all outbound payloads and recorded delivery details.
- Explicit delivery status stored on ``OpsAlert`` (never silently swallowed).
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any

from django.conf import settings
from django.core.mail import send_mail

from apps.ops_center.models import OpsAlert, OpsAutomationConfig


def _redact(text: str) -> str:
    from apps.ops_center.services import engine_adapter as engine

    return engine.sanitize_log(text or "")


def deliver_alert_notification(alert: OpsAlert, *, config: OpsAutomationConfig | None = None) -> dict[str, Any]:
    """Attempt audited notification delivery for ``alert`` and record status on the alert."""
    from apps.ops_center.services import engine_adapter as engine

    cfg = config or OpsAutomationConfig.get_solo()
    mode = engine.get_ops_mode()

    if mode == "local_preview":
        status = "local_preview_suppressed"
        detail = "ارسال اعلان بیرونی در حالت پیش‌نمایش محلی به‌صورت امن غیرفعال است."
        alert.notification_status = status
        alert.notification_detail = detail[:255]
        alert.save(update_fields=["notification_status", "notification_detail"])
        return {"ok": True, "status": status, "detail": detail}

    email_to = (cfg.alert_email or "").strip()
    webhook_url = (cfg.alert_webhook_url or "").strip()
    if not email_to and not webhook_url:
        status = "not_configured"
        detail = "هیچ ایمیل یا وب‌هوک اعلانی پیکربندی نشده است."
        alert.notification_status = status
        alert.notification_detail = detail[:255]
        alert.save(update_fields=["notification_status", "notification_detail"])
        return {"ok": True, "status": status, "detail": detail}

    channels_ok: list[str] = []
    channels_err: list[str] = []

    if email_to:
        try:
            subject = f"[RastiSi Ops][{alert.severity.upper()}] {_redact(alert.title)[:120]}"
            body = (
                f"کد هشدار: {alert.code or '-'}\n"
                f"سطح: {alert.get_severity_display()}\n"
                f"منبع: {alert.get_source_display()}\n"
                f"عنوان: {_redact(alert.title)}\n\n"
                f"جزئیات:\n{_redact(alert.detail)}\n"
            )
            send_mail(
                subject=subject,
                message=body,
                from_email=getattr(settings, "DEFAULT_FROM_EMAIL", "ops@rastisi.ir"),
                recipient_list=[email_to],
                fail_silently=False,
            )
            channels_ok.append(f"email:{email_to}")
        except Exception as exc:  # noqa: BLE001
            channels_err.append(f"email_error:{_redact(str(exc))[:100]}")

    if webhook_url:
        try:
            payload = json.dumps(
                {
                    "alert_id": alert.pk,
                    "code": alert.code,
                    "severity": alert.severity,
                    "source": alert.source,
                    "title": _redact(alert.title),
                    "detail": _redact(alert.detail)[:500],
                    "status": alert.status,
                },
                ensure_ascii=False,
            ).encode("utf-8")
            req = urllib.request.Request(
                webhook_url,
                data=payload,
                method="POST",
                headers={
                    "Content-Type": "application/json; charset=utf-8",
                    "User-Agent": "RastiSi-OpsCenter/1.0",
                },
            )
            with urllib.request.urlopen(req, timeout=8) as resp:
                if 200 <= resp.status < 300:
                    channels_ok.append("webhook:ok")
                else:
                    channels_err.append(f"webhook_http_{resp.status}")
        except Exception as exc:  # noqa: BLE001
            channels_err.append(f"webhook_error:{_redact(str(exc))[:100]}")

    if channels_err and not channels_ok:
        status = "failed"
    elif channels_err and channels_ok:
        status = "partial"
    else:
        status = "sent"
    detail = _redact(" | ".join(channels_ok + channels_err))[:255]
    alert.notification_status = status
    alert.notification_detail = detail
    alert.save(update_fields=["notification_status", "notification_detail"])
    return {"ok": status in ("sent", "partial"), "status": status, "detail": detail}
