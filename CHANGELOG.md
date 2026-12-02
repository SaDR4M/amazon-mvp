# Changelog

## 2026-11-14

### Added

- **Per-variant enrichment:** `POST /v1/products/resolve` with
  `enrich_variants: true` now fetches each non-selected variant page (max 10,
  3 concurrent) and fills the variant's `price`, `image` and `availability`.
  Results are cached for 10 minutes and return `enrichment: "variants"` or
  `"partial"`. This is opt-in and adds N+1 fetches.
- **Timed load probes in the Block lab:** 5-minute latency test and 1-hour
  throughput test, with start/stop, live progress, history and a projected
  daily capacity. Results persist in `load_probe_runs` / `load_probe_attempts`.
- **API tester page:** `/api-tester` in the admin console sends a real
  `/v1/products/resolve` request with `wait_ms`, `refresh` and
  `enrich_variants`, and shows the JSON response, status and cache headers.

### Changed

- Variant data is no longer documented as “not implemented / 501”.
- Docs now reflect the current **120 s per-exit pacing** and
  **15 min → 1 h → 6 h → 24 h** cooldown ladder.

### Documentation updated in the same change

- `README.md`
- `docs/API.md`
- `docs/PUBLIC_API.md`
- `docs/CLIENT_BRIEF.md`
- `docs/architecture.html`
- `docs/openapi.json`

### API additions

- `GET /admin/api/load-probes`
- `POST /admin/api/load-probes`
- `POST /admin/api/load-probes/{run_id}/stop`
