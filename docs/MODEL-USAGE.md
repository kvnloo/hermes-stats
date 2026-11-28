# Model dashboard: external usage v1

The Models tab (`GET /api/stats/model-dashboard`) uses Hermes session metadata,
z0live trace metadata, and optional operator-curated JSONL. External events are
**not** injected into Overview, Costs, Providers, Insights, or request/session
drilldowns. No upload endpoint, external requests, or database writes are needed.

## Enable a source

`HERMES_STATS_USAGE_DIR` selects a directory for the Hermes dashboard tab and
standalone CLI. Standalone `serve` and `snapshot` also accept `--usage-dir DIR`.
Use a private directory, with one or more regular `*.jsonl` files directly in it.
Write completed, UTF-8, newline-terminated files under a different extension,
then publish by atomic rename. Keep desired history in the directory: this is a
read-only import of current files, not a mutable ledger. Removing files removes
observations. Unreadable, unstable, oversized, or invalid data generates bounded
notices with counts, not filenames or line content. Limits: 256 files, 32 MiB per
file, 4 KiB per record, 250,000 lines across the directory.

```jsonl
{"version":1,"source":"your-inference-runtime","id":"studio:request-231","timestampMs":1795900000123,"model":"gemma4-e4b","provider":"ollama","location":"studio","localInference":true,"tokens":129,"durationMs":510,"failed":false}
{"version":1,"source":"your-inference-runtime","id":"studio:request-232","timestampMs":1795900001000,"model":"cloud/model","provider":null,"location":"studio","tokens":null,"durationMs":null,"cost":null,"failed":null}
```

- Required: integer `version: 1`, `source`, `id`, `timestampMs` (integer Unix
  milliseconds), `model`. One row is one logical request attempt, not a window
  aggregate. Use a consistent observation point such as completion. Window ends
  and starts are inclusive, matching the existing API; daily buckets follow the
  dashboard host's local calendar and subday buckets use epoch boundaries.
- `source` identifies the originating event namespace, not the exporter or
  filename. Use lower-case `a-z0-9._-` (up to 64 chars, beginning alphanumeric).
  Native namespaces `hermes`, `z0live`, `z0live-lane` are reserved. IDs must remain
  stable across copies, polling windows, and exports. If upstream IDs are only
  device/account-scoped, include a stable safe device/account alias in `id`.
- Optional, nullable: `provider`, `location` (operator-defined execution location,
  not a guess from model or URL), `localInference` and `failed` (booleans), `tokens`
  (nonnegative integer, input + output + cache read + cache write without
  double-counting reasoning or cached input), `durationMs` (nonnegative elapsed
  milliseconds), `cost` (nonnegative USD on the dashboard's API-equivalent basis;
  zero is reported only for verified local inference). Omit unavailable fields
  or set them to `null`. Do not use current cumulative counters as event totals.
- Identifiers are ASCII labels (max 160 chars, beginning alphanumeric, allowed
  punctuation `._:/@+~-`); fields outside the schema are rejected. Do not include
  prompts, transcripts, paths, credentials, headers, or free text in any field.
  The importer is not a sanitizer for strings a producer mislabels as metadata.

## Identity and counting

The importer deduplicates before applying time filters, by `(source, id)`.
Compatible observations fill missing fields; an absent provider (including the
literal `unknown`) never overrides a known one. Conflicting concrete values,
models or timestamps quarantine the identity, independent of file order. There
is no proximity, model-name, or provider-name matching across sources. Export an
observation using its originating namespace and ID, and never re-export events
already counted by a built-in reader; without a shared event identity there is
no reliable cross-source deduplication. Native Hermes only suppresses an unknown
provider sibling when there is one known provider with exact same session,
model, task, counters, costs and valid first/last timestamps. Distinct or
ambiguous rows are retained. No write/migration is made to `state.db`.

## Studio voice schema and coverage

The existing z0live root (`--voice-traces`, `HERMES_MOBILE_VOICE_TRACE_DIR`, or
`~/.local/share/z0live/voice-traces`) remains in use. Set `--voice-location studio`
or `HERMES_STATS_VOICE_LOCATION=studio` only for an all-Studio root. Location is
otherwise null: voice traces do not record it, and copying a trace does not move
where the model ran.

- `call.created.engine/model` identify the voice front. A primary
  `rx` / `src=provider` / `type=turn.done` with `event.turn.role=assistant`
  contributes one *recorded reply*, dated by trace `wall`. Provider `turn.id`
  deduplicates within the call (exact monotonic/wall stamp fallback if missing).
  This is not a billing request count. Provider audio timestamps are not request
  latency; status and price are unrecorded. Observed `session.usage.updated`
  records contain cumulative audio duration and empty `backend_model_usage`;
  no voice token count can be recovered from them.
- `lanes.tier` contributes one recorded outcome for its winner and each model
  listed in `errors`, keyed by call/delegation/tier/model. `SKIP`/`empty` mean a
  completed request without an answer, not failure. Winner `s` is elapsed tier
  time, not TTFT or latency for other attempts; race losers/cancellations may
  be absent. No provider, token or locality inference is made from model names
  or today's lane configuration.
- User turns, guest turns (no pinned model in the observed guest event), Hermes
  delegation receipts, generic provider errors with no attributable request,
  and playback/spoken events are not additional model requests. IDs, transcript
  fields, and error bodies are not exposed by the Model API.

## Model wire contract

Existing keys remain: `byModel` (`model`, `provider`, existing `AggregatedStats`
including `totalRequests`, `totalCost`, `failedRequests`, and token breakdowns),
`modelSeries` (`timestamp`, `model`, `provider`, `requests`), and
`modelPerformanceSeries` (same, plus `avgTtft` and `avgTokensPerSecond`). Every
row adds `requests` (already present in series), `tokens`, `p50Ms`, `p90Ms`, `cost`,
`failures`, `location`, `source`, and `sources`. Grouping remains by model/provider
(and bucket for series). Missing provider uses the existing `unknown` label.
`source` and `location` are null if there is no single applicable value; `sources`
retains all contributing source names. Unknown totals are null in the additive
fields; old numeric compatibility fields retain observed subtotals/zeros.
Percentiles use available samples from one latency source, with the existing
trace-report percentile convention; never combine latency samples across sources.
Hermes latency is inferred from message gaps and Hermes side-task batches retain
the existing `last_seen` attribution. No exact timing is invented for batches.
