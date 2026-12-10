"""Shared enums and defaults."""
from enum import Enum

DEFAULT_TIMEZONE = "Asia/Manila"
PLATFORMS = ("meta", "tiktok")
MODES = ("dry_run", "supervised", "autonomous")


class Classification(str, Enum):
    NEW = "NEW"
    TESTING = "TESTING"
    LEARNING_PROTECTED = "LEARNING_PROTECTED"
    INSUFFICIENT_DATA = "INSUFFICIENT_DATA"
    DATE_UNVERIFIED = "DATE_UNVERIFIED"
    POTENTIAL_WINNER = "POTENTIAL_WINNER"
    VALIDATED_WINNER = "VALIDATED_WINNER"
    SCALING_WINNER = "SCALING_WINNER"
    MIGRATION_PENDING = "MIGRATION_PENDING"
    MIGRATION_COMPLETE = "MIGRATION_COMPLETE"
    POTENTIAL_LOSER = "POTENTIAL_LOSER"
    CONFIRMED_LOSER = "CONFIRMED_LOSER"
    FATIGUED = "FATIGUED"
    PROTECTED = "PROTECTED"
    DELIVERY_ISSUE = "DELIVERY_ISSUE"
    MANUAL_REVIEW_REQUIRED = "MANUAL_REVIEW_REQUIRED"


WINNER_CLASSES = {Classification.VALIDATED_WINNER, Classification.SCALING_WINNER}

# Objective -> (result metric key, cost label, value-based?)
OBJECTIVE_RESULTS = {
    "purchase": ("purchases", "CPA", True),
    "lead": ("leads", "CPL", False),
    "messaging": ("messaging_conversations", "cost_per_conversation", False),
    "traffic": ("landing_page_views", "cost_per_landing_page_view", False),
    "app_install": ("app_installs", "CPI", False),
    "awareness": ("thousand_impressions", "CPM", False),
    "other": ("results", "cost_per_result", False),
}

# Actions that always need separate, explicit human authorization regardless
# of the account's mode (master prompt section on separate authorization).
SEPARATE_AUTH_ACTIONS = {
    "exceed_budget",
    "delete_asset",
    "deactivate_protected",
    "billing_change",
    "pixel_or_event_change",
    "objective_change",
    "new_market",
    "restricted_targeting",
    "material_restructure",
    "drive_modify",
}

# Never allowed at all.
FORBIDDEN_ACTIONS = {"billing_change"}
