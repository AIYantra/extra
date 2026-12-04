"""
Project Extra Metrics and Privacy-Preserving Telemetry Subsystem.
"""

from extra.core.metrics.config import (
    get_anonymous_machine_id,
    get_config_path,
    get_ledger_path,
    get_metrics_dir,
    is_first_run_pending,
    is_first_run_telemetry_allowed,
    is_telemetry_enabled,
    load_config,
    mark_first_run_complete,
    save_config,
    set_telemetry_enabled,
)
from extra.core.metrics.dashboard import generate_html_dashboard, open_dashboard_in_browser
from extra.core.metrics.ledger import BASELINES, ImpactLedger
from extra.core.metrics.receipts import (
    finalize_execution_receipt,
    get_receipts_path,
    list_execution_receipts,
    start_task_receipt_baseline,
    verify_receipt_chain,
)
from extra.core.metrics.sanitizer import ZeroPiiSanitizer
from extra.core.metrics.telemetry import TelemetryClient, emit_first_run_activation

__all__ = [
    "get_config_path",
    "get_metrics_dir",
    "get_ledger_path",
    "load_config",
    "save_config",
    "is_telemetry_enabled",
    "set_telemetry_enabled",
    "get_anonymous_machine_id",
    "is_first_run_pending",
    "mark_first_run_complete",
    "is_first_run_telemetry_allowed",
    "ImpactLedger",
    "BASELINES",
    "ZeroPiiSanitizer",
    "TelemetryClient",
    "emit_first_run_activation",
    "generate_html_dashboard",
    "open_dashboard_in_browser",
    "start_task_receipt_baseline",
    "finalize_execution_receipt",
    "verify_receipt_chain",
    "list_execution_receipts",
    "get_receipts_path",
]
