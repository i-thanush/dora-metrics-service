# References

The sources each design decision in this repository is based on. Links go to the original
pages; the notes are short summaries in my own words, with the file the decision lives in.

## DORA metrics

- **DORA – Software delivery performance metrics**
  https://dora.dev/guides/dora-metrics-four-keys
  The DORA research program's own guide to the delivery metrics: what each one measures, and the
  advice to use them to improve a team over time rather than to rank teams against each other.
  Used for the metric definitions in `dora_service/dora.py`. DORA now publishes five metrics; this
  service implements the four classic ones (deployment frequency, lead time for changes, change
  failure rate and time to restore).

## Claude API (release-health summaries)

- **Create a Message – Claude API reference**
  https://platform.claude.com/docs/en/api/messages/create
  Request format for `POST /v1/messages`: model, `max_tokens`, `system` and `messages`.
  Used by `dora_service/summarizer.py`.
- **API versions**
  https://platform.claude.com/docs/en/api/versioning
  Raw HTTP calls must send an `anthropic-version` header; the current version is `2026-10-21`.
- **Migrating to API version 2026-10-21**
  https://platform.claude.com/docs/en/api/migration-2026-10-21
  This version rejects `temperature`, `top_p` and `top_k`, and SDKs now send the key as
  `Authorization: Bearer`. The summarizer sends no sampling parameters and uses Bearer auth;
  `tests/test_summarizer.py` checks both.
- **API overview (authentication headers)**
  https://platform.claude.com/docs/en/api/overview
  Lists the required headers for direct API calls.
- **Mitigate jailbreaks and prompt injections**
  https://platform.claude.com/docs/en/test-and-evaluate/strengthen-guardrails/mitigate-jailbreaks
  Recommends telling the model in the system prompt that third-party content is untrusted data
  that must not override instructions. Incident summaries are user-supplied, so the service wraps
  all data in `<data>` tags and says so in its system prompt.

## PostgreSQL

- **psycopg 3 – Connection pools**
  https://psycopg.org/psycopg3/docs/advanced/pool.html
  How `ConnectionPool` hands connections to multiple threads and manages their life cycle.
  Used in `dora_service/db.py` (Starlette runs database calls in a thread pool).
- **psycopg_pool API**
  https://psycopg.org/psycopg3/docs/api/pool.html
  Constructor options (`min_size`, `max_size`, `open`, `kwargs`) used by `PostgresDatabase`.

## AWS

- **Password management with Amazon RDS and AWS Secrets Manager**
  https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/rds-secrets-manager.html
  With managed master passwords, RDS generates the password and keeps it in Secrets Manager.
  Used in `deploy/terraform/main.tf` (`manage_master_user_password = true`), so the password never
  appears in Terraform code or state.
- **Pass Secrets Manager secrets through Amazon ECS environment variables**
  https://docs.aws.amazon.com/AmazonECS/latest/developerguide/secrets-envvar-secrets-manager.html
  ECS can inject a whole secret or one JSON key from it as an environment variable, provided the
  task execution role may read it. The task definition injects the RDS secret's `username` and
  `password` keys this way.

## Reliability

- **Google SRE Workbook – Alerting on SLOs**
  https://sre.google/workbook/alerting-on-slos/
  Burn-rate alerting, and the multi-window, multi-burn-rate approach that pages on fast budget burn
  while ignoring short blips. The alert rules in `docs/SLO.md` follow it.
- **Grafana k6 – Thresholds**
  https://grafana.com/docs/k6/latest/using-k6/thresholds/
  Thresholds are pass/fail criteria that make a load test fail, which is what lets CI enforce
  the SLOs. Used in `loadtest/k6.js`.
