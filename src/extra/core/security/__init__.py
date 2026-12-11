"""Extra Security Subsystems — On-Device Privacy Shield, Local Action Firewall & HITL Gate."""

from extra.core.security.approval_gate import (
    ApprovalResult,
    PendingApprovalGate,
    PendingApprovalRecord,
    get_approval_gate,
    reset_approval_gate,
)
from extra.core.security.firewall import (
    DEFAULT_BLOCKED_PROCESSES,
    DEFAULT_BLOCKED_TITLE_PATTERNS,
    DEFAULT_FIREWALL_CONFIG,
    FirewallDecision,
    check_action_allowed,
    check_destructive_delete_allowed,
    evaluate_or_request_approval,
    get_firewall_audit_path,
    get_firewall_config,
    get_firewall_path,
    save_firewall_config,
    validate_firewall_config,
)
from extra.core.security.screen_shield import (
    DEFAULT_BLOCKED_WINDOW_KEYWORDS,
    STRICT_BLOCKED_WINDOW_KEYWORDS,
    PrivacyShieldConfig,
    get_privacy_shield_config,
    is_sensitive_window,
    redact_screenshot_image,
)

__all__ = [
    "ApprovalResult",
    "PendingApprovalGate",
    "PendingApprovalRecord",
    "get_approval_gate",
    "reset_approval_gate",
    "DEFAULT_BLOCKED_WINDOW_KEYWORDS",
    "STRICT_BLOCKED_WINDOW_KEYWORDS",
    "PrivacyShieldConfig",
    "get_privacy_shield_config",
    "is_sensitive_window",
    "redact_screenshot_image",
    "DEFAULT_BLOCKED_PROCESSES",
    "DEFAULT_BLOCKED_TITLE_PATTERNS",
    "DEFAULT_FIREWALL_CONFIG",
    "FirewallDecision",
    "get_firewall_path",
    "get_firewall_audit_path",
    "validate_firewall_config",
    "get_firewall_config",
    "save_firewall_config",
    "check_action_allowed",
    "check_destructive_delete_allowed",
    "evaluate_or_request_approval",
]
