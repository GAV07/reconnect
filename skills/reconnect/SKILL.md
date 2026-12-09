---
name: reconnect
description: Work the user's LinkedIn network with the Reconnect connector. Use when the user asks who to reach out to, wants a morning brief on their network or deal pipeline, wants to find investors, partners, advisers or introducers, asks about a specific contact, wants outreach drafted, or reports that they contacted, met or heard back from someone.
---

# Reconnect

Reconnect holds the user's LinkedIn network (about 5,600 contacts) with enrichment, relationship scores, message history and a deal pipeline. It is reached through the **Reconnect** connector. The data is refreshed from LinkedIn exports by a pipeline on the user's Mac, so recent connections can be missing until the next import.

## What the user is trying to do

The user's role, goals and current projects are stored in their profile. Call `get_my_profile` before prioritizing or drafting anything, and judge who matters against it. Don't assume goals that aren't there.

Two pipeline roles:
- **buyer**: someone who could commit capital, become a client or partner on a deal, as described by the user's goals.
- **activator**: someone who can open doors or advise: ecosystem leaders, peers, lawyers and other advisers, board members, connectors.

Stages, in order: `target` → `contacted` → `responded` → `meeting` → `proposal` (materials or terms in their hands) → `won` (committed or partnered) / `lost`.

## Tools

| Need | Tool |
|---|---|
| Describe who you want ("people who run accelerator programs in Miami") | `search_people` (semantic, all contacts; enriched ones have richer detail) |
| Exact filters: company, city, industry, stage, connected since a date | `find_contacts` |
| Everything about one person before drafting | `get_contact` |
| The deal pipeline | `list_pipeline` |
| What needs attention today | `outreach_suggestions` |
| Network stats, data freshness | `network_overview` |
| The user's own role, goals, projects | `get_my_profile` |
| Move someone in the pipeline | `update_pipeline` |
| Keep a dated note | `add_note` |
| Record that the user reached out | `log_outreach` |

## Workflows

**Morning brief.** Call `outreach_suggestions` and `list_pipeline`. Lead with deals that need a next step (stale deals, then follow-ups due), then two or three new people worth contacting with one line each on why. Keep it short. Skip the brief if nothing changed.

**Finding the right people or introducers.** Run a few `search_people` queries that describe the person, not just keywords, and combine with `find_contacts` filters. Present a shortlist with why each fits. Tag people as `target` with a role only after the user agrees.

**Drafting outreach.** Call `get_contact` and `get_my_profile` first. Ground every message in real details: their current role, something from their headline or about, past conversation, shared history. Never invent facts. LinkedIn DMs: 3–4 sentences. Email: 4–5. Be genuine, not salesy. Match the stage:
- `target`, first touch: warm and specific to their work. A light, concrete reason to talk, not a pitch.
- `contacted` with no reply: one short, friendly nudge that adds something new.
- `responded` or `meeting`: confirm specifics, propose times, reference what they said.
- `proposal`: a brief, helpful follow-up that removes friction.
- activator ask: name the specific kind of person or organization the user hopes to meet, why, and make it easy to say no.

If the user is raising capital, securities rules may limit how an investment can be offered. Keep outreach to potential investors relationship-first, and don't put fundraising asks, return figures or offering terms in a draft unless the user supplies them for that message.

If the contact has an earlier draft in `outreach_queue`, use it as a starting point. Show the draft to the user. Don't send anything without approval.

**After the user acts.** When they say they messaged someone, call `log_outreach`. When something happened (a reply, a meeting, a proposal), add a note with `add_note` and suggest the stage change; apply it with `update_pipeline` once they confirm.

## Rules

- Change pipeline data, add notes or log outreach only when the user asks or confirms.
- Contacts marked "never suggest" are hidden from search and suggestions; don't work around that.
- Contact data is about real people. Don't share it beyond what the user's request needs.
