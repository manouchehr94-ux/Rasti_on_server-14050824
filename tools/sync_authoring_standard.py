#!/usr/bin/env python3
"""Synchronize or verify RastiSi Authoring Standard & Capability Snapshot artifacts.

Usage:
  python3 tools/sync_authoring_standard.py --write
  python3 tools/sync_authoring_standard.py --check
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "shop_core.settings")

import django  # noqa: E402

django.setup()

from apps.storefront_builder.services import ai_manifest_import, authoring_contract  # noqa: E402

STANDARD_DIR = REPO_ROOT / "docs" / "standard"


def build_expected_files() -> dict[Path, str]:
    contract = authoring_contract.build_authoring_contract()
    snapshot = ai_manifest_import.build_capability_snapshot_v02()
    return {
        STANDARD_DIR / "RASTISI_TEMPLATE_AUTHORING_STANDARD_FA.md": authoring_contract.render_technical_standard_fa(contract),
        STANDARD_DIR / "RASTISI_TEMPLATE_AUTHORING_STANDARD_EN.md": authoring_contract.render_technical_standard_en(contract),
        STANDARD_DIR / "RASTISI_FRONTEND_DEVELOPER_GUIDE.md": authoring_contract.render_frontend_developer_guide(contract),
        STANDARD_DIR / "RASTISI_AI_MASTER_INSTRUCTION.md": authoring_contract.render_ai_master_instruction(scope="platform", lang="fa"),
        STANDARD_DIR / "authoring_capability_catalog.json": json.dumps(contract, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        STANDARD_DIR / "capability_snapshot_v02.json": json.dumps(snapshot, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Sync or check RastiSi Template Authoring Standard artifacts.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--write", action="store_true", help="Regenerate all standard artifacts from live engine registries.")
    group.add_argument("--check", action="store_true", help="Fail with non-zero exit if any artifact has drifted from live registries.")
    args = parser.parse_args()

    expected = build_expected_files()
    if args.write:
        STANDARD_DIR.mkdir(parents=True, exist_ok=True)
        for path, content in expected.items():
            path.write_text(content, encoding="utf-8")
            print(f"Wrote {path.relative_to(REPO_ROOT)}")
        return 0

    drifted = []
    for path, content in expected.items():
        if not path.exists():
            drifted.append(f"MISSING: {path.relative_to(REPO_ROOT)}")
        elif path.read_text(encoding="utf-8") != content:
            drifted.append(f"DRIFTED: {path.relative_to(REPO_ROOT)}")
    if drifted:
        print("Authoring standard drift detected! Run `python3 tools/sync_authoring_standard.py --write`:")
        for item in drifted:
            print("  -", item)
        return 1
    print("OK: All authoring standard & capability snapshot artifacts match live R4 engine registries.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
