"""QA-ONLY development server with SIMULATED DNS and HTTPS for the custom-domain flow, plus the command-line controls of the scenarios.

Why: the QA host names (``*.rastisi.localhost``, ``demo-shop.example.com``) are not real, so the real ownership / DNS / HTTPS checks can never
succeed there, and a QA run must not send real DNS or TLS requests. The application has an explicit, validated mode for this,
``RASTISI_DNS_VERIFICATION_MODE=simulated`` (see ``apps/stores/services/dns_verification_mode.py``): in it every ownership, routing and HTTPS
check answers from the deterministic scenario below, nothing touches the network, and every message that comes from a simulated answer says so.
This script only starts the normal Django development server in that mode and flips the scenario; it patches nothing.

Safety: the mode is refused at start-up unless DEBUG is on and the database is SQLite (``shop_core.env_config``), and this script refuses to
start in any other situation. Production never runs it.

    python tools/domain_qa/fake_infra_server.py runserver 127.0.0.1:8009     # start (uses the project's normal settings / SQLite db)
    python tools/domain_qa/fake_infra_server.py status                       # show the active scenario
    python tools/domain_qa/fake_infra_server.py set txt correct              # the TXT record exists with the right value
    python tools/domain_qa/fake_infra_server.py set txt missing|wrong|pending|unavailable
    python tools/domain_qa/fake_infra_server.py set txt on|off               # older spelling of correct / missing
    python tools/domain_qa/fake_infra_server.py set routing on               # the A record now points at RastiSi (simulated)
    python tools/domain_qa/fake_infra_server.py set tls on                   # HTTPS is ready (simulated)
    python tools/domain_qa/fake_infra_server.py reset                        # everything back to «TXT missing, nothing connected»

State file: ``$RASTISI_FAKE_INFRA_STATE`` or ``<temp dir>/rastisi_fake_infra.json`` (read on every check, so a running server follows it).
The simulated ingress address is 203.0.113.10 (documentation space, never a real connection target)."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from apps.stores.services import dns_simulation as sim  # noqa: E402  (standard library only: importing it needs no Django)

STATE_FILE = sim.state_file()
DEFAULTS = dict(sim.DEFAULTS)
FAKE_A_TARGET = sim.SIMULATED_A_TARGET


def read_state() -> dict:
    return sim.read_state(STATE_FILE)


def write_state(state: dict) -> None:
    sim.write_state(state, STATE_FILE)


def run_server(args: list[str]) -> None:
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "shop_core.settings")
    os.environ["RASTISI_DNS_VERIFICATION_MODE"] = "simulated"      # validated by the settings: DEBUG on and SQLite only
    os.environ.setdefault("RASTISI_FAKE_INFRA_STATE", str(STATE_FILE))
    import django

    django.setup()
    from django.conf import settings
    from django.core.management import call_command

    from apps.stores.services import dns_verification_mode

    if not settings.DEBUG or "sqlite" not in settings.DATABASES["default"]["ENGINE"] or not dns_verification_mode.is_simulated():
        raise SystemExit("refusing to start: this QA tool only runs with DEBUG on, a SQLite database and the simulated DNS mode")
    write_state(read_state())
    print(f"SIMULATED DNS/HTTPS active (state file: {STATE_FILE}); no real DNS or TLS request will be made.", flush=True)
    print(f"Active TXT scenario: {sim.txt_scenario()} - {sim.scenario_label()}", flush=True)
    call_command("runserver", *(args or ["127.0.0.1:8000"]), "--noreload")


def main(argv: list[str]) -> int:
    command = argv[0] if argv else "status"
    if command == "runserver":
        run_server(argv[1:])
    elif command == "status":
        state = read_state()
        print(json.dumps({**state, "txt_label": sim.scenario_label(state["txt"])}, indent=2, ensure_ascii=False))
    elif command == "reset":
        write_state(dict(DEFAULTS))
        print(json.dumps(read_state()))
    elif command == "set" and len(argv) == 3 and argv[1] == "txt" and (argv[2] in sim.TXT_SCENARIOS or argv[2] in ("on", "off")):
        state = read_state()
        state["txt"] = sim.normalize_txt(argv[2])
        write_state(state)
        print(json.dumps(read_state()))
    elif command == "set" and len(argv) == 3 and argv[1] in ("routing", "tls") and argv[2] in ("on", "off"):
        state = read_state()
        state[argv[1]] = argv[2] == "on"
        write_state(state)
        print(json.dumps(read_state()))
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
