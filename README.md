# Reconnect

Turns your LinkedIn network into something Claude can work with. A local pipeline imports your LinkedIn data export, enriches and scores contacts, and builds semantic-search embeddings. It then syncs everything to a cloud Postgres database. A small MCP connector serves that database to Claude, including Claude Duet, together with a skill describing how to use it.

```
LinkedIn export ──> local pipeline (SQLite) ──sync──> Railway Postgres ──> MCP connector ──> Claude / Claude Duet
                    import · enrich · score · embed    (pgvector)          (connector/)       + skills/reconnect
```

## What's here

| Path | What it does |
|---|---|
| `src/ingestion/` | LinkedIn export import (connections, messages, reactions, comments, endorsements, posts), CSV import, RapidAPI enrichment, user-profile inference |
| `src/llm/` | Rule-based and LLM pre-scoring, full reconnect scoring, data-completeness scoring |
| `src/pipeline/` | Daily pipeline, outreach queue, enrichment extraction and planning, profile text and embeddings |
| `src/sync/` | Push to and pull from the cloud DB, plus one-time `bootstrap` of an empty cloud DB |
| `src/database/` | SQLModel models and engines (local SQLite, cloud Postgres) |
| `connector/` | Remote MCP server (streamable HTTP) deployed on Railway |
| `skills/reconnect/` | Skill that teaches Claude the networking workflow and the connector's tools |
| `com.reconnect.daily-pipeline.plist.template` | macOS LaunchAgent to run the pipeline daily |

## Setup

Requires Python 3.11+.

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env   # then fill in OPENAI_API_KEY, RAPIDAPI_KEY, CLOUD_DB_URL
```

`CLOUD_DB_URL` is the Railway Postgres public TCP-proxy URL. To load a new, empty cloud database from your local data once:

```bash
reconnect sync bootstrap
```

## Daily use

1. Request your data export from LinkedIn (Settings → Data privacy → Get a copy of your data) and leave it in `~/Downloads`. The pipeline picks up the newest `*LinkedIn*Export*` zip or folder it hasn't imported yet.
2. Run the pipeline, or let the LaunchAgent run it at 8 AM:

```bash
reconnect pipeline run                 # import, prescore, enrich, score, queue, embed, sync
reconnect pipeline run --skip-enrich   # no RapidAPI spend
reconnect pipeline run --dump path/to/LinkedInDataExport.zip   # explicit zip, also updates your profile
```

Other commands: `reconnect contacts stats`, `reconnect queue stats`, `reconnect search embed`, `reconnect sync push|pull`.
After changing your goals in the profile, run `reconnect contacts prescore --all` to re-rate everyone's fit (about 112 batched gpt-4o-mini calls).

### Scheduling (macOS)

```bash
sed "s|__PROJECT_DIR__|$PWD|g" com.reconnect.daily-pipeline.plist.template > ~/Library/LaunchAgents/com.reconnect.daily-pipeline.plist
launchctl load ~/Library/LaunchAgents/com.reconnect.daily-pipeline.plist
```

Logs go to `logs/launchd-stdout.log` and `logs/launchd-stderr.log`.

## The MCP connector

`connector/server.py` exposes these tools:

- **Read:** `search_people` (semantic), `find_contacts`, `get_contact`, `list_pipeline`, `outreach_suggestions`, `network_overview`, `get_my_profile`
- **Write:** `update_pipeline`, `add_note`, `log_outreach`

Edits made through the connector sync back to your local database on the next `reconnect sync pull`. Push never overwrites newer cloud pipeline edits.

Deploy it as a Railway service in the same project as the database:

```bash
railway add --service reconnect-connector \
  --variables 'DATABASE_URL=${{Postgres.DATABASE_URL}}' \
  --variables CONNECTOR_TOKEN=<random 32+ chars> \
  --variables OPENAI_API_KEY=<key> --variables PORT=8080
railway up connector --path-as-root --service reconnect-connector
railway domain --service reconnect-connector --port 8080
```

The endpoint is `https://<domain>/mcp/<CONNECTOR_TOKEN>`, and that URL is the only credential, so keep it private. Add it in Claude under Settings → Connectors → Add custom connector. Upload the skill by zipping `skills/reconnect/` and adding it under Settings → Capabilities → Skills.

## Scoring

- **Pre-score:** rule-based signals (title, company, profile completeness, message history, fit with your profile) plus a batched LLM pass. Contacts are sorted into tiers that decide who gets enriched.
- **Enrichment:** RapidAPI LinkedIn profiles, `DAILY_ENRICH_BUDGET` a day, chosen in this order: deal-pipeline contacts, new connections (90 days), people you've messaged or engaged with, best goal fit, then a ~10% refresh of stale high-value profiles. Profiles LinkedIn can't find are retried after 90 days, not daily (`src/pipeline/enrichment_planner.py`).
- **Full score:** an LLM rubric over the enriched profile, weighted by your goals and stored preferences.

## Configuration

Set these in `.env`. See `.env.example` for the full list.

| Variable | Default | Description |
|---|---|---|
| `DATABASE_PATH` | `data/reconnect.db` | Local SQLite database |
| `CLOUD_DB_URL` | none | Cloud Postgres the pipeline syncs to |
| `OPENAI_API_KEY`, `OPENAI_MODEL` | `gpt-4o-mini` | Scoring, summaries, embeddings |
| `RAPIDAPI_KEY` | none | LinkedIn profile enrichment |
| `DAILY_ENRICH_BUDGET` | `60` | Max contacts enriched per run (order: `src/pipeline/enrichment_planner.py`) |
| `DAILY_QUEUE_SIZE` | `20` | Max outreach queue items per run |
| `MIN_QUEUE_SCORE` | `40` | Minimum reconnect score to enter the queue |
| `LINKEDIN_DATA_FOLDER`, `LINKEDIN_EXPORT_PATTERN` | `~/Downloads`, `*LinkedIn*Export*` | Where auto-import looks |

## Development

```bash
pytest
ruff check src tests connector
```
