#!/usr/bin/env python3
"""Build the frozen long-term-memory seed the OpsMem row starts every run from.

The paper's long-term memory was built from its authors' operational documents with a model's help,
and it is not released. This script does the same from public documentation: it reads a fixed list
of pages, asks the pinned model to extract failure patterns and diagnostic procedures from each, and
writes OpsMem's five-file store to `baselines/opsmem/seed/`. The seed holds no case, because a case
is a past incident and documentation holds none. Cases arrive only through consolidation in a run.

**What it may read.** Only the exact `https` URLs of `SEED_URLS`, which is a frozen list. Every other source is refused: a local path, a `file://` URL, a traversal, a page not on
the list. That is how the seed is kept clear of `faults/` (including its problem assets), `docs/problems/`,
`releases/`, `groundtruth/`, `runs/`, and every ledger: nothing that knows a fault's answer may
reach an agent's memory. The list names no application of this benchmark, so one seed serves all of them.

**Two modes.** `--record` is the paid pass: it fetches the pages, calls the model through
`harness.providers` with the credential in the environment, and records every page and every
exchange under `docs/library/opsmem-seed/`. It always reads the whole frozen list, and it can be
run again after a failure without paying twice for what it already recorded. With no flag it
replays: it reads the recorded pages and exchanges, opens no socket, and must reproduce the seed
byte for byte. An entry's id is derived
from its content (`baselines/opsmem/ltm.py`), which is what makes that possible.

This script lives outside `baselines/` on purpose. Every agent image copies that tree, and neither
this builder nor its transcripts belong in an image.

Usage: python scripts/build_opsmem_seed.py [--record]
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import logging
import os
import re
import sys
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, replace
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from baselines.opsmem.diagnose import parse_json  # noqa: E402
from baselines.opsmem.errors import OpsMemError, UnusableAnswer  # noqa: E402
from baselines.opsmem.ltm import Change, LongTermMemory  # noqa: E402
from harness.providers import (  # noqa: E402
    PROVIDERS,
    Message,
    ModelAnswer,
    ModelCall,
    ProviderSettings,
    Text,
    settings_from_env,
)
from scripts.transcript import Ask, live_ask, recording_ask, replaying_ask, request_key  # noqa: E402

logger = logging.getLogger("marathon.scripts.opsmem_seed")

SEED_DIR = ROOT / "baselines/opsmem/seed"
LIBRARY_DIR = ROOT / "docs/library/opsmem-seed"
MANIFEST = "SEED_MANIFEST.json"
RECORD = "record.json"
"""What `record` wrote down about its pass, which is all a replay reads besides the transcripts."""

SEED_URLS: tuple[str, ...] = (
    "https://kubernetes.io/docs/tasks/debug/debug-application/debug-pods/",
    "https://kubernetes.io/docs/tasks/debug/debug-application/debug-service/",
    "https://kubernetes.io/docs/tasks/debug/debug-application/debug-running-pod/",
    "https://kubernetes.io/docs/tasks/debug/debug-application/determine-reason-pod-failure/",
    "https://kubernetes.io/docs/concepts/workloads/pods/pod-lifecycle/",
    "https://kubernetes.io/docs/concepts/configuration/manage-resources-containers/",
    "https://kubernetes.io/docs/concepts/containers/images/",
    "https://kubernetes.io/docs/concepts/services-networking/service/",
    "https://kubernetes.io/docs/concepts/services-networking/dns-pod-service/",
    "https://kubernetes.io/docs/concepts/services-networking/network-policies/",
    "https://kubernetes.io/docs/concepts/workloads/controllers/deployment/",
    "https://kubernetes.io/docs/concepts/configuration/configmap/",
    "https://kubernetes.io/docs/concepts/configuration/secret/",
    "https://kubernetes.io/docs/reference/access-authn-authz/rbac/",
    "https://grpc.io/docs/guides/status-codes/",
    "https://grpc.io/docs/guides/deadlines/",
    "https://kafka.apache.org/41/operations/monitoring/",
    "https://www.postgresql.org/docs/17/runtime-config-connection.html",
    "https://valkey.io/topics/memory-optimization/",
    "https://valkey.io/topics/clients/",
    "https://www.envoyproxy.io/docs/envoy/v1.35.0/configuration/observability/access_log/usage",
    "https://www.envoyproxy.io/docs/envoy/v1.35.0/intro/arch_overview/upstream/circuit_breaking",
    "https://prometheus.io/docs/practices/alerting/",
    "https://opentelemetry.io/docs/collector/troubleshooting/",
)
"""The frozen allowlist. A change here changes the seed, and every OpsMem run after it."""

PLACEHOLDER = "placeholder — paid pass not yet run"
FROZEN = "frozen"
PARTIAL = "partial — not the whole frozen list"
"""A seed from some of the pages, or from a pass that has not finished. The row refuses to run a
paid episode on anything but a frozen seed (`baselines/opsmem/__main__.py`)."""

PAGE_CHARS = 40_000
"""How much of a page's text the model is shown, which bounds the pass at about ten thousand input
tokens a page."""

PROMPT_VERSION = "opsmem-seed-v1"

EXTRACTION_PROMPT = """You build the long-term memory of a failure-diagnosis system for cloud services \
from one page of public documentation. The memory holds failure patterns and diagnostic procedures.

Reply with ONE JSON object and nothing else. Its shape:

{"patterns": [{
  "signals": ["three to six short observable cues, each a few words: an alert, a metric, a log line, a status"],
  "root_cause": "the cause those cues point to, in a few words",
  "content": "one or two sentences: how the cues and the cause connect",
  "procedures": [{
    "symptoms": ["the cues that call for this procedure"],
    "content": "the diagnostic steps the page gives, in order, in two to four sentences",
    "weight": 0.9
  }]
}]}

Rules:
- Use only what the page states. Do not add knowledge the page does not contain.
- A signal is something an operator can observe, never a cause. Write it the way a monitoring \
system would: "pod status CrashLoopBackOff", "grpc status DEADLINE_EXCEEDED", "consumer lag growing".
- Name no product's application, service, team or host. The memory must serve any application.
- weight is how specific the procedure is to the pattern, from 0.0 to 1.0.
- Give at most six patterns, the most useful for diagnosing a live failure. A pattern may have no \
procedure. Reply {"patterns": []} if the page describes no failure."""


class SeedSourceRefused(OpsMemError):
    """A source outside the frozen allowlist was asked for."""


@dataclass(frozen=True)
class Page:
    """One fetched page, as the record of it that a replay reads back."""

    url: str
    sha256: str
    """Of the bytes the server sent, so a reader can tell whether the page has changed since."""
    fetched: str
    text_file: str
    text_sha256: str
    exchange: str = ""
    """The key of the recorded model exchange this page's entries came from."""
    unusable: bool = False
    """Whether the model's answer about this page could not be used, twice, so the page added nothing."""


def check_source(candidate: str) -> str:
    """The candidate, if it is exactly one of the frozen URLs. Anything else is refused.

    The comparison is on the whole string, so there is nothing to normalize and nothing to get
    wrong: a path, a `file://` URL, a traversal and a near-miss URL all fail the same test.
    """
    if candidate not in SEED_URLS:
        raise SeedSourceRefused(f"{candidate!r} is not one of the {len(SEED_URLS)} frozen seed URLs")
    return candidate


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect would fetch a URL that is not on the list, so it is refused rather than followed."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise SeedSourceRefused(f"{req.full_url} redirects to {newurl}, which is not a frozen URL")


def fetch(url: str) -> bytes:
    request = urllib.request.Request(check_source(url), headers={"User-Agent": "sre-marathon-seed-builder"})
    with urllib.request.build_opener(_NoRedirect).open(request, timeout=60) as response:
        return response.read()


class _PageText(HTMLParser):
    """The readable text of a documentation page: its `<main>` or `<article>` when it has one, and
    never its scripts, styles or navigation."""

    SKIPPED = frozenset({"script", "style", "nav", "header", "footer", "aside", "noscript", "svg", "form"})
    BODY = frozenset({"main", "article"})

    def __init__(self) -> None:
        super().__init__()
        self.skipping = 0
        self.in_body = 0
        self.everything: list[str] = []
        self.body: list[str] = []

    def handle_starttag(self, tag: str, attrs: list) -> None:
        self.skipping += tag in self.SKIPPED
        self.in_body += tag in self.BODY

    def handle_endtag(self, tag: str) -> None:
        self.skipping -= tag in self.SKIPPED and self.skipping > 0
        self.in_body -= tag in self.BODY and self.in_body > 0

    def handle_data(self, data: str) -> None:
        if self.skipping or not data.strip():
            return
        self.everything.append(data.strip())
        if self.in_body:
            self.body.append(data.strip())


def page_text(raw: bytes) -> str:
    parser = _PageText()
    parser.feed(raw.decode("utf-8", errors="replace"))
    return re.sub(r"[ \t]+", " ", "\n".join(parser.body or parser.everything))[:PAGE_CHARS]


def extraction_call(url: str, text: str) -> ModelCall:
    return ModelCall(
        system=(EXTRACTION_PROMPT,),
        messages=(Message(role="user", blocks=(Text(f"Page: {url}\n\n{text}"),)),),
    )


def changes_from(answer_text: str, page_index: int, seen: set[str]) -> list[Change]:
    """One page's answer as creates. A pattern with no signal or no cause is dropped, not repaired.

    `seen` holds the content of every entry made so far. An id is its content's, so an entry the
    model wrote twice, on one page or on two, would be a duplicate id and would cost the whole pass.
    It is made once, and a repeated procedure is linked to nothing new.
    """
    answer = parse_json(answer_text)
    patterns = answer.get("patterns") if isinstance(answer, dict) else None
    if not isinstance(patterns, list):
        raise UnusableAnswer("the extraction answer has no list of patterns")
    changes: list[Change] = []
    for pattern_index, pattern in enumerate(item for item in patterns if isinstance(item, dict)):
        signals = [str(signal).strip() for signal in pattern.get("signals") or [] if str(signal).strip()]
        body = {"signals": signals, "root_cause": str(pattern.get("root_cause") or "").strip()}
        body["content"] = str(pattern.get("content") or "").strip()
        if not signals or not body["root_cause"] or not _first_seen(seen, "pattern", body):
            continue
        pattern_id = f"page{page_index}-pattern{pattern_index}"
        changes.append(Change("pattern", "create", object={"pattern_id": pattern_id, **body}))
        procedures = [item for item in pattern.get("procedures") or [] if isinstance(item, dict)]
        for procedure_index, procedure in enumerate(procedures):
            symptoms = [str(item).strip() for item in procedure.get("symptoms") or [] if str(item).strip()]
            entry = {"symptoms": symptoms, "content": str(procedure.get("content") or "").strip()}
            if not entry["content"] or not _first_seen(seen, "procedure", entry):
                continue
            procedure_id = f"{pattern_id}-procedure{procedure_index}"
            weight = min(1.0, max(0.0, float(procedure.get("weight", 0.0))))
            edge = {"edge_type": "pattern_procedure", "source_id": pattern_id, "target_id": procedure_id}
            changes.append(Change("procedure", "create", object={"procedure_id": procedure_id, **entry}))
            changes.append(Change("relation", "create", object={**edge, "weight": weight}))
    return changes


def _first_seen(seen: set[str], kind: str, body: dict) -> bool:
    key = kind + json.dumps(body, sort_keys=True, ensure_ascii=False)
    if key in seen:
        return False
    seen.add(key)
    return True


def build(
    pages: Sequence[Page], texts: Sequence[str], ask: Ask, ask_again: Ask, key: Callable[[ModelCall], str]
) -> tuple[LongTermMemory, list[Page]]:
    """The seed from the pages' texts, and the pages with the exchange each one's entries came from.

    An answer that cannot be used is asked for once more, through `ask_again`. A page whose second
    answer is no better adds nothing and is marked, so one bad page costs the pass that page and not
    the twenty-three others. A replay reads the same recorded answer both times and lands the same.
    """
    memory = LongTermMemory()
    asked: list[Page] = []
    seen: set[str] = set()
    for index, (page, text) in enumerate(zip(pages, texts, strict=True)):
        call = extraction_call(page.url, text)
        grown = None
        for attempt in (ask, ask_again):
            trial = set(seen)
            try:
                grown = memory.apply(changes_from(attempt(call).text, index, trial))
            except (OpsMemError, KeyError, TypeError, ValueError, AttributeError) as exc:
                logger.warning("%s: the answer cannot be used: %s", page.url, exc)
                continue
            seen = trial
            break
        logger.info("%s: %d new patterns", page.url, len((grown or memory).patterns) - len(memory.patterns))
        asked.append(replace(page, exchange=key(call), unusable=grown is None))
        memory = grown or memory
    return memory, asked


def manifest(status: str, memory: LongTermMemory, pages: Sequence[Page], settings: ProviderSettings | None) -> dict:
    return {
        "status": status,
        "built_by": "scripts/build_opsmem_seed.py",
        "urls": list(SEED_URLS),
        "pages": [asdict(page) for page in pages],
        "model": settings.qualified_model if settings else None,
        "temperature": settings.temperature if settings else None,
        "max_output_tokens": settings.max_output_tokens if settings else None,
        "prompt_version": PROMPT_VERSION,
        "prompt_sha256": hashlib.sha256(EXTRACTION_PROMPT.encode()).hexdigest(),
        "page_chars": PAGE_CHARS,
        "counts": {"patterns": len(memory.patterns), "procedures": len(memory.procedures), "cases": len(memory.cases)},
        "ltm_digest": memory.digest(),
    }


def write_seed(seed_dir: Path, memory: LongTermMemory, document: dict) -> None:
    """The five files and the manifest, world-readable: an image copies them for another user."""
    seed_dir.mkdir(parents=True, exist_ok=True)
    memory.save(seed_dir)
    _write_json(seed_dir / MANIFEST, document)
    for path in seed_dir.iterdir():
        path.chmod(0o644)


def status_of(urls: Sequence[str]) -> str:
    """Frozen only when the pass covered the whole frozen list, in its order."""
    return FROZEN if tuple(urls) == SEED_URLS else PARTIAL


def record(
    urls: Sequence[str],
    settings: ProviderSettings,
    seed_dir: Path,
    library_dir: Path,
    fetcher: Callable[[str], bytes] = fetch,
    inner: Ask | None = None,
) -> LongTermMemory:
    """The paid pass: fetch every page, ask the model about each, and write down all of it.

    It is resumable. The pages are written down, with their record, before the model is asked
    anything, and a page already on disk is not fetched again, so its text and therefore its request
    are the same on the second attempt. An exchange already recorded is read back and not paid for
    twice. A pass that died at page twenty pays for pages twenty to twenty-four.
    """
    (library_dir / "pages").mkdir(parents=True, exist_ok=True)
    earlier = {page.url: page for page in _recorded_pages(library_dir)} if (library_dir / RECORD).is_file() else {}
    today = datetime.date.today().isoformat()
    pages, texts = [], []
    for index, url in enumerate(check_source(url) for url in urls):
        page = earlier.get(url)
        if page is None or not (library_dir / page.text_file).is_file():
            raw = fetcher(url)
            text = page_text(raw)
            slug = re.sub(r"[^a-z0-9]+", "-", url.removeprefix("https://").lower()).strip("-")
            page = Page(url, hashlib.sha256(raw).hexdigest(), today, f"pages/{index:02d}-{slug}.txt", _sha256(text))
            (library_dir / page.text_file).write_text(text, encoding="utf-8")
        pages.append(replace(page, exchange="", unusable=False))
        texts.append(_recorded_text(library_dir, pages[-1]))
    _write_json(library_dir / RECORD, manifest(PARTIAL, LongTermMemory(), pages, settings))

    transcripts = library_dir / "transcripts"
    paid = recording_ask(inner or live_ask(settings), settings, PROMPT_VERSION, transcripts)
    kept = replaying_ask(settings, PROMPT_VERSION, transcripts)

    def ask(call: ModelCall) -> ModelAnswer:
        recorded = (transcripts / f"{request_key(settings, call, PROMPT_VERSION)}.json").is_file()
        return (kept if recorded else paid)(call)

    memory, asked = build(pages, texts, ask, paid, lambda call: request_key(settings, call, PROMPT_VERSION))
    document = manifest(status_of(urls), memory, asked, settings)
    _write_json(library_dir / RECORD, document)
    write_seed(seed_dir, memory, document)
    return memory


def replay(seed_dir: Path, library_dir: Path) -> LongTermMemory:
    """Rebuild the seed from what `record` wrote down. Opens no socket, and needs no credential."""
    recorded = json.loads((library_dir / RECORD).read_text(encoding="utf-8"))
    provider, _, model = recorded["model"].partition(":")
    settings = ProviderSettings(
        provider=PROVIDERS[provider],
        model=model,
        temperature=recorded["temperature"],
        max_output_tokens=recorded["max_output_tokens"],
    )
    pages = _recorded_pages(library_dir)
    texts = [_recorded_text(library_dir, page) for page in pages]
    ask = replaying_ask(settings, PROMPT_VERSION, library_dir / "transcripts")
    memory, asked = build(pages, texts, ask, ask, lambda call: request_key(settings, call, PROMPT_VERSION))
    write_seed(seed_dir, memory, manifest(status_of([page.url for page in pages]), memory, asked, settings))
    return memory


def _recorded_pages(library_dir: Path) -> list[Page]:
    recorded = json.loads((library_dir / RECORD).read_text(encoding="utf-8"))
    return [Page(**page) for page in recorded["pages"]]


def _recorded_text(library_dir: Path, page: Page) -> str:
    """A recorded page's text, if it is the text that was recorded and lies where pages are kept.

    The record is a file, and a file can be edited. A `text_file` that points out of the pages
    directory could otherwise carry any file in the repository into the seed.
    """
    check_source(page.url)
    path = (library_dir / page.text_file).resolve()
    if (library_dir / "pages").resolve() not in path.parents:
        raise SeedSourceRefused(f"{page.text_file!r} is not under the recorded pages of {library_dir}")
    text = path.read_text(encoding="utf-8")
    if _sha256(text) != page.text_sha256:
        raise OpsMemError(f"the text on disk for {page.url} is not the text that was recorded")
    return text


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _write_json(path: Path, document: dict) -> None:
    path.write_text(json.dumps(document, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--record", action="store_true", help="the paid pass: fetch the pages and call the model")
    parser.add_argument("--placeholder", action="store_true", help="write the empty, marked seed and stop")
    arguments = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="seed: %(message)s")

    if arguments.placeholder:
        write_seed(SEED_DIR, LongTermMemory(), manifest(PLACEHOLDER, LongTermMemory(), [], None))
        return 0
    if not arguments.record:
        memory = replay(SEED_DIR, LIBRARY_DIR)
    else:
        provider = os.environ.get("MARATHON_PROVIDER", "bedrock_mantle")
        settings = settings_from_env(dict(os.environ), provider, os.environ.get("MARATHON_MODEL_ID"))
        if settings is None:
            print(f"no credential for provider {provider!r} is in the environment", file=sys.stderr)
            return 1
        settings = replace(settings, temperature=0.0 if settings.accepts_temperature else None)
        memory = record(SEED_URLS, settings, SEED_DIR, LIBRARY_DIR)
    print(f"seed: {len(memory.patterns)} patterns, {len(memory.procedures)} procedures, digest {memory.digest()[:16]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
