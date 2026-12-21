"""What the adapter tells OpenSRE, derived from what the harness told the adapter."""

from pathlib import Path

from baselines.common.xtrack import Settings

EXTRACTION_MIN_S = 15.0
"""Memory extraction is skipped with less than this left, so it can never push a turn past the kill."""


def opensre_home(settings: Settings) -> Path:
    return settings.workspace / "opensre-home"


def opensre_environment(settings: Settings) -> dict[str, str]:
    """OpenSRE's variables, derived from the harness's."""
    return {
        # The proxy holds the credential and pins the model; OpenSRE only needs both fields non-empty.
        "LLM_PROVIDER": "custom-openai",
        "CUSTOM_OPENAI_BASE_URL": f"{settings.proxy_url}/v1",
        "CUSTOM_OPENAI_API_KEY": "marathon-proxy",
        "CUSTOM_OPENAI_MODEL": "marathon-pinned",
        # A hosted-account record would override the provider above; pointing the lookup at a file that is never created keeps it inert.
        "OPENSRE_ACCOUNT_METADATA_PATH": str(settings.workspace / "x3" / "no-account.json"),
        "OPENSRE_HOME": str(opensre_home(settings)),
        "HOME": str(settings.workspace),
        "OPENSRE_NO_TELEMETRY": "1",
        "OPENSRE_OPERATIONS_LOG_DISABLED": "1",
    }
