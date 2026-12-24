"""Morpheus — Comprehensive Test Runner

Runs every layer. Needs no network, model or key.
No pytest needed — pure Python with assert.

Usage:
    cd morpheus
    python tests/run_all_tests.py
"""

import sys
import os
from pathlib import Path

# Ensure project root is on path (before any project imports)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dotenv import load_dotenv
load_dotenv(Path(__file__).resolve().parent.parent / ".env")

from tests.harness import run, print_summary

# Import and register all test layers
from tests.test_layer08_audit_logger import register as reg08
from tests.test_layer09_controls import register as reg09
from tests.test_layer10_policy_checker import register as reg10
from tests.test_layer11_proxy_server import register as reg11
from tests.test_layer11b_streamable_http import register as reg11b
from tests.test_layer11c_upstream_streamable import register as reg11c
from tests.test_layer16_task_authority import register as reg16
from tests.test_layer17_delegated_authority_e2e import register as reg17
from tests.test_layer18_run_grants_e2e import register as reg18
from tests.test_layer19_run_guard import register as reg19
from tests.test_layer20_guard_cli import register as reg20

reg08(run)
reg09(run)
reg10(run)
reg11(run)
reg11b(run)
reg11c(run)
reg16(run)
reg17(run)
reg18(run)
reg19(run)
reg20(run)

# ── Summary ─────────────────────────────────────────────────────────────────

success = print_summary()
sys.exit(0 if success else 1)
