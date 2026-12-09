---
name: reconnect
description: Work the user's LinkedIn network for contract acquisition using the Reconnect connector. Use when the user asks who to reach out to, wants a morning brief on their network or deal pipeline, wants to find buyers or introducers for program design, facilitation or impact measurement work, asks about a specific contact, wants outreach drafted, or reports that they contacted, met or heard back from someone.
---

# Reconnect

Reconnect holds the user's LinkedIn network (about 5,600 contacts) with enrichment, relationship scores, message history and a contract-acquisition pipeline. It is reached through the **Reconnect** connector. The data is refreshed from LinkedIn exports by a pipeline on the user's Mac, so recent connections can be missing until the next import.

## What the user is trying to do

Turn their network into contracts for **program design, facilitation and impact measurement**. Call `get_my_profile` for their current role, goals and projects before drafting or prioritizing anything; don't assume them.

Two pipeline roles:
- **buyer**: someone who could hire the user or control budget for this work, such as foundation and nonprofit leaders, program directors, government and education leaders, and consulting firms that subcontract facilitation.
- **activator**: someone who won't buy but can introduce the user to buyers: connectors, investors, board members, peers at partner organizations.

Stages, in order: `target` → `contacted` → `responded` → `meeting` → `proposal` → `won` / `lost`.

## Tools

| Need | Tool |
|---|---|
| Describe who you want ("ED of a youth education nonprofit in Texas") | `search_people` (semantic, ~2,400 enriched profiles) |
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

**Finding buyers or activators.** Run a few `search_people` queries that describe the buyer, not just keywords, and combine with `find_contacts` filters. Present a shortlist with why each fits. Tag people as `target` with a role only after the user agrees.

**Drafting outreach.** Call `get_contact` and `get_my_profile` first. Ground every message in real details: their current role, something from their headline or about, past conversation, shared history. Never invent facts. LinkedIn DMs: 3–4 sentences. Email: 4–5. Be genuine, not salesy. Match the stage:
- `target`, first touch: warm and specific to their work. A light, concrete reason to talk, not a pitch.
- `contacted` with no reply: one short, friendly nudge that adds something new.
- `responded` or `meeting`: confirm specifics, propose times, reference what they said.
- `proposal`: a brief, helpful follow-up that removes friction.
- activator ask: name the specific kind of person or organization the user hopes to meet, why, and make it easy to say no.

If the contact has an earlier draft in `outreach_queue`, use it as a starting point. Show the draft to the user. Don't send anything without approval.

**After the user acts.** When they say they messaged someone, call `log_outreach`. When something happened (a reply, a meeting, a proposal), add a note with `add_note` and suggest the stage change; apply it with `update_pipeline` once they confirm.

## Rules

- Change pipeline data, add notes or log outreach only when the user asks or confirms.
- Contacts marked "never suggest" are hidden from search and suggestions; don't work around that.
- Contact data is about real people. Don't share it beyond what the user's request needs.
