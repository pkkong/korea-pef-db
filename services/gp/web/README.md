# GP runtime

This Flask application owns the GP directory, market page, GP/person profiles,
and ranking download. It reads only the GP public snapshot from Supabase. It
does not import or call the newsletter or LP application.

Run from the repository root after installing `requirements.txt`:

```sh
flask --app services.gp.web.app run --port 8773
```

Configure `SUPABASE_URL` and `SUPABASE_PUBLISHABLE_KEY` (or `SUPABASE_ANON_KEY`)
for this application independently. `NEWSLETTER_PUBLIC_URL`, `LP_PUBLIC_URL`, and
`GP_PUBLIC_URL` configure navigation only. No service-role key is needed for
public reads. See `env.example` for non-secret defaults.

Deploy this directory with the pure shared `service_assets.py` copied beside
`app.py`. The deployment bundle must include
`downloads/gp_ranking_datapack_2025YE.xlsx` to preserve the ranking download;
the runtime never fetches it from another service. Source generation and bundle
preparation belong to the GP pipeline, independently of newsletter publication.

Stored page hashes are verified before navigation links are rewritten. Per-page
caches expire after five minutes by default and may retain the last successful
page for up to an additional hour during read failures. A newly observed
snapshot invalidates all pages from the previous snapshot. `/health.json`
checks only GP data and reports stale delivery as degraded.

Last verified copy: `gp_last_good.py build` (run by the deploy workflow with
the public key) writes `last_good/gp-public-last-good.json.gz` only when every
page of the published snapshot reproduces its snapshot id. When live reads
fail, the runtime serves that packaged copy (`X-GP-Data-Source:
last-good-snapshot`, health `status: degraded`, `served_from: last_good`,
`publication`), returns 404 for pages it does not contain and 503 when no copy
is packaged. After a failure, live reads pause for `GP_LIVE_RETRY_SECONDS`
(default 30) per instance, then resume and switch to the newest snapshot. When
the live snapshot id equals a page already held, the page body is not re-read.
