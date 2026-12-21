"""SSOT provider gateway facade for apps_research (keyless CLIs only: Claude drafts, OpenAI CLI judges)."""

from __future__ import annotations

from apps_research.integrations.ide_cli_research_gateway import (
    DEFAULT_IDE_CLI_TIMEOUT_S,
    GATEWAY_ID,
    PROVIDER_RECEIPT_SCHEMA,
    USAGE_EVENT_SCHEMA,
    AppsResearchProviderGatewayError,
    GatewayInvocationResult,
    ProviderGatewayError,
    compute_ide_cli_retry_delay_seconds,
    invoke_ide_cli_company_brief,
    invoke_ide_cli_judge,
    is_retryable_ide_cli_transport_error,
    redact_sensitive_mapping,
)

ApprovedProviderResult = GatewayInvocationResult

__all__ = [
    "ApprovedProviderResult",
    "AppsResearchProviderGatewayError",
    "DEFAULT_IDE_CLI_TIMEOUT_S",
    "GATEWAY_ID",
    "GatewayInvocationResult",
    "PROVIDER_RECEIPT_SCHEMA",
    "ProviderGatewayError",
    "USAGE_EVENT_SCHEMA",
    "compute_ide_cli_retry_delay_seconds",
    "invoke_ide_cli_company_brief",
    "invoke_ide_cli_judge",
    "is_retryable_ide_cli_transport_error",
    "redact_sensitive_mapping",
]
