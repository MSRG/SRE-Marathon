"""Phase II, execution path reconstruction: from code points to the methods that ran around them."""

import logging
import re
from dataclasses import dataclass

from baselines.coca import methods
from baselines.coca.codepoints import CodeCache, CodePoint
from baselines.coca.methods import Method
from baselines.common.clock import TurnClock
from baselines.common.tools import Session

logger = logging.getLogger("marathon.baselines.coca.paths")

PATH_TOOLS = ("get_topology", "code_search", "read_file", "query_traces")

PATH_DEPTH = 2
"""The paper's analysed depth."""

MAX_PATHS = 12
"""How many paths one report carries into the prompts."""

_REMOTE_FUNCTION = re.compile(r"[\w.]+/(\w+)")
"""A gRPC span name, `package.Service/Function`."""


@dataclass(frozen=True)
class ExecutionPath:
    """Methods in call order, the first of them holding a code point."""

    methods: tuple[Method, ...]

    def render(self) -> str:
        return " -> ".join(method.label for method in self.methods)


Edges = frozenset[tuple[str, str]]
"""The observed call graph: one (calling service, serving service) pair per edge."""

Remote = dict[str, dict[str, str]]
"""Per calling service, the remote functions it was seen calling and the service that served each."""


def observed_edges(session: Session) -> Edges:
    """The call graph `get_topology` reports."""
    edges = session.call("get_topology").get("edges")
    return frozenset(
        (str(edge.get("parent")), str(edge.get("child"))) for edge in edges or [] if isinstance(edge, dict)
    )


def execution_paths(
    points: tuple[CodePoint, ...], edges: Edges, session: Session, cache: CodeCache, allowance: TurnClock
) -> list[ExecutionPath]:
    """The call paths that start where the code points are, followed for as long as the allowance lasts."""
    roots: dict[Method, None] = {}
    for point in points:
        method = methods.enclosing(cache.methods(session, point.service, point.path), point.line)
        if method is not None:
            roots[method] = None
    if not roots:
        return []
    remote = _remote_functions(session, {method.service for method in roots}, edges, allowance)
    paths: list[ExecutionPath] = []
    for root in roots:
        _extend((root,), remote, session, cache, allowance, paths)
    logger.info("%d code point(s) gave %d execution path(s)", len(points), len(paths))
    return paths[:MAX_PATHS]


def _extend(
    path: tuple[Method, ...],
    remote: Remote,
    session: Session,
    cache: CodeCache,
    allowance: TurnClock,
    paths: list[ExecutionPath],
) -> None:
    """Depth-first, so a path is recorded once, at the method where it stops."""
    callees: list[Method] = []
    if len(path) <= PATH_DEPTH and len(paths) < MAX_PATHS:
        for name in methods.calls(path[-1]):
            if not allowance.remaining():
                break
            service = remote.get(path[-1].service, {}).get(name.casefold(), path[-1].service)
            callees += [callee for callee in _defined(name, service, session, cache) if callee not in path]
    for callee in callees:
        _extend((*path, callee), remote, session, cache, allowance, paths)
    if not callees:
        paths.append(ExecutionPath(methods=path))


def _defined(name: str, service: str, session: Session, cache: CodeCache) -> list[Method]:
    """The methods of this name the service defines."""
    found: list[Method] = []
    for hit in cache.search(session, service, f"{name}("):
        defined = methods.name_defined_on(str(hit["path"]), str(hit["text"]))
        if defined is None or defined.casefold() != name.casefold():
            continue
        found += [
            method for method in cache.methods(session, service, str(hit["path"])) if method.start == int(hit["line"])
        ]
    return found


def _remote_functions(session: Session, services: set[str], edges: Edges, allowance: TurnClock) -> Remote:
    """Which remote functions each of these services was seen calling, from the call graph and its spans."""
    remote: Remote = {}
    for caller in sorted(services):
        if not allowance.remaining() or not any(parent == caller for parent, _child in edges):
            continue
        for trace in session.call("query_traces", {"service": caller}).get("traces") or []:
            for function, server in _served(trace, caller):
                if (caller, server) in edges:
                    remote.setdefault(caller, {})[function.casefold()] = server
    return remote


def _served(trace: dict, caller: str) -> list[tuple[str, str]]:
    """The (function, serving service) of each span in this trace whose parent span is the caller's."""
    processes = trace.get("processes") or {}
    spans = {str(span.get("spanID")): span for span in trace.get("spans") or []}

    def service_of(span: dict) -> str:
        return str((processes.get(span.get("processID")) or {}).get("serviceName", ""))

    served: list[tuple[str, str]] = []
    for span in spans.values():
        named = _REMOTE_FUNCTION.fullmatch(str(span.get("operationName", "")))
        parents = [spans.get(str(reference.get("spanID"))) for reference in span.get("references") or []]
        if named and service_of(span) != caller and any(parent and service_of(parent) == caller for parent in parents):
            served.append((named.group(1), service_of(span)))
    return served
