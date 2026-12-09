"""Reconnect MCP connector: lets Claude (and Claude Duet) search and update your network.

Runs as a remote MCP server (streamable HTTP) on Railway, next to the Reconnect
Postgres, and reads/writes the same tables the local pipeline syncs.

Environment:
    DATABASE_URL     Postgres URL (on Railway: ${{Postgres-gJD3.DATABASE_URL}}, private network)
    CONNECTOR_TOKEN  Secret path segment; the MCP endpoint is /mcp/<CONNECTOR_TOKEN>
    OPENAI_API_KEY   For semantic search (query embeddings). Optional: without it,
                     search_people falls back to keyword matching.
    PORT             HTTP port (Railway sets this)

The endpoint URL is the only credential, so treat it like a password.
"""

import os
import uuid
from datetime import date
from typing import Any, Optional

import httpx
import psycopg
import uvicorn
from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from psycopg.rows import dict_row
from starlette.requests import Request
from starlette.responses import JSONResponse

DATABASE_URL = os.environ.get("DATABASE_URL", "")
CONNECTOR_TOKEN = os.environ.get("CONNECTOR_TOKEN", "")
OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY", "")
EMBEDDING_MODEL = "text-embedding-3-small"  # same as src/pipeline/embeddings.py

STAGES = ["target", "contacted", "responded", "meeting", "proposal", "won", "lost"]
ROLES = ["buyer", "activator"]

READ = ToolAnnotations(read_only_hint=True, open_world_hint=False)
WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=False)

# Columns for a one-line contact summary. "current_role" must be quoted in Postgres.
CARD = """
    c.id, c.name, c."current_role" AS role, c.current_company AS company,
    c.enriched_industry AS industry, coalesce(c.enriched_city, c.location) AS city,
    c.enriched_headline AS headline, round(c.reconnect_score::numeric, 1)::float8 AS reconnect_score,
    c.acquisition_role, c.pipeline_stage,
    c.connected_on::date AS connected_on, c.last_contacted_at::date AS last_contacted
"""
VISIBLE = "(c.user_priority IS NULL OR c.user_priority <> 'never')"
NOW_UTC = "(now() AT TIME ZONE 'utc')"  # columns are naive UTC timestamps

INSTRUCTIONS = """\
Reconnect holds the user's LinkedIn network (~5,600 contacts) with enrichment, \
relationship scores, conversation history and a deal pipeline.

Call get_my_profile for the user's role, goals and current projects, and judge \
who matters against them. Pipeline roles: "buyer" (could commit capital, become \
a client or join a deal) or "activator" (could introduce or advise). Pipeline \
stages, in order: target, contacted, responded, meeting, proposal, won, lost.

Use search_people for descriptive questions ("foundation program officers in \
Houston"), find_contacts for exact filters, get_contact before drafting outreach, \
and outreach_suggestions for a daily brief. Only change pipeline data, add notes \
or log outreach when the user asks or confirms. Contacts the user marked \
"never suggest" are hidden from search and suggestions.\
"""

mcp = MCPServer(name="Reconnect", instructions=INSTRUCTIONS)


async def _db() -> psycopg.AsyncConnection:
    return await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row)


async def _query(sql: str, params: Any = None) -> list[dict]:
    async with await _db() as conn:
        cur = await conn.execute(sql, params)
        return await cur.fetchall()


def _clip(text: Optional[str], n: int = 600) -> Optional[str]:
    if not text:
        return text
    return text if len(text) <= n else text[:n].rstrip() + "…"


def _limit(n: int, hi: int = 50) -> int:
    return max(1, min(int(n), hi))


async def _embed(text: str) -> list[float]:
    async with httpx.AsyncClient(timeout=30) as client:
        r = await client.post(
            "https://api.openai.com/v1/embeddings",
            headers={"Authorization": f"Bearer {OPENAI_API_KEY}"},
            json={"model": EMBEDDING_MODEL, "input": text},
        )
        r.raise_for_status()
        return r.json()["data"][0]["embedding"]


async def _contact_exists(conn: psycopg.AsyncConnection, contact_id: str) -> Optional[dict]:
    cur = await conn.execute(f"SELECT {CARD} FROM connections c WHERE c.id = %s", (contact_id,))
    return await cur.fetchone()


# ── Read tools ────────────────────────────────────────────────────────────────


@mcp.tool(annotations=READ)
async def search_people(query: str, limit: int = 15) -> dict:
    """Semantic search over the network by meaning, e.g. "ex-consultants now running
    foundations" or "people who post about impact measurement". Returns the best
    matches with similarity scores. Every contact is indexed; enriched profiles carry
    more detail (headline, about, career, skills). Use find_contacts for exact filters
    (company, city, stage, dates)."""
    limit = _limit(limit)
    if not OPENAI_API_KEY:
        result = await find_contacts(text=query, limit=limit)
        result["note"] = "Semantic search unavailable (no OPENAI_API_KEY); showing keyword matches."
        return result

    vec = "[" + ",".join(f"{x:.7f}" for x in await _embed(query)) + "]"
    rows = await _query(
        f"""
        SELECT {CARD},
               round((1 - (c.profile_embedding <=> %(v)s::vector))::numeric, 3)::float8 AS similarity
        FROM connections c
        WHERE c.profile_embedding IS NOT NULL AND {VISIBLE}
        ORDER BY c.profile_embedding <=> %(v)s::vector
        LIMIT %(n)s
        """,
        {"v": vec, "n": limit},
    )
    indexed = await _query("SELECT count(profile_embedding) AS n, count(*) AS total FROM connections")
    return {
        "query": query,
        "results": [r for r in rows if r["similarity"] >= 0.2],
        "indexed_contacts": indexed[0]["n"],
        "total_contacts": indexed[0]["total"],
    }


@mcp.tool(annotations=READ)
async def find_contacts(
    text: Optional[str] = None,
    company: Optional[str] = None,
    industry: Optional[str] = None,
    city: Optional[str] = None,
    role: Optional[str] = None,
    acquisition_role: Optional[str] = None,
    pipeline_stage: Optional[str] = None,
    connected_since: Optional[str] = None,
    limit: int = 25,
    offset: int = 0,
) -> dict:
    """Filter contacts with exact criteria. All filters are optional and combined with
    AND; text filters are case-insensitive substring matches. `text` searches name,
    role, company, headline and industry. `connected_since` is a date (YYYY-MM-DD) and
    sorts newest connections first; otherwise results are sorted by reconnect score.
    `acquisition_role` is buyer or activator; `pipeline_stage` is one of target,
    contacted, responded, meeting, proposal, won, lost (or "any" for anyone in the
    pipeline)."""
    where, params = [VISIBLE], {}

    def like(col_sql: str, key: str, value: Optional[str]):
        if value:
            where.append(f"{col_sql} ILIKE %({key})s")
            params[key] = f"%{value.strip()}%"

    if text:
        where.append(
            """(c.name ILIKE %(t)s OR c."current_role" ILIKE %(t)s OR c.current_company ILIKE %(t)s
                OR c.enriched_headline ILIKE %(t)s OR c.enriched_industry ILIKE %(t)s)"""
        )
        params["t"] = f"%{text.strip()}%"
    like("c.current_company", "company", company)
    like("c.enriched_industry", "industry", industry)
    like("coalesce(c.enriched_city, c.location)", "city", city)
    like('c."current_role"', "role", role)
    if acquisition_role:
        where.append("c.acquisition_role = %(ar)s")
        params["ar"] = acquisition_role.strip().lower()
    if pipeline_stage == "any":
        where.append("c.pipeline_stage IS NOT NULL")
    elif pipeline_stage:
        where.append("c.pipeline_stage = %(ps)s")
        params["ps"] = pipeline_stage.strip().lower()
    order = "c.reconnect_score DESC NULLS LAST, c.name"
    if connected_since:
        where.append("c.connected_on >= %(since)s")
        params["since"] = date.fromisoformat(connected_since)
        order = "c.connected_on DESC, c.name"

    clause = " AND ".join(where)
    params.update(n=_limit(limit), off=max(0, int(offset)))
    rows = await _query(
        f"SELECT {CARD} FROM connections c WHERE {clause} ORDER BY {order} LIMIT %(n)s OFFSET %(off)s",
        params,
    )
    total = await _query(f"SELECT count(*) AS n FROM connections c WHERE {clause}", params)
    return {"total_matches": total[0]["n"], "offset": params["off"], "results": rows}


@mcp.tool(annotations=READ)
async def get_contact(contact_id: Optional[str] = None, name: Optional[str] = None) -> dict:
    """Full profile for one contact: role, company, enrichment (headline, about,
    education), relationship and engagement history, conversation summary, pipeline
    status, notes and any drafted outreach. Pass contact_id, or a name (if several
    people match, the candidates are returned instead)."""
    if not contact_id and not name:
        return {"error": "Pass contact_id or name."}
    if not contact_id:
        cands = await _query(
            f"SELECT {CARD} FROM connections c WHERE c.name ILIKE %s ORDER BY c.reconnect_score DESC NULLS LAST LIMIT 10",
            (f"%{name.strip()}%",),
        )
        exact = [c for c in cands if c["name"].lower() == name.strip().lower()]
        if len(exact) == 1:
            cands = exact
        if len(cands) != 1:
            return {"match": "ambiguous" if cands else "none", "candidates": cands}
        contact_id = cands[0]["id"]

    async with await _db() as conn:
        cur = await conn.execute(
            """
            SELECT c.id, c.name, c.email, c.linkedin_url, c."current_role" AS role,
                   c.current_company AS company, c.location, c.connected_on::date AS connected_on,
                   c.enriched_headline AS headline, c.enriched_industry AS industry,
                   c.enriched_city AS city, c.enriched_country AS country,
                   c.enriched_seniority AS seniority, c.enriched_school AS school,
                   c.education_text,
                   coalesce(c.raw_enrichment::jsonb ->> 'about',
                            c.raw_enrichment::jsonb -> 'data' ->> 'about') AS about,
                   c.reconnect_score, c.score_reasoning, c.relationship_strength,
                   c.message_count, c.last_message_date::date AS last_message_date,
                   c.conversation_status, c.conversation_summary,
                   c.engagement_score, c.engagement_direction,
                   c.last_engagement_date::date AS last_engagement_date,
                   c.endorsement_count, c.has_recommendation,
                   c.last_contacted_at::date AS last_contacted, c.latest_signal,
                   c.cadence_due_at::date AS follow_up_due, c.user_priority,
                   c.acquisition_role, c.pipeline_stage, c.pipeline_notes,
                   c.pipeline_updated_at::date AS pipeline_updated, c.notes
            FROM connections c WHERE c.id = %s
            """,
            (contact_id,),
        )
        contact = await cur.fetchone()
        if not contact:
            return {"error": f"No contact with id {contact_id}."}
        for key in ("about", "conversation_summary", "score_reasoning", "education_text"):
            contact[key] = _clip(contact[key])

        cur = await conn.execute(
            "SELECT note_text, created_at::date AS date FROM contact_notes WHERE connection_id = %s ORDER BY created_at DESC LIMIT 10",
            (contact_id,),
        )
        contact["recent_notes"] = await cur.fetchall()
        cur = await conn.execute(
            """SELECT signal_type, count(*) AS n, max(signal_date)::date AS latest
               FROM engagement_signals WHERE connection_id = %s GROUP BY 1 ORDER BY 2 DESC""",
            (contact_id,),
        )
        contact["engagement"] = await cur.fetchall()
        cur = await conn.execute(
            """SELECT id AS queue_item_id, status, channel, why_today, signal, draft_subject, draft_message,
                      created_at::date AS created
               FROM outreach_queue WHERE connection_id = %s ORDER BY created_at DESC LIMIT 3""",
            (contact_id,),
        )
        queue = await cur.fetchall()
        for q in queue:
            q["draft_message"] = _clip(q["draft_message"], 1200)
        contact["outreach_queue"] = queue
    return contact


@mcp.tool(annotations=READ)
async def list_pipeline(stage: Optional[str] = None, acquisition_role: Optional[str] = None) -> dict:
    """The deal pipeline: counts per stage and the contacts in it
    (anyone with a stage or a buyer/activator role), optionally filtered by stage or
    role. Stages in order: target, contacted, responded, meeting, proposal, won, lost."""
    where, params = ["(c.pipeline_stage IS NOT NULL OR c.acquisition_role IS NOT NULL)"], {}
    if stage:
        where.append("c.pipeline_stage = %(s)s")
        params["s"] = stage.strip().lower()
    if acquisition_role:
        where.append("c.acquisition_role = %(r)s")
        params["r"] = acquisition_role.strip().lower()
    order = "CASE c.pipeline_stage " + " ".join(f"WHEN '{s}' THEN {i}" for i, s in enumerate(STAGES)) + " ELSE 99 END"
    rows = await _query(
        f"""SELECT {CARD}, c.pipeline_notes, c.pipeline_updated_at::date AS pipeline_updated
            FROM connections c WHERE {' AND '.join(where)}
            ORDER BY {order}, c.pipeline_updated_at DESC NULLS LAST""",
        params,
    )
    counts = await _query(
        "SELECT coalesce(pipeline_stage, 'no stage') AS stage, count(*) AS n FROM connections "
        "WHERE pipeline_stage IS NOT NULL OR acquisition_role IS NOT NULL GROUP BY 1"
    )
    return {"stage_counts": {r["stage"]: r["n"] for r in counts}, "contacts": rows}


@mcp.tool(annotations=READ)
async def get_my_profile() -> dict:
    """The user's own profile: name, role, company, headline, goals and current
    projects. Use it when drafting outreach so messages reflect what the user is
    working on."""
    rows = await _query(
        """SELECT name, "current_role" AS role, company, industry, headline,
                  about_summary, goals, current_projects, interests, posting_themes,
                  goals_structured, updated_at::date AS updated
           FROM user_profile WHERE id = 1"""
    )
    return rows[0] if rows else {"error": "No user profile stored."}


@mcp.tool(annotations=READ)
async def outreach_suggestions(limit: int = 10) -> dict:
    """What deserves attention today: pipeline deals with no update in 14+ days,
    follow-ups that are due, and the top pending outreach ideas from the pipeline
    (with the reason and a draft when one exists). Good for a morning brief."""
    n = _limit(limit, 25)
    stale = await _query(
        f"""SELECT {CARD}, c.pipeline_notes, c.pipeline_updated_at::date AS pipeline_updated
            FROM connections c
            WHERE c.pipeline_stage IN ('target','contacted','responded','meeting','proposal')
              AND (c.pipeline_updated_at IS NULL OR c.pipeline_updated_at < {NOW_UTC} - interval '14 days')
              AND {VISIBLE}
            ORDER BY c.pipeline_updated_at NULLS FIRST LIMIT %s""",
        (n,),
    )
    due = await _query(
        f"""SELECT {CARD}, c.cadence_due_at::date AS follow_up_due, c.latest_signal
            FROM connections c
            WHERE c.cadence_due_at <= {NOW_UTC} AND {VISIBLE}
            ORDER BY c.cadence_due_at LIMIT %s""",
        (n,),
    )
    queued = await _query(
        f"""SELECT q.id AS queue_item_id, q.why_today, q.signal, q.channel,
                   q.draft_message, q.created_at::date AS queued_on, {CARD}
            FROM outreach_queue q JOIN connections c ON c.id = q.connection_id
            WHERE q.status = 'pending_review' AND {VISIBLE}
            ORDER BY q.created_at DESC, q.priority_score DESC NULLS LAST LIMIT %s""",
        (n,),
    )
    for q in queued:
        q["draft_message"] = _clip(q["draft_message"], 500)
    return {"stale_pipeline_deals": stale, "follow_ups_due": due, "queued_outreach": queued}


@mcp.tool(annotations=READ)
async def network_overview() -> dict:
    """Big-picture stats: contact totals, recent connections, pipeline counts, top
    industries and cities, and when the data was last refreshed."""
    async with await _db() as conn:

        async def one(sql: str) -> list[dict]:
            cur = await conn.execute(sql)
            return await cur.fetchall()

        totals = (await one(
            f"""SELECT count(*) AS contacts,
                       count(profile_embedding) AS semantically_indexed,
                       count(*) FILTER (WHERE connected_on >= {NOW_UTC} - interval '30 days') AS connected_last_30_days,
                       count(*) FILTER (WHERE connected_on >= {NOW_UTC} - interval '90 days') AS connected_last_90_days,
                       count(*) FILTER (WHERE user_priority = 'never') AS hidden_never_suggest,
                       max(updated_at)::date AS data_last_updated
                FROM connections"""
        ))[0]
        totals["pipeline"] = {
            r["stage"]: r["n"]
            for r in await one(
                "SELECT pipeline_stage AS stage, count(*) AS n FROM connections WHERE pipeline_stage IS NOT NULL GROUP BY 1"
            )
        }
        totals["roles"] = {
            r["role"]: r["n"]
            for r in await one(
                "SELECT acquisition_role AS role, count(*) AS n FROM connections WHERE acquisition_role IS NOT NULL GROUP BY 1"
            )
        }
        totals["top_industries"] = await one(
            "SELECT enriched_industry AS industry, count(*) AS n FROM connections WHERE enriched_industry IS NOT NULL GROUP BY 1 ORDER BY 2 DESC LIMIT 10"
        )
        totals["top_cities"] = await one(
            "SELECT enriched_city AS city, count(*) AS n FROM connections WHERE enriched_city IS NOT NULL GROUP BY 1 ORDER BY 2 DESC LIMIT 10"
        )
        last_run = await one("SELECT max(completed_at)::date AS d FROM pipeline_runs WHERE status = 'completed'")
        totals["last_pipeline_run"] = last_run[0]["d"]
    return totals


# ── Write tools ───────────────────────────────────────────────────────────────


@mcp.tool(annotations=WRITE)
async def update_pipeline(
    contact_id: str,
    stage: Optional[str] = None,
    acquisition_role: Optional[str] = None,
    pipeline_notes: Optional[str] = None,
) -> dict:
    """Set a contact's pipeline stage, buyer/activator role, or pipeline status note.
    buyer = could commit capital, become a client or join a deal; activator = could introduce or advise.
    Only pass what should change. stage: target, contacted, responded, meeting,
    proposal, won, lost, or "none" to take them out of the pipeline. acquisition_role:
    buyer, activator, or "none". pipeline_notes replaces the current short status
    note; use add_note to keep a history instead."""
    sets, params = [], {"id": contact_id}
    if stage is not None:
        s = stage.strip().lower()
        if s not in STAGES + ["none"]:
            return {"error": f"stage must be one of {STAGES} or 'none'."}
        sets.append("pipeline_stage = %(stage)s")
        params["stage"] = None if s == "none" else s
    if acquisition_role is not None:
        r = acquisition_role.strip().lower()
        if r not in ROLES + ["none"]:
            return {"error": f"acquisition_role must be one of {ROLES} or 'none'."}
        sets.append("acquisition_role = %(role)s")
        params["role"] = None if r == "none" else r
    if pipeline_notes is not None:
        sets.append("pipeline_notes = %(notes)s")
        params["notes"] = pipeline_notes.strip() or None
    if not sets:
        return {"error": "Nothing to change: pass stage, acquisition_role or pipeline_notes."}

    async with await _db() as conn:
        if not await _contact_exists(conn, contact_id):
            return {"error": f"No contact with id {contact_id}."}
        await conn.execute(
            f"UPDATE connections SET {', '.join(sets)}, pipeline_updated_at = {NOW_UTC} WHERE id = %(id)s",
            params,
        )
        cur = await conn.execute(
            f"SELECT {CARD}, c.pipeline_notes FROM connections c WHERE c.id = %s", (contact_id,)
        )
        return {"updated": await cur.fetchone()}


@mcp.tool(annotations=WRITE)
async def add_note(contact_id: str, text: str) -> dict:
    """Add a dated note to a contact (meeting notes, what they're working on, how you
    can help). Notes are kept as a history and shown by get_contact."""
    if not text.strip():
        return {"error": "Note text is empty."}
    async with await _db() as conn:
        contact = await _contact_exists(conn, contact_id)
        if not contact:
            return {"error": f"No contact with id {contact_id}."}
        await conn.execute(
            f"""INSERT INTO contact_notes (id, connection_id, note_text, created_at, updated_at)
                VALUES (%s, %s, %s, {NOW_UTC}, {NOW_UTC})""",
            (str(uuid.uuid4()), contact_id, text.strip()),
        )
    return {"added_note_for": contact["name"]}


@mcp.tool(annotations=WRITE)
async def log_outreach(contact_id: str, channel: str, summary: str) -> dict:
    """Record that the user reached out to a contact (channel: linkedin, email, text,
    call, in_person). Sets their last-contacted date to today and adds a note with the
    summary, so they drop out of reconnect suggestions for a while."""
    async with await _db() as conn:
        contact = await _contact_exists(conn, contact_id)
        if not contact:
            return {"error": f"No contact with id {contact_id}."}
        await conn.execute(
            f"UPDATE connections SET last_contacted_at = {NOW_UTC}, updated_at = {NOW_UTC} WHERE id = %s",
            (contact_id,),
        )
        await conn.execute(
            f"""INSERT INTO contact_notes (id, connection_id, note_text, created_at, updated_at)
                VALUES (%s, %s, %s, {NOW_UTC}, {NOW_UTC})""",
            (str(uuid.uuid4()), contact_id, f"[Outreach via {channel.strip()}] {summary.strip()}"),
        )
    return {"logged_outreach_for": contact["name"]}


@mcp.custom_route("/health", methods=["GET"])
async def health(_: Request) -> JSONResponse:
    return JSONResponse({"ok": True})


def main() -> None:
    if not DATABASE_URL or len(CONNECTOR_TOKEN) < 24:
        raise SystemExit("Set DATABASE_URL and a CONNECTOR_TOKEN of at least 24 characters.")
    app = mcp.streamable_http_app(
        streamable_http_path=f"/mcp/{CONNECTOR_TOKEN}",
        stateless_http=True,
        json_response=True,
        host="0.0.0.0",
    )
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", "8080")), proxy_headers=True)


if __name__ == "__main__":
    main()
