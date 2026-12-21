"""Director adapter for update-patch image rollouts.

Apply/revert close over one namespace. Build, kind-load, and `kubectl set image` live in
`faults.patch_campaign`; this module is the catalog-shaped injector the Director already calls.

A patch holds one lock per Deployment it rolls, the same `<namespace>-<service>-deployment.lock`
the service actuators use, so a patch and a service fault on one Deployment exclude each other
and two patches on different Deployments do not. The campaign's own global lock is for the
campaign CLI, which walks patches one at a time; a storm overlaps them, and under that lock every
second patch would be refused with "another campaign is running".
"""

from __future__ import annotations

import logging
from pathlib import Path

from faults.patch_campaign import campaign
from faults.patch_campaign.campaign import CampaignConfig, inject_live, recover_live
from faults.patch_campaign.catalog import Patch
from faults.patch_campaign.catalog import load as load_patch
from faults.service_actuators import STATE_DIR

logger = logging.getLogger("mirage.faults.patch_actuator")


class PatchLockedError(RuntimeError):
    """A Deployment the patch rolls already carries another fault."""


def _fork() -> Path:
    return campaign.default_fork()


class PatchFaultInjector:
    """Roll one UPD-* patch into `namespace`, then revert those Deployments to the image pin."""

    def __init__(self, namespace: str) -> None:
        self.namespace = namespace

    def _lock_path(self, service: str) -> Path:
        return STATE_DIR / f"{self.namespace}-{service}-deployment.lock"

    def _acquire(self, patch: Patch) -> None:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        owner = f"patch:{patch.id}"
        taken: list[Path] = []
        try:
            for service in patch.services:
                path = self._lock_path(service)
                try:
                    lock = path.open("x", encoding="utf-8")
                except FileExistsError as error:
                    try:
                        active = path.read_text(encoding="utf-8")
                    except OSError:
                        active = "unknown"
                    raise PatchLockedError(
                        f"deployment {self.namespace}/{service} already has active fault family {active!r}"
                    ) from error
                taken.append(path)
                with lock:
                    lock.write(owner)
        except BaseException:
            for held in taken:
                held.unlink(missing_ok=True)
            raise

    def _release(self, patch: Patch) -> None:
        """Drop only this patch's locks; a successor's claim on the Deployment stays."""
        owner = f"patch:{patch.id}"
        for service in patch.services:
            path = self._lock_path(service)
            try:
                if path.read_text(encoding="utf-8") == owner:
                    path.unlink(missing_ok=True)
            except OSError:
                continue

    def inject_patch(self, patch_id: str) -> dict[str, str]:
        patch = load_patch(patch_id)
        config = CampaignConfig(
            fork=_fork(),
            source_ref=campaign.baseline_source_commit(),
            namespace=self.namespace,
        )
        logger.info("rolling %s into %s (%s)", patch_id, self.namespace, ",".join(patch.services))
        self._acquire(patch)
        try:
            result = inject_live(patch, config)
        except BaseException:
            try:
                recover_live(patch, self.namespace)
            finally:
                self._release(patch)
            raise
        return dict(result.images)

    def recover_patch(self, patch_id: str) -> dict[str, str]:
        patch = load_patch(patch_id)
        logger.info("reverting %s in %s (%s)", patch_id, self.namespace, ",".join(patch.services))
        try:
            images = recover_live(patch, self.namespace)
            logger.info("reverted %s in %s onto the image pin", patch_id, self.namespace)
            return images
        finally:
            self._release(patch)
