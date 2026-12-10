"""AI Media Buyer Pro - deterministic engine for the Claude Code plugin.

Claude handles analysis, orchestration and MCP calls. Everything that must be
exact or enforceable (money math, date eligibility, dedup, budget limits,
account isolation, idempotency, locks, kill switch) lives here.
"""
__version__ = "1.0.0"
