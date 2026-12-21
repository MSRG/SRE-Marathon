"""Prepare inject/recover handles for one catalog fault against one namespace."""

from __future__ import annotations

import importlib
import logging
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial

from faults.catalog import lookup, resolve_args

logger = logging.getLogger("mirage.faults.actuator")


def _noop() -> None:
    return None


@dataclass(frozen=True)
class PreparedActuation:
    fault_key: str
    category: str
    mechanism: str
    namespace: str
    targets: tuple[str, ...]
    plan: dict[str, object]
    apply: Callable[[], object]
    revert: Callable[[], object]
    delta: dict[str, object]


def _invoke(injector_ref: str, method: str, namespace: str, args: tuple[object, ...]) -> object:
    module_path, cls_name = injector_ref.split(":")
    module = importlib.import_module(module_path)
    injector = getattr(module, cls_name)(namespace)
    return getattr(injector, method)(*args)


def prepare(
    fault_key: str,
    *,
    namespace: str,
    targets: tuple[str, ...] = (),
    category: str = "",
    dry_run: bool = False,
) -> PreparedActuation:
    """Validate against the catalog and return apply/revert closures (lazy SREGym import)."""
    entry = lookup(fault_key)
    args = resolve_args(entry, targets)
    plan: dict[str, object] = {
        "injector": entry.injector,
        "inject_method": entry.inject_method,
        "recover_method": entry.recover_method,
        "namespace": namespace,
        "args": list(args),
    }
    if dry_run:
        apply: Callable[[], object] = _noop
        revert: Callable[[], object] = _noop
    else:
        apply = partial(_invoke, entry.injector, entry.inject_method, namespace, args)
        revert = partial(_invoke, entry.injector, entry.recover_method, namespace, args)
    logger.debug("prepared %s -> %s", fault_key, plan)
    return PreparedActuation(
        fault_key=fault_key,
        category=category or entry.category,
        mechanism=entry.mechanism,
        namespace=namespace,
        targets=targets,
        plan=plan,
        apply=apply,
        revert=revert,
        delta=dict(entry.delta),
    )
