"""Keep the smoke suite offline, whatever the developer's shell has exported.

A machine that has run a live episode has provider credentials in the environment. Session scope,
so nothing imported during collection can read them first. A test that wants a credential sets one
with ``monkeypatch``, which is function-scoped and wins.
"""

import pytest

PROVIDER_VARIABLES = (
    "AWS_BEARER_TOKEN_BEDROCK",
    "MARATHON_BEDROCK_URL",
    "MARATHON_BEDROCK_REGION",
    "MARATHON_BEDROCK_MODEL_ID",
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "OPENAI_API_BASE",
    "GEMINI_API_KEY",
    "DEEPSEEK_API_KEY",
    "SELF_HOSTED_BASE_URL",
    "SELF_HOSTED_API_KEY",
    "MARATHON_PROVIDER",
    "MARATHON_MODEL_ID",
    "MARATHON_JUDGE_MODEL",
)


@pytest.fixture(scope="session", autouse=True)
def _no_provider_credential():
    patch = pytest.MonkeyPatch()
    for name in PROVIDER_VARIABLES:
        patch.delenv(name, raising=False)
    yield
    patch.undo()
