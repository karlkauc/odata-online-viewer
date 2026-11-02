# Usage statistics

The public site records **pseudonymous** usage so the viewer can be
improved based on real use: how many people load `$metadata` documents,
from where, how big they are, how long parsing and data queries take and how often
it fails. Document/schema **files are never stored**; an error message can quote a fragment.
The application neither stores nor logs the raw client IP; Cloud Run's request logs do (30 days,
`_Default` log bucket). The public statement is `backend/app/content/pages/privacy.md`: change it together with
what is collected.

The feature is **off by default** — it only activates when `USAGE_DB_URL` is
set. Self-hosted installs without it record nothing.

The implementation (`backend/app/usage/`) is a port of the XSD/XML viewers'
module; the `usage_event` table has the **same columns** as theirs plus
`odata_version` (and since O1 `query_options`, `auth_used`, `csdl_format`), so the usage dashboard (`~/webdav/usage_statistics`, app key
`odataviewer`) reads it with the shared viewer queries. Only the event types
and the meaning of a few columns differ.

## What is collected

One row per event in table `usage_event` (DDL: `backend/sql/usage_stats.sql`):

| Column | Meaning |
|---|---|
| `event_type` | `page_view` (SPA shell or content page served), `metadata_load`, `data_query`, `export`, `share` (a share link was copied: `source` = `service` or `query`; the copy itself happens in the browser, the button pings `POST /api/usage/share`), `feature` (a browser-only feature was used, pinged via `POST /api/usage/feature?name=`: `source` = `copy_as_code`, `diagram_png`, `diagram_svg`, `search_open`; `search_open` at most once per page load; unknown names get a 400 and no row) |
| `visitor_hash` | `sha256(daily_salt ‖ ip ‖ user-agent)[:32]`; salt = `HMAC(USAGE_HASH_SECRET, date)` ⇒ same visitor within a day, unlinkable across days, not reversible |
| `country_code` | ISO-3166-1 alpha-2 derived server-side via MaxMind GeoLite2; NULL if unknown |
| `user_agent`, `device` | UA string (≤255) and a cheap classification `desktop`/`mobile`/`bot`/`unknown` |
| `referrer` | `scheme://host/path` of the `Referer` header, query dropped |
| `path` | page_view only — path served. Only routes in `ROUTE_META` (`backend/app/spa.py`: `/`, `/samples`, `/about`), the content pages (`backend/app/content/pages/**`, `/samples/<id>`) and the `/go/*` redirects produce a row; scanner paths get a 404 without an event. `/go/xsd-viewer`, `/go/xml-viewer` count clicks to the sister sites |
| `utm_source`, `utm_medium`, `utm_campaign` | page_view only — the `utm_*` query parameters of the request, lower-cased, kept only if they are slugs of ≤64 `[a-z0-9._-]`. The three viewers send `Referrer-Policy: no-referrer`, so links between them carry `utm_source=<site>&utm_medium=sister`; posts and directory entries should use their own `utm_source` |
| `source` | `metadata_load`: `upload`/`text`/`url`/`sample`; `data_query`: `query` (one page), `next` (a next link), `raw` (free resource path); `export`: `markdown`/`mermaid`/`source`, `xlsx_page`/`xlsx_all` (data explorer Excel export) |
| `schema_name` | `metadata_load`/`export`: the requested `$metadata` URL without query (never a redirect's session segment, never credentials) or the file **basename**; `data_query` and the `xlsx_*` exports: the service root |
| `target_namespace` | `metadata_load`: first schema namespace; `data_query`, `xlsx_*` exports: entity set |
| `odata_version` | `2.0`, `3.0`, `4.0` or `4.01` (metadata_load, data_query) — column added for this app |
| `input_bytes` | size of the parsed metadata document |
| `file_count` | `metadata_load`: 1 |
| `element_count` | `metadata_load`: entity types; `data_query`: rows returned; `xlsx_*` exports: rows written |
| `type_count` | `metadata_load`: complex + enum types |
| `duration_ms`, `status`, `status_code`, `error_detail` | timing and outcome (`ok`/`parse_error`/`rejected`/`error`/`http_<status>`); `error_detail` is the exception message, ≤255 chars |
| `diagnostic_count`, `error_count` | always NULL here (kept for column parity with the XSD/XML viewers) |
| `query_options` | `data_query` (source `query`) and `xlsx_*` exports: the query options the request used, as sorted comma-joined **names** (`expand,filter,select`), never their values. Names: `filter`, `select`, `expand`, `orderby`, `search`, `skip` (also set by paging with Next when the service sends no next link), `extra` (custom parameters), `top` (only when ≠ the default 50), `nocount` (`$count` switched off; it is on by default). `''` = no options; NULL for next links, raw requests and rows before this column existed |
| `auth_used` | `metadata_load` (ok, parse_error, HTTP refusals), `data_query`, `xlsx_*` exports: whether Basic Auth credentials were sent (the credentials themselves are never stored) |
| `csdl_format` | `metadata_load` (ok): `xml` or `json` — the CSDL flavour of the document |
| `app_version`, `received_at` | build version, server timestamp |

Status semantics: `rejected` = size limit, SSRF guard or unknown/expired cache; `parse_error` = not a CSDL document; `error` (data_query) = the service answered with an error;
`http_401` etc. (metadata_load) = the service refused the request with that status.

Not tracked: `GET /api/metadata/{id}` (cache read), `/source` and `/api/samples`
listing.

### Feedback

`POST /api/feedback` writes one row per message to table `feedback`
(`backend/sql/feedback.sql`): `message`, optional `email`, `page`, `service_name`,
`entity_name`, `error_detail`, plus the same `visitor_hash`, `country_code`,
`user_agent`, `device`, `app_version` as above. Without a database the
feedback is logged at WARNING level instead (see `docs/FEEDBACK.md`).

**Never collected:** metadata or data content, credentials, URLs with query strings, raw IP, cookies, anything from the
browser beyond the standard request headers. There is no client-side tracking
script (the CSP forbids one anyway).

## Architecture

```
request → request_logging middleware binds RequestUsage(ip, ua, referrer)
        → router calls emit("metadata_load", …)          (app/usage/context.py)
        → UsageRecorder queue (in-memory, 1000)     (app/usage/recorder.py)
        → background task: batched INSERT via psycopg, 3 attempts, then drop
```

- `emit()` never raises and is a no-op when no tracker is installed.
  `reject()` in `app/api/_common.py` emits **and** returns the
  `HTTPException`, so a route never records the same request twice.
- Writes happen in a background task, but on Cloud Run the CPU is throttled
  once the response is sent and the task starves. The middleware therefore
  waits (bounded by `USAGE_DRAIN_SECONDS`, default 2 s) for pending writes
  **before** returning a response that emitted events. On SIGTERM the
  lifespan `stop()` flushes for ≤5 s.
- GeoLite2-Country is downloaded by `scripts/deploy.sh` into
  `backend/geoip/` and baked into the image (`GEOIP_DB_PATH`). If the file is
  absent the app downloads it at startup when `MAXMIND_LICENSE_KEY` is set,
  else `country_code` stays NULL. Attribution: *This product includes
  GeoLite2 data created by MaxMind, available from <https://www.maxmind.com>.*

## Configuration

| Env | Meaning |
|---|---|
| `USAGE_DB_URL` | libpq URL **without password**, e.g. `postgresql://odataviewer@62.238.116.11:5432/odataviewer_stats?sslmode=require`. Empty ⇒ feature off. Also used by the feedback store unless `FEEDBACK_DB_URL` overrides it. |
| `USAGE_DB_PASSWORD` | DB password (Secret Manager on Cloud Run); feedback falls back to it as well |
| `USAGE_HASH_SECRET` | random secret for the daily salt; empty ⇒ warning, date-only salt |
| `MAXMIND_LICENSE_KEY` | free GeoLite2 key; empty ⇒ no runtime download |
| `GEOIP_DB_PATH` | default `/tmp/geoip/GeoLite2-Country.mmdb`; the image sets `/app/geoip/GeoLite2-Country.mmdb` |
| `USAGE_DRAIN_SECONDS` | default `2` — upper bound the middleware waits for pending writes |

## Production database

Same DB as the feedback table: `odataviewer_stats` / role `odataviewer` on the
Hetzner VPS (62.238.116.11, TLS only). Details in `docs/FEEDBACK.md`.

### One-time setup

```bash
# 1. DDL on the VPS after feedback.sql (scp backend/sql/usage_stats.sql there first)
ssh deploy@62.238.116.11
PGPASSWORD=$(cat /home/deploy/odataviewer-db-password.txt) \
  psql "postgresql://odataviewer@127.0.0.1:5432/odataviewer_stats?sslmode=require" -f usage_stats.sql
#    check: \d usage_event  and  \d feedback (visitor_hash, country_code, device)

# 2. GCP secrets (project odata-viewer-online); the DB password secret comes from docs/FEEDBACK.md
PROJECT_NUMBER=$(gcloud projects describe odata-viewer-online --format='value(projectNumber)')
openssl rand -hex 32 | gcloud secrets create odataviewer-usage-hash-secret --data-file=- --project odata-viewer-online
gcloud secrets create odataviewer-maxmind-license-key --data-file=- --project odata-viewer-online
for s in odataviewer-usage-hash-secret odataviewer-maxmind-license-key; do
  gcloud secrets add-iam-policy-binding "$s" --project odata-viewer-online \
    --member "serviceAccount:${PROJECT_NUMBER}-compute@developer.gserviceaccount.com" \
    --role roles/secretmanager.secretAccessor
done

# 3. Deploy (downloads GeoLite2, sets the full env-var list + secrets)
scripts/deploy.sh
```

## Analysis

Connect directly:
`psql "postgresql://odataviewer:…@62.238.116.11:5432/odataviewer_stats?sslmode=require"`
(or from the VPS via `127.0.0.1`). Useful queries:

```sql
-- Events per type
SELECT event_type, count(*) FROM usage_event GROUP BY 1 ORDER BY 2 DESC;

-- Loads and visitors per day (bots excluded from visitors)
SELECT received_at::date d,
       count(*) FILTER (WHERE event_type='page_view') views,
       count(DISTINCT visitor_hash) FILTER (WHERE device<>'bot') visitors,
       count(*) FILTER (WHERE event_type='metadata_load') loads,
       count(*) FILTER (WHERE event_type='data_query') queries
FROM usage_event GROUP BY 1 ORDER BY 1 DESC;

-- Input type & outcome
SELECT event_type, source, status, count(*), round(avg(duration_ms)) avg_ms, round(avg(input_bytes)/1024) avg_kb
FROM usage_event WHERE event_type='metadata_load' GROUP BY 1,2,3 ORDER BY 1,2,4 DESC;

-- Data explorer outcome
SELECT source, status, count(*), round(avg(element_count)) avg_rows, round(avg(duration_ms)) avg_ms
FROM usage_event WHERE event_type='data_query' GROUP BY 1,2 ORDER BY 3 DESC;

-- Which query options are used, how often with credentials, CSDL XML vs JSON
SELECT query_options, count(*) FROM usage_event WHERE event_type='data_query' AND query_options IS NOT NULL GROUP BY 1 ORDER BY 2 DESC;
SELECT event_type, auth_used, count(*) FROM usage_event WHERE auth_used IS NOT NULL GROUP BY 1,2 ORDER BY 1,2;
SELECT csdl_format, count(*) FROM usage_event WHERE event_type='metadata_load' AND status='ok' GROUP BY 1;

-- Which files / schemas
SELECT schema_name, odata_version, count(*) FROM usage_event WHERE event_type='metadata_load' GROUP BY 1,2 ORDER BY 3 DESC LIMIT 25;

-- Countries, referrers, devices
SELECT country_code, count(DISTINCT visitor_hash) FROM usage_event WHERE device<>'bot' GROUP BY 1 ORDER BY 2 DESC;
SELECT referrer, count(*) FROM usage_event WHERE event_type='page_view' GROUP BY 1 ORDER BY 2 DESC LIMIT 25;

-- Where visitors come from: campaign tags and sister sites
SELECT utm_source, utm_medium, count(*), count(DISTINCT visitor_hash) FROM usage_event
WHERE event_type='page_view' AND utm_source IS NOT NULL GROUP BY 1,2 ORDER BY 3 DESC;

-- Clicks to the sister tools and FreeXmlToolkit, copied share links
SELECT path, count(*) FROM usage_event WHERE event_type='page_view' AND path LIKE '/go/%' GROUP BY 1 ORDER BY 2 DESC;
SELECT received_at::date d, source, count(*) FROM usage_event WHERE event_type='share' GROUP BY 1,2 ORDER BY 1 DESC;

-- Browser-only features (diagram export, search palette, …)
SELECT source, count(*), count(DISTINCT visitor_hash) FROM usage_event WHERE event_type='feature' AND device<>'bot' GROUP BY 1 ORDER BY 2 DESC;

-- Content pages that bring visitors
SELECT path, count(*) FROM usage_event WHERE event_type='page_view' AND device<>'bot'
  AND path NOT IN ('/', '/samples', '/about') AND path NOT LIKE '/go/%' GROUP BY 1 ORDER BY 2 DESC;

-- Size watch
SELECT pg_size_pretty(pg_total_relation_size('usage_event')), count(*) FROM usage_event;
```

Housekeeping:

```sql
DELETE FROM usage_event WHERE received_at < now() - interval '24 months';
VACUUM (ANALYZE) usage_event;
```

## Privacy

No personal data is persisted: the IP is hashed with a daily rotating salt and
discarded, the user agent is a standard browser string, and file names are
whatever the user uploaded/typed or the URL they pasted (never content).
