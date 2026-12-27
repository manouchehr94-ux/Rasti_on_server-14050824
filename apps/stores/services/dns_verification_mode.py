"""Which kind of DNS verification this process performs: REAL or SIMULATED.

* ``real`` (the default and the only production mode): ownership, routing and HTTPS checks query the actual DNS and the actual host.
* ``simulated`` (``RASTISI_DNS_VERIFICATION_MODE=simulated``): answers come from ``dns_simulation`` and nothing touches the network. Start-up
  refuses this mode unless DEBUG is on and the database is SQLite (``shop_core.env_config.resolve_dns_verification_mode``), and this module
  repeats the DEBUG condition at run time, so a misconfigured production process falls back to REAL DNS (fail closed), never to a simulation.

Every place that must not mix the two asks ``is_simulated()``; nothing else decides.
"""

from django.conf import settings

REAL = "real"
SIMULATED = "simulated"


def current_mode() -> str:
    if getattr(settings, "RASTISI_DNS_VERIFICATION_MODE", REAL) == SIMULATED and getattr(settings, "DEBUG", False):
        return SIMULATED
    return REAL


def is_simulated() -> bool:
    return current_mode() == SIMULATED
