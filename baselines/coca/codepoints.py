"""Phase I, logging source retrieval: from a report's log lines to the statements that printed them."""

import logging
import re
from dataclasses import dataclass, field

from baselines.coca import methods, templates
from baselines.coca.methods import Method
from baselines.coca.report import ERROR_LINE, IssueReport
from baselines.common.clock import TurnClock
from baselines.common.tools import Session
from baselines.common.workspace import WorkspaceRoot

logger = logging.getLogger("marathon.baselines.coca.codepoints")

CODE_TOOLS = ("code_search", "read_file")

CACHE = "code.json"

MIN_QUERY_CHARS = 12
MAX_QUERY_CHARS = 200
"""The search tool refuses a longer query."""

MAX_QUERIES = 8
"""How many searches one log line may cost."""

MAX_HITS = 10
"""How many of a search's matches are restored into templates."""

NO_SOURCE_LINE = "no source line holds these words"
"""The one reason that says something about the code: the service is readable, the line has words to search for, the search was made, and no source line holds them."""

MAX_NOTED = 8
"""How many such lines the issue report lists."""

READ_LIMIT = "read limit"
"""What the source tool's refusal of an oversized file says."""

_PLAIN_RUN = re.compile(r"[A-Za-z_][A-Za-z_']*(?:[ ,:;.-]+[A-Za-z_][A-Za-z_']*)*")
"""Words with no digit in them, joined by the punctuation prose is joined by."""


_PUNCTUATION = re.compile(r"[,:;]| - ")


@dataclass(frozen=True)
class CodePoint:
    """One log message placed in source: the statement that printed it, as a restored template."""

    service: str
    path: str
    line: int
    template: str


@dataclass(frozen=True)
class Unmatched:
    service: str
    text: str
    reason: str


@dataclass(frozen=True)
class LoggingSources:
    """What Phase I found, and what it could not find."""

    points: tuple[CodePoint, ...] = ()
    unmatched: tuple[Unmatched, ...] = ()

    def note(self) -> str:
        """What the issue report says of the lines whose words no source line holds, error lines first."""
        searched = [line for line in self.unmatched if line.reason == NO_SOURCE_LINE]
        if not searched:
            return ""
        first = sorted(searched, key=lambda line: ERROR_LINE.search(line.text) is None)[:MAX_NOTED]
        heading = "Log lines for which no logging statement was found in the readable source:"
        return "\n".join([heading, *(f"  [{line.service}] {line.text}" for line in first)])


@dataclass
class CodeCache:
    """Every answer the source tools have given this run, kept in the workspace."""

    root: WorkspaceRoot
    searches: dict[str, dict[str, list[dict]]] = field(default_factory=dict)
    files: dict[str, dict[str, str | None]] = field(default_factory=dict)
    _methods: dict[tuple[str, str], list[Method]] = field(default_factory=dict, repr=False)

    @classmethod
    def load(cls, root: WorkspaceRoot) -> "CodeCache":
        if not root.file(CACHE).exists():
            return cls(root=root)
        saved = root.read_json(CACHE)
        return cls(root=root, searches=saved.get("searches", {}), files=saved.get("files", {}))

    def save(self) -> None:
        self.root.atomic_write_json(CACHE, {"searches": self.searches, "files": self.files})

    def search(self, session: Session, service: str, query: str) -> list[dict]:
        held = self.searches.setdefault(service, {})
        if query not in held:
            answer = session.call("code_search", {"service": service, "query": query})
            if answer.get("result") != "ok":
                return []
            held[query] = [match for match in answer.get("matches") or [] if methods.is_source(str(match.get("path")))]
        return held[query]

    def read(self, session: Session, service: str, path: str) -> str | None:
        held = self.files.setdefault(service, {})
        if path not in held:
            answer = session.call("read_file", {"service": service, "path": path})
            if answer.get("result") != "ok" and READ_LIMIT not in str(answer.get("error")):
                return None
            if answer.get("result") != "ok":
                held[path] = None
                return None
            pieces = [answer.get("content", "")]
            last = answer.get("start_line", 1)
            digest = answer.get("file_sha256")
            for _ in range(512):
                if not answer.get("truncated"):
                    held[path] = "".join(pieces)
                    break
                cursor = answer.get("next_start_line")
                if type(cursor) is not int or cursor <= last or cursor != answer.get("end_line", -1) + 1:
                    return None  # Never cache a partial file as complete source.
                answer = session.call(
                    "read_file", {"service": service, "path": path, "start_line": cursor, "max_lines": 200}
                )
                if (
                    answer.get("result") != "ok"
                    or answer.get("start_line") != cursor
                    or (digest is not None and answer.get("file_sha256") != digest)
                ):
                    return None
                pieces.append(answer.get("content", ""))
                last = cursor
            else:
                return None
        return held[path]

    def methods(self, session: Session, service: str, path: str) -> list[Method]:
        """The methods of one file, cut once per process."""
        if (service, path) not in self._methods:
            content = self.read(session, service, path)
            self._methods[service, path] = methods.methods_of(service, path, content) if content else []
        return self._methods[service, path]


def readable_services(session: Session) -> frozenset[str]:
    """The services whose source the tool plane serves, read from the roster and held nowhere else."""
    for tool in session.roster():
        if tool["name"] == "code_search":
            return frozenset(tool["input_schema"]["properties"]["service"].get("enum", ()))
    return frozenset()


def code_points(report: IssueReport, session: Session, cache: CodeCache, allowance: TurnClock) -> LoggingSources:
    """Place each of the report's log lines in source, for as long as the analysis allowance lasts."""
    readable = readable_services(session)
    points: dict[CodePoint, None] = {}
    unmatched: list[Unmatched] = []
    for line in report.logs:
        if line.service not in readable:
            unmatched.append(Unmatched(line.service, line.text, "the service has no readable source"))
        elif not allowance.remaining():
            unmatched.append(Unmatched(line.service, line.text, "the turn ran short before this line"))
        else:
            placed = _place(line.service, line.text, session, cache)
            if isinstance(placed, CodePoint):
                points[placed] = None
            else:
                unmatched.append(Unmatched(line.service, line.text, placed))
    logger.info("%s: %d of %d log line(s) placed in source", report.incident_id, len(points), len(report.logs))
    return LoggingSources(points=tuple(points), unmatched=tuple(unmatched))


def _place(service: str, text: str, session: Session, cache: CodeCache) -> CodePoint | str:
    """The statement that printed this line, or the reason none was found."""
    queries = queries_for(text)
    if not queries:
        return "the line has no run of plain words to search for"
    for query in queries:
        hits = cache.search(session, service, query)[:MAX_HITS]
        if not hits:
            continue
        origin: dict[str, dict] = {}
        for hit in hits:
            content = cache.read(session, service, str(hit["path"]))
            lines, at = (content.splitlines(), int(hit["line"]) - 1) if content else ([str(hit["text"])], 0)
            for template in templates.restore(lines, at, query) if at < len(lines) else []:
                origin.setdefault(template, hit)
        matched = templates.match_enveloped(templates.TemplateTree.of(list(origin)), text)
        if matched is not None:
            hit = origin[matched]
            return CodePoint(service=service, path=str(hit["path"]), line=int(hit["line"]), template=matched)
        return "source lines hold these words, and no template restored from them produces the line"
    return NO_SOURCE_LINE


def queries_for(text: str) -> list[str]:
    """The searches worth making for one log line, best first, at most `MAX_QUERIES`."""
    runs = [run.strip(" ,:;.-") for run in _PLAIN_RUN.findall(text)]
    words = max(runs, key=len, default="").split(" ")
    stretches = sorted((stretch.split() for stretch in _PUNCTUATION.split(" ".join(words))), key=len, reverse=True)
    shortened = [words, words[1:], words[2:], words[:-1]]
    shortened += [cut for stretch in stretches for cut in (stretch, stretch[:-1])]
    usable = [query[:MAX_QUERY_CHARS] for query in map(" ".join, shortened) if len(query) >= MIN_QUERY_CHARS]
    return list(dict.fromkeys(usable))[:MAX_QUERIES]
