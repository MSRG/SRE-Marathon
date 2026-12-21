"""Parser for the scored-series subset of OpenMetrics.

The accepted grammar is documented in ``schema/series-subset.md``. Anything outside it is
refused: degradation integrates these samples, so a parser that guesses can produce a wrong
user-impact number that still looks reasonable.
"""

import math
import re
from dataclasses import dataclass

from scoring.errors import SeriesFormatError

_TYPE_LINE = re.compile(r"^# TYPE (?P<name>[A-Za-z_][A-Za-z0-9_]*) (?P<type>\w+)$")
_IGNORED_COMMENT = re.compile(r"^# (?:HELP|UNIT) [A-Za-z_][A-Za-z0-9_]*(?: .*)?$")
_SAMPLE = re.compile(
    r"^(?P<name>[A-Za-z_][A-Za-z0-9_]*)"
    r"(?:\{(?P<labels>.*)\})?"
    r" (?P<value>\S+) (?P<ts>\S+)$"
)
_LABEL = re.compile(r'(?P<key>[A-Za-z_][A-Za-z0-9_]*)="(?P<value>(?:[^"\\]|\\.)*)"')


@dataclass(frozen=True)
class Sample:
    ts_s: float
    value: float


@dataclass(frozen=True)
class Series:
    """One metric name plus one label set, with its samples in timestamp order."""

    name: str
    labels: tuple[tuple[str, str], ...]

    samples: tuple[Sample, ...]

    def label(self, key: str) -> str | None:
        return dict(self.labels).get(key)


def parse_series(text: str, *, source: str = "<series>") -> tuple[Series, ...]:
    """Parse one OpenMetrics file into series, keyed by metric name and label set.

    Raises ``SeriesFormatError`` with the offending line number on anything outside the subset.
    """
    declared: dict[str, str] = {}
    collected: dict[tuple[str, tuple[tuple[str, str], ...]], list[Sample]] = {}
    saw_eof = False

    for lineno, raw in enumerate(text.splitlines(), start=1):
        line = raw.rstrip("\r")
        if not line.strip():
            continue
        if saw_eof:
            raise SeriesFormatError(f"{source}:{lineno}: content after '# EOF'")
        if line == "# EOF":
            saw_eof = True
            continue
        if _IGNORED_COMMENT.match(line):
            continue
        if type_match := _TYPE_LINE.match(line):
            name, metric_type = type_match["name"], type_match["type"]
            if metric_type != "gauge":
                raise SeriesFormatError(f"{source}:{lineno}: only 'gauge' is accepted, got {metric_type!r}")
            if name in declared:
                raise SeriesFormatError(f"{source}:{lineno}: metric {name!r} declared twice")
            declared[name] = metric_type
            continue
        if line.startswith("#"):
            raise SeriesFormatError(f"{source}:{lineno}: unsupported comment line: {line!r}")

        sample_match = _SAMPLE.match(line)
        if not sample_match:
            raise SeriesFormatError(f"{source}:{lineno}: not a sample line: {line!r}")
        name = sample_match["name"]
        if name not in declared:
            raise SeriesFormatError(f"{source}:{lineno}: sample for undeclared metric {name!r}")
        key = (name, _parse_labels(sample_match["labels"], source, lineno))
        value = _parse_number(sample_match["value"], source, lineno, "value")
        ts_s = _parse_number(sample_match["ts"], source, lineno, "timestamp")
        samples = collected.setdefault(key, [])
        if samples and ts_s < samples[-1].ts_s:
            raise SeriesFormatError(f"{source}:{lineno}: timestamps must not decrease within a series")
        samples.append(Sample(ts_s=ts_s, value=value))

    if not saw_eof:
        raise SeriesFormatError(f"{source}: missing terminating '# EOF' — the file may be truncated")
    return tuple(
        Series(name=name, labels=labels, samples=tuple(samples))
        for (name, labels), samples in sorted(collected.items())
    )


def _parse_labels(raw: str | None, source: str, lineno: int) -> tuple[tuple[str, str], ...]:
    if not raw:
        return ()
    labels: dict[str, str] = {}
    position = 0
    while position < len(raw):
        match = _LABEL.match(raw, position)
        if not match:
            raise SeriesFormatError(f"{source}:{lineno}: malformed label set: {raw!r}")
        key = match["key"]
        if key in labels:
            raise SeriesFormatError(f"{source}:{lineno}: duplicate label {key!r}")
        labels[key] = _unescape(match["value"])
        position = match.end()
        if position < len(raw):
            if raw[position] != ",":
                raise SeriesFormatError(f"{source}:{lineno}: expected ',' between labels: {raw!r}")
            position += 1
            if position == len(raw):
                raise SeriesFormatError(f"{source}:{lineno}: trailing ',' in label set: {raw!r}")
    return tuple(sorted(labels.items()))


_ESCAPES = {'"': '"', "n": "\n", "\\": "\\"}


def _unescape(value: str) -> str:
    """Single pass, left to right.

    Chained ``str.replace`` calls would corrupt an escaped backslash followed by ``n``: unescaping
    ``\\\\`` last turns the literal two-character sequence into a newline.
    """
    out = []
    index = 0
    while index < len(value):
        char = value[index]
        if char == "\\" and index + 1 < len(value):
            following = value[index + 1]
            out.append(_ESCAPES.get(following, "\\" + following))
            index += 2
        else:
            out.append(char)
            index += 1
    return "".join(out)


def _parse_number(raw: str, source: str, lineno: int, what: str) -> float:
    try:
        number = float(raw)
    except ValueError as exc:
        raise SeriesFormatError(f"{source}:{lineno}: {what} is not a number: {raw!r}") from exc
    if math.isnan(number) or math.isinf(number):
        raise SeriesFormatError(f"{source}:{lineno}: {what} must be finite, got {raw!r}")
    return number
