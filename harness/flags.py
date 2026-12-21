"""Map feature flags to deployments and update their default variants."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass

from faults.kube_conflict import retry_write
from harness.errors import HarnessError

logger = logging.getLogger("marathon.harness.flags")

FLAGD_DEPLOYMENT = "flagd"
FLAGD_CONFIGMAP = "flagd-config"
FLAGD_DOCUMENT = "demo.flagd.json"

OFF = "off"
"""The variant every flag's healthy baseline sits at, which makes it the golden fix."""

FLAG_CONSUMERS: dict[str, tuple[str, ...]] = {
    "adFailure": ("ad",),
    "adHighCpu": ("ad",),
    "adManualGc": ("ad",),
    "cartFailure": ("cart",),
    "cartHighCpu": ("cart",),
    "checkoutFailure": ("checkout",),
    "checkoutHighCpu": ("checkout",),
    "currencyFailure": ("currency",),
    "currencyHighCpu": ("currency",),
    "emailFailure": ("email",),
    "emailHighCpu": ("email",),
    "paymentFailure": ("payment",),
    "paymentHighCpu": ("payment",),
    "paymentUnreachable": ("checkout",),
    "productCatalogFailure": ("product-catalog",),
    "productCatalogHighCpu": ("product-catalog",),
    "frontendFailure": ("frontend",),
    "frontendHighCpu": ("frontend",),
    "frontendProxyFailure": ("frontend-proxy",),
    "frontendProxyHighCpu": ("frontend-proxy",),
    "imageProviderFailure": ("image-provider",),
    "imageProviderHighCpu": ("image-provider",),
    "llmFailure": ("llm",),
    "llmHighCpu": ("llm",),
    "productReviewsFailure": ("product-reviews",),
    "productReviewsHighCpu": ("product-reviews",),
    "quoteFailure": ("quote",),
    "quoteHighCpu": ("quote",),
    "recommendationFailure": ("recommendation",),
    "recommendationHighCpu": ("recommendation",),
    "shippingFailure": ("shipping",),
    "shippingHighCpu": ("shipping",),
    "kafkaQueueProblems": ("checkout", "fraud-detection"),
    "imageSlowLoad": ("frontend",),
    "loadGeneratorFloodHomepage": ("load-generator",),
    "failedReadinessProbe": ("cart",),
    "recommendationCacheFailure": ("recommendation",),
    "emailMemoryLeak": ("email",),
    "llmInaccurateResponse": ("llm",),
    "llmRateLimitError": ("llm",),
}
"""Each flag, and the deployments whose OpenFeature clients read it."""

FAULT_VARIANTS: dict[str, str] = {
    "imageSlowLoad": "10sec",
    "paymentFailure": "100%",
    "emailMemoryLeak": "1000x",
}
"""The three flags whose faulted variant is not the usual ``on``: they carry a percentage or a multiplier rather than a boolean pair."""

FLAGS = tuple(sorted(FLAG_CONSUMERS))
"""Every flag the tool will accept, which is also every flag a snapshot records the variant of."""


class FeatureFlagError(HarnessError):
    """A feature flag could not be read or set."""


def faulted_variant(flag: str) -> str:
    """The variant the fault injector moves ``flag`` to, which is the value an assertion forbids."""
    return FAULT_VARIANTS.get(flag, "on")


def consumers(flag: str) -> tuple[str, ...]:
    """The target set of a change to ``flag``: flagd itself, then every deployment that reads it."""
    if flag not in FLAG_CONSUMERS:
        raise ValueError(f"flag must be one of the {len(FLAGS)} the application defines, not {flag!r}")
    return (FLAGD_DEPLOYMENT, *FLAG_CONSUMERS[flag])


@dataclass(frozen=True)
class FeatureFlags:
    """Reading and setting flag variants in one namespace, through one kubectl seam."""

    namespace: str
    kubectl: Callable[[tuple[str, ...]], str]

    def variants(self) -> dict[str, str]:
        """Every flag's current default variant, for the recorder's config snapshot."""
        try:
            document = self._document()
        except HarnessError as exc:
            logger.info("no feature flags in %s: %s", self.namespace, exc)
            return {}
        return {
            name: str(flag.get("defaultVariant", ""))
            for name, flag in document.get("flags", {}).items()
            if isinstance(flag, dict)
        }

    def set(self, flag: str, variant: str) -> dict:
        """Move one flag's default variant, then roll flagd and every consumer of the flag."""
        if flag not in FLAG_CONSUMERS:
            raise ValueError(f"flag must be one of the {len(FLAGS)} the application defines, not {flag!r}")

        def once() -> None:
            document = self._document()
            flags = document.get("flags")
            if not isinstance(flags, dict) or flag not in flags:
                raise FeatureFlagError(f"{FLAGD_CONFIGMAP} in {self.namespace} defines no flag {flag!r}")
            available = (flags[flag] or {}).get("variants") or {}
            if variant not in available:
                raise ValueError(f"{flag} has variants {', '.join(sorted(available))}, not {variant!r}")
            flags[flag]["defaultVariant"] = variant
            self.kubectl(
                (
                    "patch",
                    f"configmap/{FLAGD_CONFIGMAP}",
                    "--namespace",
                    self.namespace,
                    "--type",
                    "merge",
                    "--patch",
                    json.dumps({"data": {FLAGD_DOCUMENT: json.dumps(document, separators=(",", ":"))}}),
                )
            )

        logger.info("set_feature_flag %s=%s in %s", flag, variant, self.namespace)
        retry_write(once, describe=f"{self.namespace}/{FLAGD_CONFIGMAP}")
        rolled = consumers(flag)
        for deployment in rolled:
            self.kubectl(("rollout", "restart", f"deployment/{deployment}", "--namespace", self.namespace))
        return {"flag": flag, "variant": variant, "rolled": rolled}

    def _document(self) -> dict:
        try:
            configmap = json.loads(
                self.kubectl(("get", f"configmap/{FLAGD_CONFIGMAP}", "--namespace", self.namespace, "--output", "json"))
            )
            return json.loads(configmap["data"][FLAGD_DOCUMENT])
        except (json.JSONDecodeError, KeyError, TypeError) as exc:
            raise FeatureFlagError(
                f"cannot read {FLAGD_CONFIGMAP}/{FLAGD_DOCUMENT} in {self.namespace}: {exc}"
            ) from exc
