"""Deterministic SIMULATED DNS and HTTPS answers for the local preview (``RASTISI_DNS_VERIFICATION_MODE=simulated``).

This module exists so the preview can walk the whole domain wizard without the internet, and so that what it shows is never mistaken for a real
DNS result:

* It is the ONLY source of simulated answers. It answers from a small JSON state file that a tester flips from another window
  (``tools/domain_qa/Set-FakeInternet.ps1``); it performs no network access of any kind.
* It is only reachable when ``apps.stores.services.dns_verification_mode.is_simulated()`` is true, which needs DEBUG on and a SQLite database
  (validated at start-up in ``shop_core.env_config.resolve_dns_verification_mode``). Production runs real DNS.
* Every message built from a simulated answer carries ``SIMULATION_PREFIX``.

Standard library only, so the command-line tool can import it without Django.

The TXT scenarios (one of them is active at a time; they are deterministic, never random):

``missing``      no TXT record exists at the verification name
``correct``      the TXT record exists with the value the platform issued
``wrong``        a TXT record exists at the name but its value differs
``pending``      the record has been published but is not visible yet (propagation in progress)
``unavailable``  the DNS resolver cannot be reached (no answer: this says nothing about the record)
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

TXT_MISSING = "missing"
TXT_CORRECT = "correct"
TXT_WRONG = "wrong"
TXT_PENDING = "pending"
TXT_UNAVAILABLE = "unavailable"
TXT_SCENARIOS = (TXT_MISSING, TXT_CORRECT, TXT_WRONG, TXT_PENDING, TXT_UNAVAILABLE)

#: what a tester sees about the active scenario (Persian: the screens are Persian)
TXT_LABELS = {
    TXT_MISSING: "رکورد TXT وجود ندارد",
    TXT_CORRECT: "رکورد TXT درست و موجود است",
    TXT_WRONG: "رکورد TXT وجود دارد اما مقدارش اشتباه است",
    TXT_PENDING: "رکورد منتشر شده اما هنوز دیده نمی‌شود (انتشار DNS در جریان است)",
    TXT_UNAVAILABLE: "سرویس DNS در دسترس نیست",
}

SIMULATION_PREFIX = "[پیش‌نمایش آزمایشی؛ هیچ جستجوی DNS واقعی انجام نشد] "
SIMULATION_BANNER = ("حالت پیش‌نمایش: نتیجهٔ بررسی از یک سناریوی شبیه‌سازی‌شده می‌آید، نه از DNS واقعی. "
                     "هیچ رکورد واقعی خوانده یا تغییر داده نمی‌شود و هیچ دامنهٔ واقعی به‌این‌وسیله تأیید نمی‌شود.")
SIMULATED_TARGET_NOTE = "این آدرس نمونه (محدودهٔ مستندات RFC 5737) فقط برای پیش‌نمایش است و هرگز مقصد اتصال واقعی نیست."

#: the documentation address used ONLY as the simulated ingress; never a real connection target
SIMULATED_A_TARGET = "203.0.113.10"
#: RFC 5737 / RFC 3849 documentation networks: never routable, never a real ingress
DOCUMENTATION_NETWORKS = ("192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24", "2001:db8::/32")

DEFAULTS = {"txt": TXT_MISSING, "routing": False, "tls": False}


def state_file() -> Path:
    return Path(os.environ.get("RASTISI_FAKE_INFRA_STATE") or Path(tempfile.gettempdir()) / "rastisi_fake_infra.json")


def normalize_txt(value) -> str:
    """Accepts the scenario names and the older on/off values (``True``/``"on"`` mean correct, ``False``/``"off"`` mean missing)."""
    if value in (True, "on", "true", "1"):
        return TXT_CORRECT
    if value in (False, None, "off", "false", "0", ""):
        return TXT_MISSING
    return value if value in TXT_SCENARIOS else TXT_MISSING


def read_state(path: Path | None = None) -> dict:
    try:
        raw = json.loads((path or state_file()).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = {}
    if not isinstance(raw, dict):
        raw = {}
    return {"txt": normalize_txt(raw.get("txt", DEFAULTS["txt"])), "routing": bool(raw.get("routing")), "tls": bool(raw.get("tls"))}


def write_state(state: dict, path: Path | None = None) -> None:
    clean = {"txt": normalize_txt(state.get("txt")), "routing": bool(state.get("routing")), "tls": bool(state.get("tls"))}
    (path or state_file()).write_text(json.dumps(clean), encoding="utf-8")


def txt_scenario() -> str:
    return read_state()["txt"]


def scenario_label(scenario: str | None = None) -> str:
    return TXT_LABELS[scenario or txt_scenario()]


def routing_connected() -> bool:
    return bool(read_state()["routing"])


def tls_ready() -> bool:
    return bool(read_state()["tls"])


def is_documentation_address(text: str) -> bool:
    """True for an address inside RFC 5737 / RFC 3849 documentation space. Never raises."""
    import ipaddress

    try:
        address = ipaddress.ip_address(str(text).strip())
    except ValueError:
        return False
    return any(address in ipaddress.ip_network(net) for net in DOCUMENTATION_NETWORKS if ipaddress.ip_network(net).version == address.version)
