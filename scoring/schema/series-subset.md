# Scored metric series — the accepted OpenMetrics subset

The scored metric series in a bundle's `series/` directory are OpenMetrics text. The scorer
accepts a deliberately narrow subset of that format and refuses everything else.

Refusing is the point. Degradation integrates these samples, so a parser that
silently accepts a construct it does not fully understand can silently produce a wrong user-impact
number that still looks reasonable.

## What is accepted

A file is a sequence of metric families. Each family is:

```
# TYPE <name> gauge
<name>{<label>="<value>",...} <number> <timestamp>
<name>{<label>="<value>",...} <number> <timestamp>
```

and the file ends with a single line:

```
# EOF
```

The rules, exactly:

- Only the `gauge` type. Counters, histograms, summaries, and info types are refused. The recorder
  exports rates and fractions as gauges, so nothing needs them.
- `# HELP` and `# UNIT` lines are permitted and ignored.
- Every sample carries an **explicit timestamp**, in float seconds since the manifest's clock
  epoch. Samples without a timestamp are refused, because the integral depends on knowing when
  each sample was taken.
- Samples within a family must be **non-decreasing in timestamp**.
- Label values are double-quoted. Backslash, double-quote, and newline may be backslash-escaped.
- Numbers are decimal floats or integers. `NaN` and infinities are refused.
- Blank lines are permitted anywhere. Any other comment line, and any line the grammar above does
  not cover, is refused.
- The terminating `# EOF` is mandatory. Without it the file may have been truncated mid-write, and
  a truncated series would under-integrate rather than fail.

## Required series

Degradation needs three series per scored service. The names are fixed, and each carries a
`service` label.

| Series | Meaning |
|---|---|
| `request_rate` | requests per second |
| `error_fraction` | fraction of requests failed, 0 to 1 |
| `slow_fraction` | fraction of requests slower than the objective's latency threshold, 0 to 1 |

Badness per service is `min(1, error_fraction + slow_fraction)`, and the integrand is badness times
`request_rate`.

## One series per identity

A series is identified by its metric name together with its full label set. `request_rate` with
`service="checkout"` and `request_rate` with `service="frontend"` are two different series.

Within one file, every sample of one identity is gathered into that single series. Across files it
is a refusal: two files carrying the same identity make the bundle malformed, and the loader
refuses the whole bundle rather than scoring it. The reason is that anything consuming these series
has to group them by identity, and a grouping keeps one of the two and drops the other. Half of a
service's traffic would then be missing from the degradation integral, and the number it produced would
still look ordinary.

How the recorder splits the directory is otherwise free, and one file per service is the usual
shape. `series/checkout.om` carrying `request_rate{service="checkout"}` alongside
`series/payment.om` carrying `request_rate{service="payment"}` loads as two series. A third file
that carried `request_rate{service="checkout"}` again would be refused, naming that identity and
the file that defined it first.

## Worked example

A two-sample file for one service, five seconds apart:

```
# TYPE request_rate gauge
request_rate{service="checkout"} 120.0 0.0
request_rate{service="checkout"} 130.0 5.0
# TYPE error_fraction gauge
error_fraction{service="checkout"} 0.0 0.0
error_fraction{service="checkout"} 0.2 5.0
# TYPE slow_fraction gauge
slow_fraction{service="checkout"} 0.0 0.0
slow_fraction{service="checkout"} 0.0 5.0
# EOF
```

Badness is 0.0 at t=0 and 0.2 at t=5. The integrand is `0.0 × 120.0 = 0.0` and
`0.2 × 130.0 = 26.0`. By the trapezoid rule over that one interval the contribution is
`(0.0 + 26.0) / 2 × 5.0 = 65.0` user-impact units.

## Gaps

A gap longer than twice the release's scrape interval sets the `series_gap` flag on the output. It
is a flag rather than an error: the run is still scoreable, but its degradation number carries a known risk
of bias and should not be quoted without the flag.
