"""Support SLA snapshot for the "Support Report" dashboard tab - the "5
metrics" from Stellic's `support-sla-dashboard` Claude Skill, computed live
from Intercom instead of that skill's Notion-maintained register (this tab
has no persistent per-ticket store, hand-maintained columns, or per-PDL
breakdown - those require the skill's manually-uploaded Vitally CSV, which
isn't available to this service; it shows area-level totals only).

## The 5 metrics (Key User tickets only - see the skill for the full spec)
1. Total open KU tickets - open + snoozed, excluding "Resolved", "Waiting
   on fix confirmation", "Won't fix", and "Submitted feature request".
   "Waiting on Partner (Info needed)" and "Waiting on Partner (confirm
   resolution)" stay in this count. A ticket can carry one of the excluded
   statuses while its conversation is still technically open in Intercom.
2. New KU tickets this week - created since the start of the current
   calendar week, regardless of current state.
3. KU tickets closed this week - first closed (`statistics.first_close_at`)
   since the start of the current calendar week, regardless of when
   created.
4. Out of first-response SLA - no genuine admin/bot reply within
   `FR_TARGET_HOURS` *business* hours (weekends don't tick), including
   never-answered.
5. Out of resolution SLA - the resolution clock is still running, the
   ticket is older than `RES_TARGET_DAYS` calendar days, AND priority is
   Urgent or High. A status in `RESOLVED_TICKET_STATES` has stopped that
   clock, so it is not a live miss here (the weekly cohort still grades
   Met or Breached at the stop).

"This week" (metrics 2 and 3) is a **calendar week-to-date** counter, not a
rolling trailing-N-days window: it's everything since the most recent
Monday 00:00 *Pacific time* (`_current_week_start` - Pacific to match how
the team refers to dates day-to-day elsewhere, e.g.
`notion_report.py:_PACIFIC`), so it grows through the week and snaps back
down to (near) zero at each Monday reset - a genuine week-to-date number
rather than an always-full "last 7 days" figure. This matters once this
report runs on a schedule (a daily cron, say): each day's snapshot reflects
that day's actual progress through the week, not a smeared-out trailing
average.

"Open" always means Intercom state `open` **or** `snoozed` - snoozing is a
working convenience, not a resolution (the skill's own hard rule, born from
a ticket that sat snoozed and invisible for weeks).

## Why some tickets need an extra API call
The first-response clock stops at the earliest Stellic message to the
partner: a conversation part from an admin or bot with a non-empty `body`,
excluding internal notes (`note`, `note_and_reopen`, `note_and_unsnooze`).
An assignment that includes a message counts, because that text lives on
the assignment part. `statistics.first_admin_reply_at` does not: Intercom
leaves it null for some admin-initiated and escalated conversations, and
when it is set it often points at a later `comment`, skipping an earlier
assignment that already carried the reply. So the parts scan wins whenever
it finds an earlier body (`_first_reply_at`). Parts are fetched for the
engagement series (`_collect_stellic_responses`, cached per ticket) and,
for open Key User tickets and cohort tickets that still have no statistic,
by `_verify_replies`.

## Product Area mapping
Intercom's "Product Area" custom attribute (conversation- or ticket-level,
matched by prefix - e.g. "Progress: Foo" still counts as "Progress", same
as the skill's `match()`) is mapped to this dashboard's squad keys via
`AREAS`, in display order (no "Dev-ex" - it has no customer-facing
Intercom area, so it was dropped from the table entirely rather than
showing an always-"—" column).

## Ticket-level detail (drill-down)
Each squad's metrics also carry the underlying ticket list
(`openKUTickets`/`newKUTickets`/`closedKUTickets`) so the dashboard can show
"which tickets" behind a number without a second live Intercom call - the
"out of first response" / "out of resolution" rows are just a client-side
filter over `openKUTickets` (`firstResponseSLA != "Met"` /
`outOfResolutionSLA`), since every open KU ticket already carries both
flags. Two different "who" fields are included per ticket:
- `userName` - the individual requester. For a normal (`user`-authored)
  conversation this is just `source.author.name`. But a sizeable chunk of
  tickets are *admin-initiated* (created via API/integration, or on a
  customer's behalf) - there `source.author` is a Stellic admin/bot (often
  literally named "Support Team"), which isn't a customer name at all and
  would be misleading here. For those, the real requester is looked up
  from the conversation's linked `contacts` entry via a batched
  `/contacts/search` (`id IN [...]`) call - see
  `_build_contact_name_map` - rather than trusting `source.author`.
- `partnerName` - the institution, resolved by `partner_identity.py`
  (shared with `partner_insights.py`) the same way as the skill's
  `resolve_partner`: the conversation's `company.name` if present, else the
  partner code embedded in a contact's `external_id` (commonly
  `<user>@<code>`, e.g. `cjp260@newcastle`) looked up against a
  `company_id -> name` map built once per refresh from `list_companies`,
  else the requester's email domain against a small manual map for a few
  known non-obvious domains (`partner_identity.DOMAIN_TO_PARTNER`).
  Unmatched stays "(unknown)" rather than guessing.
- `partnerExternalId` - that same short code (`company.company_id`, else the
  code after `@` in a contact's `external_id`), so the Partner Report can
  match a partner to the PDL sheet. Empty when the conversation has neither.

## Trend history
Every time this module actually runs (a cache-miss GET or a forced
Update - *not* every page load, which usually just reads the 24h cache -
see `server.py`'s `_get_support_report`), it appends one snapshot of the
top table's numbers to a small history log in the same cache backend
(`cache.read_raw`/`write_raw`, bypassing the usual TTL/version wrapping
since this is an accumulating log, not a point-in-time entry). Each
snapshot records, per metric row, the Total plus each squad's value at
that moment - the dashboard's trend chart reads this via
`get_support_report_history` / `GET /api/support-report/history`. Capped
at `SUPPORT_REPORT_HISTORY_MAX_POINTS` (oldest points drop off) so the log
can't grow unbounded; recording is best-effort (wrapped so a storage
hiccup never breaks the report itself).

## Weekly SLA cohort bars (trend chart)
Each refresh also computes `weeklyCohorts` (last
`SUPPORT_REPORT_WEEKLY_COHORT_WEEKS` Pacific Monday weeks, one point per
week): Key User tickets **created** that week. Resolution bar = % of
Urgent/High in the cohort that **met** resolution SLA as of now: closed
within the 21-day window = Met; past 21 days (open or closed) = Breached;
still open and not yet past it = "Pending". The denominator is every
eligible ticket (Pending included), so recent weeks start low and rise as
tickets resolve; the UI shades the pending share
(`pctResolutionSlaPotential` is the ceiling). First-response bar = % of the cohort's tickets (any state) whose first reply
landed within the SLA window, graded like the drill-down table; tickets still
"Pending" (no reply yet, clock not run out) are excluded. Bars use
the chart's right axis (0–100%); the existing refresh history lines stay on
the left.

## Daily Stellic engagement series
`dailyEngagement` has one row per Pacific calendar day (from the start of the
cohort window through today, today partial): `byColumn[col].stellicResponses`
/ `ticketsResponded` plus the `tickets` behind them - how many customer-facing
replies Stellic *sent* on Key User tickets that day, whether or not those
tickets ever close. It's by reply date, not ticket-creation cohort, and covers
every Key User ticket touched in the window (the cohort pull is derived from
an `updated_at` search for this reason). A response = a human teammate's
non-note part with a body (`_stellic_response_times`; bots excluded unless
`ENGAGEMENT_COUNT_BOTS`). Reply times come from `conversation_parts`, cached
per ticket by `updated_at` (`_collect_stellic_responses`).

## Ticket type (from linked Linear issues)
Each ticket record has `ticketType`: the Linear **Issue Type** label (Bug,
Feature, Data Request, ...) of the Linear issue(s) linked to the ticket, joined
with ", " when several differ, or "-" when nothing is linked / no Issue Type
label. The link comes from the Linear-for-Intercom integration's internal notes
on the conversation ("Issue <a href=linear...>ID</a> was linked to the
conversation", status moves, "commented on"), read from the same
`conversation_parts` fetch as the engagement series and cached with it
(`_linear_issue_ids`). Labels are looked up in Linear by identifier (renamed or
moved issues resolve via Linear's old-identifier redirect) and cached for
`LINEAR_TYPE_CACHE_TTL_SECONDS`. "" means "not looked up yet" (cold cache).
"""

import html
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

from . import cache
from .intercom_client import IntercomClient
from .linear_client import LinearClient, chunked
from .partner_identity import build_company_map, partner_external_id, partner_name

# Matches `notion_report.py:_PACIFIC` - "this week" resets on Pacific-time
# Mondays, not UTC ones, to match how the team actually thinks about weeks.
_PACIFIC = ZoneInfo("America/Los_Angeles")

SUPPORT_REPORT_CACHE_KEY = "dashboard-support-report"

# Bump whenever this module's output shape or underlying metric logic
# changes - see `milestones_report.py:MILESTONES_REPORT_CACHE_VERSION` for
# why (same cache has no schema of its own).
SUPPORT_REPORT_CACHE_VERSION = 27

# Separate raw key (not versioned/aged like the main report - see
# `cache.read_raw`) for the trend chart's accumulating history log.
SUPPORT_REPORT_HISTORY_KEY = "dashboard-support-report-history"
# ~1.5 years of daily snapshots in storage (one point per real refresh); the
# chart reads only the most recent `SUPPORT_REPORT_TREND_CHART_MAX_POINTS`.
SUPPORT_REPORT_HISTORY_MAX_POINTS = 500
SUPPORT_REPORT_TREND_CHART_MAX_POINTS = 36

# Pacific Monday weeks for the trend chart's SLA cohort bars (one point per week).
SUPPORT_REPORT_WEEKLY_COHORT_WEEKS = 6

# Weekly "Stellic responses" engagement series (see `_collect_stellic_responses`).
# Per-ticket reply timestamps are cached here (raw, unversioned) keyed by the
# ticket's `updated_at`, so only tickets that changed get re-fetched.
ENGAGEMENT_CACHE_KEY = "dashboard-support-report-replies"
# Count automated (bot / Fin) replies as Stellic responses? Default no: the
# series is meant to show human engagement.
ENGAGEMENT_COUNT_BOTS = False
# Stop fetching new ticket parts once the whole refresh has been running this
# long. `vercel.json` caps `main.py` at 800s (the Pro plan maximum for this
# app's Python version). The Intercom searches alone can take ~200s, and the
# Linear label lookup plus the cache write still have to finish after this
# deadline, so it stops at 730s and leaves ~70s. A refresh that does not
# reach every ticket continues from the cache on the next run.
ENGAGEMENT_DEADLINE_SECONDS = 730.0
ENGAGEMENT_FETCH_CHUNK = 64

# Linear issue identifier -> its "Issue Type" label, cached raw (see
# `_issue_types_for`). Types almost never change, so a long TTL is fine.
LINEAR_TYPE_CACHE_KEY = "dashboard-support-report-linear-types"
LINEAR_TYPE_CACHE_TTL_SECONDS = 12 * 3600
LINEAR_ISSUE_TYPE_PARENT = "Issue Type"
LINEAR_LOOKUP_CHUNK = 40

INTERCOM_INBOX_PREFIX = "g60t55rg"

FR_TARGET_HOURS = 24.0
RES_TARGET_DAYS = 21.0

# Internal ticket-state labels (`ticket_custom_state_admin_label`) that stop
# the resolution clock even while the Intercom conversation is still
# open/snoozed. The plain "Waiting on partner" label does not: the ticket
# stays open and the clock keeps running.
RESOLVED_TICKET_STATES = frozenset(
    {
        "Resolved",
        "Waiting on fix confirmation",
        "Won't fix",
        "Submitted feature request",
        "Waiting on Partner (Info needed)",
        "Waiting on Partner (confirm resolution)",
    }
)

# These two stop the resolution clock (they are in `RESOLVED_TICKET_STATES`)
# but stay in the open-ticket count. Every other resolved-type status is
# left out of that count.
OPEN_COUNT_KEPT_STATES = frozenset(
    {
        "Waiting on Partner (Info needed)",
        "Waiting on Partner (confirm resolution)",
    }
)

# The 5 metric row keys, in table order - mirrors the frontend's
# `SUPPORT_REPORT_ROWS` (`static/app.js`) and each area's `_area_metrics`
# dict keys. Used by `_history_snapshot` to know which keys to log.
SUPPORT_REPORT_METRIC_KEYS: List[str] = [
    "totalOpenKU",
    "newKUThisWeek",
    "closedKUThisWeek",
    "outOfFirstResponseSLA",
    "outOfResolutionSLA",
]

# Intercom "Product Area" prefix -> this dashboard's squad key/label, in
# display order (per request: Progress, then Plan/Platform/Integration/
# Care/Explore - no Dev-ex, see module docstring).
AREAS: List[Dict[str, str]] = [
    {"squad": "PROG", "label": "Progress", "intercomArea": "Progress"},
    {"squad": "PLAN", "label": "Plan", "intercomArea": "Plan"},
    {"squad": "PLAT", "label": "Platform", "intercomArea": "Platform"},
    {"squad": "INT", "label": "Integration", "intercomArea": "Data & Integration"},
    {"squad": "CARE", "label": "Care", "intercomArea": "Care"},
    {"squad": "EXP", "label": "Explore", "intercomArea": "Explore"},
]
_AREA_BY_INTERCOM_NAME = {a["intercomArea"]: a["squad"] for a in AREAS if a["intercomArea"]}


def _match_prefix(value: str, prefix: str) -> bool:
    return value == prefix or value.startswith(prefix + ":")


def _conv_product_area(conversation: Dict[str, Any]) -> str:
    return (conversation.get("custom_attributes") or {}).get("Product Area") or ""


def _ticket_product_area(conversation: Dict[str, Any]) -> str:
    value = ((conversation.get("ticket") or {}).get("custom_attributes") or {}).get("Product Area")
    return (value.get("value") if isinstance(value, dict) else value) or ""


def _squad_for(conversation: Dict[str, Any]) -> Optional[str]:
    conv_area = _conv_product_area(conversation)
    ticket_area = _ticket_product_area(conversation)
    for intercom_area, squad in _AREA_BY_INTERCOM_NAME.items():
        if _match_prefix(conv_area, intercom_area) or _match_prefix(ticket_area, intercom_area):
            return squad
    return None


def _is_key_user(conversation: Dict[str, Any]) -> bool:
    attrs = conversation.get("custom_attributes") or {}
    return attrs.get("Key User for Support") is True or attrs.get("Star User for Support") is True


def _priority(conversation: Dict[str, Any]) -> Optional[str]:
    attrs = conversation.get("custom_attributes") or {}
    value = attrs.get("Priority")
    if value in ("Urgent", "High", "Medium", "Low"):
        return value
    urgency = ((conversation.get("ticket") or {}).get("custom_attributes") or {}).get("Urgency")
    urgency = urgency.get("value") if isinstance(urgency, dict) else urgency
    return urgency if urgency in ("Urgent", "High", "Medium", "Low") else None


def _ticket_state(conversation: Dict[str, Any]) -> str:
    return (conversation.get("ticket") or {}).get("ticket_custom_state_admin_label") or "(blank)"


def _is_ticket_resolved(conversation: Dict[str, Any]) -> bool:
    """Ticket status stops the resolution clock (`RESOLVED_TICKET_STATES`)."""
    return _ticket_state(conversation) in RESOLVED_TICKET_STATES


def _excluded_from_open_count(conversation: Dict[str, Any]) -> bool:
    """Resolved-type status that is also dropped from the open-ticket count.

    The Waiting on Partner statuses in `OPEN_COUNT_KEPT_STATES` stop the
    clock but remain open."""
    state = _ticket_state(conversation)
    return state in RESOLVED_TICKET_STATES and state not in OPEN_COUNT_KEPT_STATES


def _week_end(week_start: float) -> float:
    return week_start + 7 * 86400.0


def _list_week_starts(now: float, num_weeks: int) -> List[float]:
    """Pacific Monday 00:00 boundaries, oldest first, including the current week."""
    current = _current_week_start(now)
    return [current - i * 7 * 86400.0 for i in range(num_weeks - 1, -1, -1)]


def _resolution_close_ts(conversation: Dict[str, Any]) -> tuple:
    """`(epoch, source)` for when this ticket stopped its resolution clock, or
    `(None, None)` if it's still unresolved.

    - A status in `RESOLVED_TICKET_STATES` counts as finished even if the
      conversation is still open; Intercom's close stats may be stale from an earlier close
      then, so `updated_at` is used (or the latest close if the conversation
      is closed too).
    - A conversation that's open/snoozed and not in one of those states is **still open**,
      whatever its history: an earlier close (a reopened ticket) means
      nothing for the resolution SLA, so the clock keeps running.
    - A closed conversation uses its *latest* close (`last_close_at`, then
      `first_close_at`) - if it was reopened and closed again, the final
      close is the real one; falls back to `updated_at` when Intercom
      recorded neither (common for tickets closed via API/automation).
    """
    stats = conversation.get("statistics") or {}
    state = conversation.get("state")
    resolved = _is_ticket_resolved(conversation)
    updated = conversation.get("updated_at")

    if state != "closed":
        # Open or snoozed: only a resolved-type ticket status ends the clock.
        if resolved and updated:
            return updated, "updated_at (ticket resolved-type, conversation open)"
        return None, None

    if stats.get("last_close_at"):
        return stats["last_close_at"], "last_close_at"
    if stats.get("first_close_at"):
        return stats["first_close_at"], "first_close_at"
    if updated:
        return updated, "updated_at (no close timestamp)"
    return None, None


def _resolution_age_days_at(conversation: Dict[str, Any], eval_ts: float) -> Optional[float]:
    """Days from creation until the earlier of its close and `eval_ts` - the
    clock the 21-day resolution SLA runs against. `None` if the ticket
    didn't exist yet at `eval_ts`."""
    created = conversation.get("created_at")
    if not created or created >= eval_ts:
        return None
    close_ts, _ = _resolution_close_ts(conversation)
    end = min(eval_ts, close_ts) if close_ts else eval_ts
    return (end - created) / 86400.0


def _resolution_breached_at(conversation: Dict[str, Any], eval_ts: float) -> bool:
    if _priority(conversation) not in ("Urgent", "High"):
        return False
    age = _resolution_age_days_at(conversation, eval_ts)
    return age is not None and age > RES_TARGET_DAYS


def _live_out_of_resolution(conversation: Dict[str, Any], now: float) -> bool:
    """Open-queue resolution miss: Urgent/High, clock still running, and older
    than `RES_TARGET_DAYS`. A stopped clock is not a live miss; the weekly
    cohort grades that ticket Met or Breached at the stop instead."""
    if _is_ticket_resolved(conversation):
        return False
    created = conversation.get("created_at")
    return bool(
        created
        and (now - created) / 86400.0 > RES_TARGET_DAYS
        and _priority(conversation) in ("Urgent", "High")
    )


def _resolution_label(conversation: Dict[str, Any], eval_ts: float) -> str:
    """Weekly-cohort resolution SLA outcome for one ticket:

    - "Not eligible" - not Urgent/High (no resolution SLA applies).
    - "Breached"     - older than `RES_TARGET_DAYS` at close (or, if still
                       open, as of `eval_ts`).
    - "Met"          - closed within `RES_TARGET_DAYS`.
    - "Pending"      - still open and not yet past `RES_TARGET_DAYS`: no
                       outcome yet. It counts in the weekly bar's denominator
                       (all eligible tickets) but not its numerator, so the
                       bar is a lower bound that rises as tickets resolve.
    """
    if _priority(conversation) not in ("Urgent", "High"):
        return "Not eligible"
    age = _resolution_age_days_at(conversation, eval_ts)
    if age is None:
        return "Pending"
    if age > RES_TARGET_DAYS:
        return "Breached"
    close_ts, _ = _resolution_close_ts(conversation)
    return "Met" if close_ts else "Pending"


def _conversation_url(conversation_id: Any) -> str:
    return f"https://app.intercom.com/a/inbox/{INTERCOM_INBOX_PREFIX}/inbox/shared/all/conversation/{conversation_id}"


def _cohort_ticket_debug(
    conversation: Dict[str, Any],
    reply_overrides: Dict[str, Optional[float]],
    eval_ts: float,
    now: float,
    company_map: Dict[str, str],
) -> Dict[str, Any]:
    """Per-ticket inputs and outcomes behind the weekly cohort bars, so the
    dashboard's debug panel can show exactly what each bar counted."""
    stats = conversation.get("statistics") or {}
    created = conversation.get("created_at")
    stat_reply = stats.get("first_admin_reply_at")
    override_reply = reply_overrides.get(conversation["id"])
    reply = _first_reply_at(conversation, reply_overrides)
    priority = _priority(conversation) or "(blank)"
    eligible = priority in ("Urgent", "High")
    age = _resolution_age_days_at(conversation, eval_ts)
    close_ts, close_source = _resolution_close_ts(conversation)
    return {
        "id": conversation.get("id"),
        "url": _conversation_url(conversation.get("id")),
        "description": _ticket_description(conversation),
        "squad": _squad_for(conversation) or "",
        "partnerName": partner_name(conversation, company_map),
        "partnerExternalId": partner_external_id(conversation),
        "createdAt": _epoch_to_iso(created),
        "priority": priority,
        "state": conversation.get("state"),
        "ticketState": _ticket_state(conversation),
        "firstReplyAt": _epoch_to_iso(reply),
        "replySource": (
            "conversation parts"
            if override_reply and reply == override_reply and (not stat_reply or override_reply <= stat_reply)
            else ("intercom statistics" if stat_reply else None)
        ),
        "frBusinessHours": round(_business_hours_between(created, reply or now), 1),
        "frLabel": _first_response_label(conversation, reply_overrides, now),
        "closedAt": _epoch_to_iso(close_ts),
        "closedSource": close_source,
        "resolutionEligible": eligible,
        "resolutionAgeDays": round(age, 1) if age is not None else None,
        "resolutionBreached": bool(eligible and age is not None and age > RES_TARGET_DAYS),
        "resolutionLabel": _resolution_label(conversation, eval_ts),
    }


def _build_weekly_sla_cohorts(
    cohort_conversations: List[Dict[str, Any]],
    reply_overrides: Dict[str, Optional[float]],
    now: float,
    company_map: Dict[str, str],
) -> List[Dict[str, Any]]:
    """One row per Pacific calendar week (cohort = Key User tickets created
    that week, in any state today): % resolution SLA met (Urgent/High,
    evaluated as of now - see `_resolution_label`: Met = closed within
    `RES_TARGET_DAYS`; Breached and still-open "Pending" tickets are not
    met, but all eligible tickets stay in the denominator so recent weeks
    show a rising lower bound; evaluating at week end would be meaningless
    since a ticket can't be older than 7 days then)
    and % first-response SLA met - the share of
    cohort tickets whose first reply landed within `FR_TARGET_HOURS` business
    hours, using the same grading as the drill-down table
    (`_first_response_label`). Tickets still "Pending" (no reply yet, clock
    not run out) have no outcome yet and are left out of the denominator."""
    week_starts = _list_week_starts(now, SUPPORT_REPORT_WEEKLY_COHORT_WEEKS)
    column_keys = ["TOTAL"] + [a["squad"] for a in AREAS]
    rows: List[Dict[str, Any]] = []

    for week_start in week_starts:
        week_end = _week_end(week_start)
        eval_ts = now
        cohort = [
            c
            for c in cohort_conversations
            if _is_key_user(c)
            and c.get("created_at")
            and week_start <= c["created_at"] < week_end
        ]
        by_column: Dict[str, Dict[str, Any]] = {}
        for col in column_keys:
            if col == "TOTAL":
                scoped = cohort
            else:
                scoped = [c for c in cohort if _squad_for(c) == col]

            res_eligible = [c for c in scoped if _priority(c) in ("Urgent", "High")]
            res_labels = [_resolution_label(c, eval_ts) for c in res_eligible]
            res_met = sum(1 for label in res_labels if label == "Met")
            res_graded = sum(1 for label in res_labels if label in ("Met", "Breached"))
            res_pending = sum(1 for label in res_labels if label == "Pending")
            fr_labels = [_first_response_label(c, reply_overrides, now) for c in scoped]
            fr_met = sum(1 for label in fr_labels if label == "Met")
            fr_graded = sum(1 for label in fr_labels if label in ("Met", "Not Met"))

            # Denominator = every Urgent/High ticket in the cohort, so recent
            # weeks (mostly still-open "Pending" tickets) read as a lower
            # bound that rises as tickets get resolved. The "potential" value
            # is the ceiling if every pending ticket ends up Met.
            pct_res = round(100.0 * res_met / len(res_eligible), 1) if res_eligible else None
            pct_res_potential = (
                round(100.0 * (res_met + res_pending) / len(res_eligible), 1) if res_eligible else None
            )
            pct_fr = round(100.0 * fr_met / fr_graded, 1) if fr_graded else None
            by_column[col] = {
                "pctResolutionSlaMet": pct_res,
                "pctResolutionSlaPotential": pct_res_potential,
                "pctFirstResponseSlaMet": pct_fr,
                "resolutionEligible": len(res_eligible),
                "resolutionGraded": res_graded,
                "resolutionPending": res_pending,
                "resolutionSlaMetCount": res_met,
                "firstResponseGraded": fr_graded,
                "firstResponseSlaMetCount": fr_met,
            }

        rows.append(
            {
                "weekStartAt": datetime.fromtimestamp(week_start, timezone.utc).isoformat(),
                "evaluatedAt": datetime.fromtimestamp(eval_ts, timezone.utc).isoformat(),
                "byColumn": by_column,
                # Every cohort ticket once (the dashboard filters by squad
                # for the debug panel) - see `_cohort_ticket_debug`.
                "tickets": [_cohort_ticket_debug(c, reply_overrides, eval_ts, now, company_map) for c in cohort],
            }
        )
    return rows


def _iso_to_epoch(value: Optional[str]) -> Optional[float]:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value).timestamp()
    except ValueError:
        return None


def _cohort_ticket_resolved(ticket: Dict[str, Any]) -> bool:
    """A cohort ticket is resolved when its conversation is closed or its
    Intercom ticket status is one that stops the resolution clock."""
    if ticket.get("state") == "closed":
        return True
    return (ticket.get("ticketState") or "") in RESOLVED_TICKET_STATES


def _attach_resolution_touches(cohorts: List[Dict[str, Any]], engagement: Dict[str, Any]) -> None:
    """How many Stellic replies it took to resolve each finished cohort ticket.

    A touch is one human teammate message to the partner (the same messages
    the engagement series counts: not internal notes, not bots). Replies after
    the resolution time don't count. Tickets whose parts were never fetched
    are left unset so they aren't treated as zero touches."""
    by_ticket = engagement.get("byTicket") or {}
    for week in cohorts:
        for ticket in week.get("tickets") or []:
            if not _cohort_ticket_resolved(ticket):
                continue
            cid = str(ticket.get("id"))
            if cid not in by_ticket:
                continue
            close_at = _iso_to_epoch(ticket.get("closedAt"))
            times = by_ticket[cid]
            if close_at:
                times = [t for t in times if t <= close_at]
            ticket["stellicTouches"] = len(times)


def _current_week_start(now: float) -> float:
    """Epoch timestamp for 00:00 Pacific time on the most recent Monday - the
    "this week" boundary for `newKUThisWeek`/`closedKUThisWeek` (see module
    docstring). A calendar week-to-date window, not a rolling trailing-7-days
    one: it resets to (near) zero every Monday rather than always covering a
    full 7 days."""
    now_pacific = datetime.fromtimestamp(now, _PACIFIC)
    # datetime.weekday(): Monday=0 ... Sunday=6, i.e. already "days elapsed
    # since the most recent Monday".
    monday_date = (now_pacific - timedelta(days=now_pacific.weekday())).date()
    week_start = datetime(monday_date.year, monday_date.month, monday_date.day, tzinfo=_PACIFIC)
    return week_start.timestamp()


def _business_hours_between(start: Optional[float], end: Optional[float]) -> float:
    """Elapsed hours between two epoch timestamps, counting only Mon-Fri
    (UTC) - Sat/Sun don't tick (metric 4 is weekend-aware; see docstring)."""
    if not start or not end or end <= start:
        return 0.0
    total_seconds = 0.0
    cursor = start
    while cursor < end:
        day = datetime.fromtimestamp(cursor, timezone.utc)
        day_end = datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp() + 86400
        segment_end = min(end, day_end)
        if day.weekday() < 5:  # Mon=0 ... Fri=4
            total_seconds += segment_end - cursor
        cursor = segment_end
    return total_seconds / 3600.0


# Internal notes are teammate-only. A body on one of these is not a reply
# to the partner, so it must not stop the first-response clock. `note_and_*`
# is the same text plus a reopen or unsnooze in one action.
_INTERNAL_NOTE_PART_TYPES = frozenset({"note", "note_and_reopen", "note_and_unsnooze"})


def _is_internal_note(part: Dict[str, Any]) -> bool:
    return part.get("part_type") in _INTERNAL_NOTE_PART_TYPES


def _first_customer_facing_reply_at(conversation_parts: List[Dict[str, Any]]) -> Optional[float]:
    """Earliest epoch among `conversation_parts` that's a message from
    Stellic to the partner: author admin/bot, not an internal note, non-empty
    body. A `comment` and an `assignment` with a body both count — the
    assignment case is the usual first reply, and Intercom's
    `statistics.first_admin_reply_at` often points at a later comment
    instead (see module docstring)."""
    earliest: Optional[float] = None
    for part in conversation_parts or []:
        author = part.get("author") or {}
        if author.get("type") not in ("admin", "bot"):
            continue
        if _is_internal_note(part):
            continue
        if not (part.get("body") or "").strip():
            continue
        created_at = part.get("created_at")
        if created_at and (earliest is None or created_at < earliest):
            earliest = created_at
    return earliest


def _first_reply_at(conversation: Dict[str, Any], reply_overrides: Dict[str, Optional[float]]) -> Optional[float]:
    """When the first-response clock stops.

    Prefer the earlier of Intercom's `statistics.first_admin_reply_at` and
    the parts scan. The scan is the earliest Stellic part with a body (see
    `_first_customer_facing_reply_at`); the statistic is only a fallback for
    tickets whose parts we have not fetched, and it loses when the scan
    found an earlier message."""
    stat = (conversation.get("statistics") or {}).get("first_admin_reply_at")
    cid = conversation.get("id")
    scanned = reply_overrides.get(cid)
    if scanned is None and cid is not None:
        scanned = reply_overrides.get(str(cid))
    found = [ts for ts in (stat, scanned) if ts]
    return min(found) if found else None


def _verify_replies(client: IntercomClient, conversations: List[Dict[str, Any]]) -> Dict[str, Optional[float]]:
    """For each conversation missing `statistics.first_admin_reply_at`,
    fetch it in full and look for a genuine reply the summary field missed
    - see module docstring. Only ever called for *open* Key User tickets,
    which keeps the extra-fetch set to a fraction of the total queue."""

    def _fetch(conversation: Dict[str, Any]) -> tuple:
        full = client.get_conversation(conversation["id"])
        parts = ((full.get("conversation_parts") or {}).get("conversation_parts")) or []
        return conversation["id"], _first_customer_facing_reply_at(parts)

    if not conversations:
        return {}
    with ThreadPoolExecutor(max_workers=16) as pool:
        return dict(pool.map(_fetch, conversations))


# The Linear-for-Intercom integration's notes: "Issue <a href=".../issue/PLAN-1/slug">PLAN-1</a>
# was linked to the conversation" / "moved to status ..." / "<b>Name</b> commented on <a ...>".
# Only notes that START with one of these count - a Linear URL merely mentioned
# inside a comment's text (e.g. "Related: ...") is not a linked issue.
_LINEAR_NOTE_RE = re.compile(
    r'^\s*<p>(?:Issue |<b>[^<]*</b> commented on )<a href="https://linear\.app/[^/"]+/issue/([A-Za-z0-9]+-\d+)[^"]*"[^>]*>[^<]*</a>(.{0,60})',
    re.DOTALL,
)


def _linear_issue_ids(conversation_parts: List[Dict[str, Any]]) -> List[str]:
    """Linear issue identifiers linked to a conversation, in first-seen order,
    read from the integration's internal notes (see `_LINEAR_NOTE_RE`); an
    issue the integration later reports as unlinked/removed is dropped."""
    ordered: List[str] = []
    for part in conversation_parts or []:
        if part.get("part_type") not in ("note", "note_and_unsnooze"):
            continue
        match = _LINEAR_NOTE_RE.match(part.get("body") or "")
        if not match:
            continue
        identifier = match.group(1).upper()
        tail = match.group(2).lower()
        if "unlinked" in tail or "removed from" in tail:
            if identifier in ordered:
                ordered.remove(identifier)
            continue
        if identifier not in ordered:
            ordered.append(identifier)
    return ordered


def _issue_types_for(identifiers: List[str], now: float) -> Dict[str, List[str]]:
    """Linear identifier -> its "Issue Type" label names (usually one; [] when
    the issue has none or can't be found). Cached per identifier; if Linear
    can't be reached, stale cache entries are used and unknown ids are simply
    absent from the result (callers show "" = not looked up)."""
    stored = cache.read_raw(LINEAR_TYPE_CACHE_KEY) or {}
    entries: Dict[str, Any] = stored.get("issues") or {}
    result: Dict[str, List[str]] = {}
    missing: List[str] = []
    for identifier in sorted(set(identifiers)):
        entry = entries.get(identifier)
        if entry and now - float(entry.get("at") or 0) < LINEAR_TYPE_CACHE_TTL_SECONDS:
            result[identifier] = entry.get("types") or []
        else:
            missing.append(identifier)
    if missing:
        try:
            client = LinearClient()
            for group in chunked(missing, LINEAR_LOOKUP_CHUNK):
                fields = "identifier labels(first: 50) { nodes { name parent { name } } }"
                query = "query {" + " ".join(f'i{n}: issue(id: "{i}") {{ {fields} }}' for n, i in enumerate(group)) + "}"
                data = client.query(query)
                for n, identifier in enumerate(group):
                    issue = data.get(f"i{n}")
                    if issue is None:
                        types: List[str] = []
                    else:
                        types = [
                            label["name"]
                            for label in (issue.get("labels") or {}).get("nodes") or []
                            if (label.get("parent") or {}).get("name") == LINEAR_ISSUE_TYPE_PARENT
                        ]
                    result[identifier] = types
                    entries[identifier] = {"types": types, "at": now}
            cache.write_raw(LINEAR_TYPE_CACHE_KEY, {"issues": entries})
        except Exception as exc:  # never fail the report over a label
            print(f"support_report: Linear issue-type lookup failed: {exc}", file=sys.stderr)
            for identifier in missing:
                stale = entries.get(identifier)
                if stale and identifier not in result:
                    result[identifier] = stale.get("types") or []
    return result


def _ticket_type_label(linear_ids: Optional[List[str]], issue_types: Dict[str, List[str]]) -> str:
    """"" = unknown (parts not fetched yet / Linear unreachable), "-" = nothing
    linked or no Issue Type label, else the distinct Issue Type labels joined."""
    if linear_ids is None:
        return ""
    if not linear_ids:
        return "-"
    names: List[str] = []
    for identifier in linear_ids:
        if identifier not in issue_types:
            return ""
        for name in issue_types[identifier]:
            if name not in names:
                names.append(name)
    return ", ".join(names) if names else "-"


def _stellic_response_times(conversation_parts: List[Dict[str, Any]]) -> List[float]:
    """Epoch of every genuine Stellic response in `conversation_parts`: a
    human teammate (author `admin`; `bot` too only if `ENGAGEMENT_COUNT_BOTS`),
    not an internal note, with a non-empty body - the same bar as
    `_first_customer_facing_reply_at`, but every part rather than the first."""
    allowed = ("admin", "bot") if ENGAGEMENT_COUNT_BOTS else ("admin",)
    times: List[float] = []
    for part in conversation_parts or []:
        author = part.get("author") or {}
        if author.get("type") not in allowed:
            continue
        if _is_internal_note(part):
            continue
        if not (part.get("body") or "").strip():
            continue
        created_at = part.get("created_at")
        if created_at:
            times.append(float(created_at))
    return sorted(times)


def _collect_stellic_responses(
    client: IntercomClient,
    conversations: List[Dict[str, Any]],
    since_ts: float,
    now: float,
    deadline: Optional[float] = None,
) -> Dict[str, Any]:
    """Stellic response timestamps (>= `since_ts`) per Key User ticket, for
    the weekly engagement series. Reply times only exist in
    `conversation_parts` (one `get_conversation` call per ticket), so they're
    cached per ticket keyed by its `updated_at`: a ticket is re-fetched only
    when Intercom says it changed (any new reply bumps `updated_at`), which
    makes every refresh after the first cheap. A deadline keeps a cold
    cache from blowing the function's max duration - whatever isn't fetched
    in time falls back to its previous cache entry (or is skipped) and is
    picked up on the next refresh; `complete` is False meanwhile.

    The same fetch also yields each ticket's linked Linear issue identifiers
    (`_linear_issue_ids`), cached alongside and returned as "linearByTicket".

    The same fetch records `firstReplyAt`: the earliest Stellic message with
    a body, including bots and ignoring the engagement window, so the
    first-response SLA can see an assignment Intercom's statistic skipped.
    Older cache entries have no `firstReplyAt`; the earliest stored reply
    stands in until that ticket is fetched again.

    Returns {"byTicket": {conversation_id: [epoch, ...]},
    "linearByTicket": {conversation_id: [identifier, ...]},
    "firstReplyByTicket": {conversation_id: epoch}, "complete": bool,
    "notFetched": int}."""
    stored = cache.read_raw(ENGAGEMENT_CACHE_KEY) or {}
    cached: Dict[str, Any] = stored.get("tickets") or {}

    by_ticket: Dict[str, List[float]] = {}
    linear_by_ticket: Dict[str, List[str]] = {}
    first_reply_by_ticket: Dict[str, float] = {}
    fresh: Dict[str, Any] = {}
    to_fetch: List[Dict[str, Any]] = []

    def _remember_first_reply(cid: str, entry: Dict[str, Any]) -> None:
        if "firstReplyAt" in entry:
            first = entry.get("firstReplyAt")
        else:
            # Written before first-response used the parts scan. The stored
            # replies are already the human, non-note bodies in the window.
            stored = entry.get("replies") or []
            first = min(stored) if stored else None
        if first:
            first_reply_by_ticket[cid] = first

    for conversation in conversations:
        cid = str(conversation["id"])
        entry = cached.get(cid)
        if entry and entry.get("updatedAt") == conversation.get("updated_at") and "linear" in entry:
            fresh[cid] = entry
            by_ticket[cid] = [t for t in entry.get("replies") or [] if t >= since_ts]
            linear_by_ticket[cid] = list(entry.get("linear") or [])
            _remember_first_reply(cid, entry)
        else:
            to_fetch.append(conversation)

    def _fetch(conversation: Dict[str, Any]) -> Optional[tuple]:
        try:
            full = client.get_conversation(conversation["id"])
        except Exception as exc:  # one bad ticket must not sink the report
            print(f"support_report: parts fetch failed for {conversation.get('id')}: {exc}", file=sys.stderr)
            return None
        parts = ((full.get("conversation_parts") or {}).get("conversation_parts")) or []
        return (
            str(conversation["id"]),
            conversation.get("updated_at"),
            _stellic_response_times(parts),
            _linear_issue_ids(parts),
            _first_customer_facing_reply_at(parts),
        )

    if deadline is None:
        deadline = time.time() + ENGAGEMENT_DEADLINE_SECONDS
    not_fetched = 0
    with ThreadPoolExecutor(max_workers=16) as pool:
        for start in range(0, len(to_fetch), ENGAGEMENT_FETCH_CHUNK):
            chunk = to_fetch[start : start + ENGAGEMENT_FETCH_CHUNK]
            if time.time() > deadline:
                for conversation in chunk + to_fetch[start + ENGAGEMENT_FETCH_CHUNK :]:
                    cid = str(conversation["id"])
                    stale = cached.get(cid)
                    if stale:
                        # Last known replies beat nothing; keep the old entry
                        # (and its old updatedAt) so it refetches next time.
                        fresh[cid] = stale
                        by_ticket[cid] = [t for t in stale.get("replies") or [] if t >= since_ts]
                        if "linear" in stale:
                            linear_by_ticket[cid] = list(stale.get("linear") or [])
                        _remember_first_reply(cid, stale)
                    not_fetched += 1
                break
            for result in pool.map(_fetch, chunk):
                if result is None:
                    not_fetched += 1
                    continue
                cid, updated_at, times, linear_ids, first_reply_at = result
                replies = [t for t in times if t >= since_ts]
                fresh[cid] = {
                    "updatedAt": updated_at,
                    "replies": replies,
                    "linear": linear_ids,
                    "firstReplyAt": first_reply_at,
                }
                by_ticket[cid] = replies
                linear_by_ticket[cid] = linear_ids
                if first_reply_at:
                    first_reply_by_ticket[cid] = first_reply_at

    try:
        cache.write_raw(ENGAGEMENT_CACHE_KEY, {"updatedAt": now, "tickets": fresh})
    except Exception as exc:  # best-effort, like the trend history
        print(f"support_report: could not save engagement cache: {exc}", file=sys.stderr)
    return {
        "byTicket": by_ticket,
        "linearByTicket": linear_by_ticket,
        "firstReplyByTicket": first_reply_by_ticket,
        "complete": not_fetched == 0,
        "notFetched": not_fetched,
    }


def _build_daily_engagement(
    conversations: List[Dict[str, Any]],
    engagement: Dict[str, Any],
    since_ts: float,
    now: float,
    company_map: Dict[str, str],
) -> List[Dict[str, Any]]:
    """One row per Pacific calendar day from `since_ts` through today: per
    Total/squad, how many Stellic responses went out on Key User tickets that
    day - by when the response was *sent*, regardless of when the ticket was
    created or whether it ever closes - and on how many distinct tickets,
    plus the tickets themselves for the dashboard's drill-down. Today is
    partial (so far)."""
    column_keys = ["TOTAL"] + [a["squad"] for a in AREAS]
    by_id = {str(c["id"]): c for c in conversations}

    # {pacific date: {conversation id: responses that day}}
    per_day: Dict[Any, Dict[str, List[float]]] = {}
    for cid, times in engagement["byTicket"].items():
        for t in times:
            if t < since_ts or t > now:
                continue
            day = datetime.fromtimestamp(t, _PACIFIC).date()
            per_day.setdefault(day, {}).setdefault(cid, []).append(t)

    rows: List[Dict[str, Any]] = []
    day = datetime.fromtimestamp(since_ts, _PACIFIC).date()
    today = datetime.fromtimestamp(now, _PACIFIC).date()
    while day <= today:
        day_start = datetime(day.year, day.month, day.day, tzinfo=_PACIFIC)
        tickets: List[Dict[str, Any]] = []
        for cid, times in (per_day.get(day) or {}).items():
            c = by_id.get(cid)
            if not c:
                continue
            tickets.append(
                {
                    "id": c.get("id"),
                    "url": _conversation_url(c.get("id")),
                    "description": _ticket_description(c),
                    "squad": _squad_for(c) or "",
                    "partnerName": partner_name(c, company_map),
                    "createdAt": _epoch_to_iso(c.get("created_at")),
                    "priority": _priority(c) or "(blank)",
                    "state": c.get("state"),
                    "ticketState": _ticket_state(c),
                    "responses": len(times),
                    "lastResponseAt": _epoch_to_iso(max(times)),
                }
            )
        by_column: Dict[str, Dict[str, int]] = {}
        for col in column_keys:
            scoped = tickets if col == "TOTAL" else [t for t in tickets if t["squad"] == col]
            by_column[col] = {
                "stellicResponses": sum(t["responses"] for t in scoped),
                "ticketsResponded": len(scoped),
            }
        rows.append(
            {
                "date": day.isoformat(),
                "dayStartAt": day_start.astimezone(timezone.utc).isoformat(),
                "partial": day == today,
                "byColumn": by_column,
                "tickets": tickets,
            }
        )
        day += timedelta(days=1)
    return rows


def _fr_breach(conversation: Dict[str, Any], reply_overrides: Dict[str, Optional[float]], now: float) -> bool:
    created = conversation.get("created_at")
    if not created:
        return False
    reply = _first_reply_at(conversation, reply_overrides)
    if reply:
        return _business_hours_between(created, reply) > FR_TARGET_HOURS
    # Never answered - only a breach once the business-hour clock has
    # actually run out (a brand new ticket isn't "out" yet).
    return _business_hours_between(created, now) > FR_TARGET_HOURS


def _first_response_label(conversation: Dict[str, Any], reply_overrides: Dict[str, Optional[float]], now: float) -> str:
    """"Met" / "Not Met" / "Pending" (still within the clock, no reply yet)
    - the same grading `_fr_breach` uses, spelled out for the ticket table."""
    created = conversation.get("created_at")
    if not created:
        return "Pending"
    reply = _first_reply_at(conversation, reply_overrides)
    if reply:
        return "Met" if _business_hours_between(created, reply) <= FR_TARGET_HOURS else "Not Met"
    return "Pending" if _business_hours_between(created, now) <= FR_TARGET_HOURS else "Not Met"


def _strip_html(value: Optional[str]) -> str:
    if not value:
        return ""
    return html.unescape(re.sub(r"<[^>]+>", " ", value)).strip()


def _ticket_description(conversation: Dict[str, Any]) -> str:
    ticket_attrs = ((conversation.get("ticket") or {}).get("custom_attributes")) or {}
    title = ticket_attrs.get("_default_title_")
    title = title.get("value") if isinstance(title, dict) else title
    if title:
        return _strip_html(title)
    subject = (conversation.get("source") or {}).get("subject")
    if subject:
        return _strip_html(subject)
    return f"Conversation {conversation.get('id')}"


def _primary_contact_id(conversation: Dict[str, Any]) -> Optional[str]:
    contacts = ((conversation.get("contacts") or {}).get("contacts")) or []
    return contacts[0].get("id") if contacts and contacts[0].get("id") else None


def _needs_contact_lookup(conversation: Dict[str, Any]) -> bool:
    """True when `source.author` is a Stellic admin/bot rather than the
    customer - see module docstring's `userName` section."""
    author = (conversation.get("source") or {}).get("author") or {}
    return author.get("type") in ("admin", "bot")


def _build_contact_name_map(client: IntercomClient, conversations: List[Dict[str, Any]]) -> Dict[str, str]:
    """contact id -> display name (name, falling back to email), for every
    contact behind an admin/bot-authored Key User conversation - batched via
    `/contacts/search`'s `id IN [...]` (Intercom caps composite `IN` queries
    at 15 values) rather than one `/contacts/{id}` call each."""
    contact_ids = sorted(
        {
            _primary_contact_id(c)
            for c in conversations
            if _is_key_user(c) and _needs_contact_lookup(c) and _primary_contact_id(c)
        }
    )
    if not contact_ids:
        return {}

    batch_size = 15
    batches = [contact_ids[i : i + batch_size] for i in range(0, len(contact_ids), batch_size)]

    def _fetch(batch: List[str]) -> Dict[str, str]:
        result = {}
        for contact in client.search_contacts({"field": "id", "operator": "IN", "value": batch}):
            display = contact.get("name") or contact.get("email")
            if contact.get("id") and display:
                result[contact["id"]] = display
        return result

    mapping: Dict[str, str] = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        for result in pool.map(_fetch, batches):
            mapping.update(result)
    return mapping


def _user_name(conversation: Dict[str, Any], contact_name_map: Dict[str, str]) -> str:
    author = (conversation.get("source") or {}).get("author") or {}
    if not _needs_contact_lookup(conversation):
        return author.get("name") or author.get("email") or "(unknown)"
    contact_id = _primary_contact_id(conversation)
    return (contact_name_map.get(contact_id) if contact_id else None) or "(unknown)"


def _build_assignee_map(client: IntercomClient) -> Dict[str, str]:
    """`"admin:<id>"` / `"team:<id>"` -> display name, for resolving a
    conversation's assignee. Best effort: if the token lacks permission to
    read admins/teams (or the call fails), return what we have and let
    `_assignee_name` fall back to a bare id rather than failing the whole
    report."""
    names: Dict[str, str] = {}
    try:
        for admin in client.list_admins():
            if admin.get("id") is not None and admin.get("name"):
                names[f"admin:{admin['id']}"] = admin["name"]
    except Exception as exc:  # noqa: BLE001 - never fail the report over a label
        print(f"[support_report] couldn't load Intercom admins: {exc}", file=sys.stderr)
    try:
        for team in client.list_teams():
            if team.get("id") is not None and team.get("name"):
                names[f"team:{team['id']}"] = team["name"]
    except Exception as exc:  # noqa: BLE001
        print(f"[support_report] couldn't load Intercom teams: {exc}", file=sys.stderr)
    return names


def _assignee_name(conversation: Dict[str, Any], assignee_map: Dict[str, str]) -> str:
    """Who the conversation is assigned to in Intercom: the teammate if there
    is one, else the team, else "(unassigned)"."""
    admin_id = conversation.get("admin_assignee_id")
    if admin_id:
        return assignee_map.get(f"admin:{admin_id}") or f"Admin {admin_id}"
    team_id = conversation.get("team_assignee_id")
    if team_id:
        return f"{assignee_map.get(f'team:{team_id}') or f'Team {team_id}'} (team)"
    return "(unassigned)"


def _epoch_to_iso(value: Optional[float]) -> Optional[str]:
    return datetime.fromtimestamp(value, timezone.utc).isoformat() if value else None


def _ticket_record(
    conversation: Dict[str, Any],
    squad: str,
    squad_label: str,
    reply_overrides: Dict[str, Optional[float]],
    company_map: Dict[str, str],
    contact_name_map: Dict[str, str],
    assignee_map: Dict[str, str],
    now: float,
    ticket_types: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    created = conversation.get("created_at")
    priority = _priority(conversation) or "(blank)"
    out_of_resolution = _live_out_of_resolution(conversation, now)
    first_reply = _first_reply_at(conversation, reply_overrides)
    return {
        "id": conversation.get("id"),
        "url": _conversation_url(conversation.get("id")),
        "squad": squad,
        "squadLabel": squad_label,
        "createdAt": _epoch_to_iso(created),
        "firstReplyAt": _epoch_to_iso(first_reply),
        "ticketState": _ticket_state(conversation),
        "ticketType": (ticket_types or {}).get(str(conversation.get("id")), ""),
        "conversationState": conversation.get("state"),
        "updatedAt": _epoch_to_iso(conversation.get("updated_at")),
        "userName": _user_name(conversation, contact_name_map),
        "partnerName": partner_name(conversation, company_map),
        "partnerExternalId": partner_external_id(conversation),
        "assignee": _assignee_name(conversation, assignee_map),
        "priority": priority,
        "description": _ticket_description(conversation),
        "firstResponseSLA": _first_response_label(conversation, reply_overrides, now),
        "outOfResolutionSLA": out_of_resolution,
    }


def _area_metrics(
    squad: str,
    label: str,
    open_register: List[Dict[str, Any]],
    created_raw: List[Dict[str, Any]],
    closed_raw: List[Dict[str, Any]],
    reply_overrides: Dict[str, Optional[float]],
    company_map: Dict[str, str],
    contact_name_map: Dict[str, str],
    assignee_map: Dict[str, str],
    now: float,
    week_start: float,
    ticket_types: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    ku_open = [c for c in open_register if _squad_for(c) == squad and _is_key_user(c)]
    new_ku = [
        c
        for c in created_raw
        if _squad_for(c) == squad and _is_key_user(c) and c.get("created_at") and week_start <= c["created_at"] < now
    ]
    closed_ku = [
        c
        for c in closed_raw
        if _squad_for(c) == squad
        and _is_key_user(c)
        and (c.get("statistics") or {}).get("first_close_at")
        and week_start <= c["statistics"]["first_close_at"] < now
    ]
    out_of_first_response = sum(1 for c in ku_open if _fr_breach(c, reply_overrides, now))
    out_of_resolution = sum(1 for c in ku_open if _live_out_of_resolution(c, now))

    def _records(conversations: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        return [
            _ticket_record(
                c, squad, label, reply_overrides, company_map, contact_name_map, assignee_map, now, ticket_types
            )
            for c in conversations
        ]

    return {
        "totalOpenKU": len(ku_open),
        "newKUThisWeek": len(new_ku),
        "closedKUThisWeek": len(closed_ku),
        "outOfFirstResponseSLA": out_of_first_response,
        "outOfResolutionSLA": out_of_resolution,
        # Ticket-level detail for the dashboard's drill-down table - see
        # module docstring ("Ticket-level detail"). "Out of first response"/
        # "out of resolution" reuse `openKUTickets` client-side rather than
        # getting their own lists, since every record already carries both
        # flags.
        "openKUTickets": _records(ku_open),
        "newKUTickets": _records(new_ku),
        "closedKUTickets": _records(closed_ku),
    }


def _partner_chart_label(name: Optional[str]) -> str:
    """Partner key stored on a trend snapshot. Matches the dashboard's
    `supportReportFilterLabel` (`value || "(blank)"`)."""
    return name or "(blank)"


def _history_by_partner(report: Dict[str, Any]) -> Dict[str, Dict[str, Dict[str, int]]]:
    """Per partner, the same five counts the chart logs for everyone: each
    value is that partner's tickets inside the area metric the Total row
    already summed. A later partner filter reads this instead of recomputing
    a different series."""
    partners: Dict[str, Dict[str, Dict[str, int]]] = {}

    def bump(partner: str, metric: str, squad: str) -> None:
        by_metric = partners.setdefault(partner, {})
        by_squad = by_metric.setdefault(metric, {})
        by_squad[squad] = by_squad.get(squad, 0) + 1
        by_squad["TOTAL"] = by_squad.get("TOTAL", 0) + 1

    for area in report.get("areas") or []:
        metrics = area.get("metrics") or {}
        squad = area.get("squad") or ""
        open_tickets = metrics.get("openKUTickets") or []
        for ticket in open_tickets:
            partner = _partner_chart_label(ticket.get("partnerName"))
            bump(partner, "totalOpenKU", squad)
            if ticket.get("firstResponseSLA") == "Not Met":
                bump(partner, "outOfFirstResponseSLA", squad)
            if ticket.get("outOfResolutionSLA"):
                bump(partner, "outOfResolutionSLA", squad)
        for ticket in metrics.get("newKUTickets") or []:
            bump(_partner_chart_label(ticket.get("partnerName")), "newKUThisWeek", squad)
        for ticket in metrics.get("closedKUTickets") or []:
            bump(_partner_chart_label(ticket.get("partnerName")), "closedKUThisWeek", squad)
    return partners


def _history_snapshot(report: Dict[str, Any]) -> Dict[str, Any]:
    """One point-in-time row for the trend chart: per metric key, the Total
    across squads plus each squad's own value, and the same counts split by
    partner (`byPartner`) - see module docstring."""
    metrics: Dict[str, Dict[str, int]] = {}
    for row in SUPPORT_REPORT_METRIC_KEYS:
        by_squad: Dict[str, int] = {}
        total = 0
        for area in report["areas"]:
            value = (area.get("metrics") or {}).get(row)
            if isinstance(value, (int, float)):
                by_squad[area["squad"]] = value
                total += value
        by_squad["TOTAL"] = total
        metrics[row] = by_squad
    return {"at": report["generatedAt"], "metrics": metrics, "byPartner": _history_by_partner(report)}


def _open_at(conversation: Dict[str, Any], eval_ts: float, close_mode: str) -> bool:
    """Whether this ticket was in the open register at `eval_ts`.

    `close_mode` chooses the timestamp that ends the open interval:
    `last` uses the resolution-clock close (latest close, or the update that
    marked a resolved ticket status); `first` uses `statistics.first_close_at`
    for a conversation that is closed now. A ticket with no close is open
    from creation onward."""
    created = conversation.get("created_at")
    if not created or created >= eval_ts:
        return False
    if close_mode == "first" and conversation.get("state") == "closed":
        stats = conversation.get("statistics") or {}
        close_ts = stats.get("first_close_at") or stats.get("last_close_at") or conversation.get("updated_at")
    else:
        close_ts, _ = _resolution_close_ts(conversation)
    return close_ts is None or close_ts >= eval_ts


def _partner_metrics_at(
    conversations: List[Dict[str, Any]],
    eval_ts: float,
    company_map: Dict[str, str],
    close_mode: str,
) -> Dict[str, Dict[str, Dict[str, int]]]:
    """The five chart counts at `eval_ts`, split by partner and squad.

    Same rules as `_area_metrics`: Key User tickets only, squad from Product
    Area, open means open or snoozed and not a resolved ticket status, "this
    week" is Pacific week-to-date, first response uses the business-hour
    clock as of `eval_ts`, resolution is Urgent/High older than
    `RES_TARGET_DAYS`."""
    week_start = _current_week_start(eval_ts)
    partners: Dict[str, Dict[str, Dict[str, int]]] = {}

    def bump(partner: str, metric: str, squad: str) -> None:
        by_metric = partners.setdefault(partner, {})
        by_squad = by_metric.setdefault(metric, {})
        by_squad[squad] = by_squad.get(squad, 0) + 1
        by_squad["TOTAL"] = by_squad.get("TOTAL", 0) + 1

    for conversation in conversations:
        if not _is_key_user(conversation):
            continue
        squad = _squad_for(conversation)
        if not squad:
            continue
        partner = _partner_chart_label(partner_name(conversation, company_map))
        created = conversation.get("created_at")
        if _open_at(conversation, eval_ts, close_mode):
            bump(partner, "totalOpenKU", squad)
            if _fr_breach(conversation, {}, eval_ts):
                bump(partner, "outOfFirstResponseSLA", squad)
            if (
                created
                and (eval_ts - created) / 86400.0 > RES_TARGET_DAYS
                and _priority(conversation) in ("Urgent", "High")
            ):
                bump(partner, "outOfResolutionSLA", squad)
        if created and week_start <= created < eval_ts:
            bump(partner, "newKUThisWeek", squad)
        first_close = (conversation.get("statistics") or {}).get("first_close_at")
        if first_close and week_start <= first_close < eval_ts:
            bump(partner, "closedKUThisWeek", squad)
    return partners


def _partner_total(by_partner: Dict[str, Dict[str, Dict[str, int]]], metric: str, squad: str = "TOTAL") -> int:
    return sum((metrics.get(metric) or {}).get(squad, 0) for metrics in by_partner.values())


def backfill_partner_history(client: Optional[IntercomClient] = None) -> Dict[str, Any]:
    """One-time: fill `byPartner` on trend snapshots that predate the partner
    split. Each older point is the same five counts, evaluated at that
    snapshot's time from the tickets Intercom still has. The snapshot taken
    from the current report keeps the split already counted off that report."""
    client = client or IntercomClient()
    existing = cache.read_raw(SUPPORT_REPORT_HISTORY_KEY) or {}
    points = existing.get("points") or []
    if not points:
        return {"points": 0}

    times = []
    for point in points:
        try:
            times.append(datetime.fromisoformat(str(point["at"]).replace("Z", "+00:00")).timestamp())
        except ValueError:
            continue
    earliest_week = _current_week_start(min(times))
    since = int(earliest_week)
    print(f"[backfill] loading tickets touched since {datetime.fromtimestamp(since, timezone.utc).isoformat()}", flush=True)

    def _search(query: Dict[str, Any]) -> List[Dict[str, Any]]:
        return list(client.search_conversations(query))

    with ThreadPoolExecutor(max_workers=5) as pool:
        open_f = pool.submit(_search, {"field": "state", "operator": "=", "value": "open"})
        snoozed_f = pool.submit(_search, {"field": "state", "operator": "=", "value": "snoozed"})
        created_f = pool.submit(_search, {"field": "created_at", "operator": ">=", "value": since})
        first_close_f = pool.submit(
            _search, {"field": "statistics.first_close_at", "operator": ">=", "value": since}
        )
        company_f = pool.submit(lambda: build_company_map(client))
        batches = [open_f.result(), snoozed_f.result(), created_f.result(), first_close_f.result()]
        company_map = company_f.result()
    by_id: Dict[str, Dict[str, Any]] = {}
    for batch in batches:
        for conversation in batch:
            cid = conversation.get("id")
            if cid is not None:
                by_id[str(cid)] = conversation
    conversations = list(by_id.values())
    print(f"[backfill] {len(conversations)} conversations", flush=True)

    cached = cache.peek(SUPPORT_REPORT_CACHE_KEY) or {}
    live_report = cached.get("data") if isinstance(cached.get("data"), dict) else None
    live_at = (live_report or {}).get("generatedAt")
    live_split = _history_by_partner(live_report) if live_report else None

    scored = []
    for mode in ("last", "first"):
        deltas = []
        built = []
        for point in points:
            try:
                eval_ts = datetime.fromisoformat(str(point["at"]).replace("Z", "+00:00")).timestamp()
            except ValueError:
                built.append(point)
                continue
            if live_split is not None and point.get("at") == live_at:
                split = live_split
            else:
                split = _partner_metrics_at(conversations, eval_ts, company_map, mode)
            stored = point.get("metrics") or {}
            for metric in SUPPORT_REPORT_METRIC_KEYS:
                deltas.append(abs(_partner_total(split, metric) - (stored.get(metric) or {}).get("TOTAL", 0)))
            built.append({**point, "byPartner": split})
        scored.append((sum(deltas), mode, built))
        print(f"[backfill] close mode {mode}: total absolute gap {sum(deltas)}", flush=True)

    scored.sort(key=lambda item: item[0])
    gap, mode, rebuilt = scored[0]
    for point in rebuilt:
        stored = point.get("metrics") or {}
        split = point.get("byPartner") or {}
        parts = []
        for metric in SUPPORT_REPORT_METRIC_KEYS:
            got = _partner_total(split, metric)
            expected = (stored.get(metric) or {}).get("TOTAL", 0)
            parts.append(f"{metric} {got}/{expected}")
        print(f"[backfill] {point.get('at')} {'; '.join(parts)}", flush=True)
    cache.write_raw(SUPPORT_REPORT_HISTORY_KEY, {"points": rebuilt})
    days = len(_latest_point_per_day(rebuilt))
    print(f"[backfill] wrote {len(rebuilt)} snapshots ({days} days) using close mode {mode}, gap {gap}", flush=True)
    return {"points": len(rebuilt), "days": days, "closeMode": mode, "gap": gap}


def _record_history(report: Dict[str, Any]) -> None:
    """Best-effort append to the trend history log - a storage hiccup here
    should never fail the report itself (see module docstring)."""
    try:
        existing = cache.read_raw(SUPPORT_REPORT_HISTORY_KEY) or {}
        points = existing.get("points") or []
        points.append(_history_snapshot(report))
        points = points[-SUPPORT_REPORT_HISTORY_MAX_POINTS:]
        cache.write_raw(SUPPORT_REPORT_HISTORY_KEY, {"points": points})
    except Exception as exc:  # noqa: BLE001 - never let history logging break the report
        print(f"[support_report] failed to record history point: {exc}")


def _latest_point_per_day(points: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Collapse the refresh log to one point per Pacific calendar day - the
    day's *latest* snapshot - so several refreshes in one day show up as a
    single point on the trend chart. The stored log keeps every refresh."""
    by_day: Dict[Any, Dict[str, Any]] = {}
    for point in points:
        try:
            at = datetime.fromisoformat(str(point["at"]).replace("Z", "+00:00"))
        except (KeyError, ValueError):
            continue
        if at.tzinfo is None:
            at = at.replace(tzinfo=timezone.utc)
        day = at.astimezone(_PACIFIC).date()
        current = by_day.get(day)
        if current is None or at >= current[0]:
            by_day[day] = (at, point)
    return [point for _, (_, point) in sorted(by_day.items(), key=lambda kv: kv[0])]


def get_support_report_history() -> Dict[str, Any]:
    """Trend history for the chart - `{"points": [...]}` (oldest first among
    the returned slice): one point per Pacific day (that day's latest
    snapshot), capped at `SUPPORT_REPORT_TREND_CHART_MAX_POINTS`.
    `totalPointsStored` counts days, not raw refreshes."""
    existing = cache.read_raw(SUPPORT_REPORT_HISTORY_KEY) or {}
    points = _latest_point_per_day(existing.get("points") or [])
    return {
        "points": points[-SUPPORT_REPORT_TREND_CHART_MAX_POINTS:],
        "totalPointsStored": len(points),
    }


def build_support_report(client: Optional[IntercomClient] = None) -> Dict[str, Any]:
    client = client or IntercomClient()
    started = now = time.time()
    week_start = _current_week_start(now)
    cohort_since = _list_week_starts(now, SUPPORT_REPORT_WEEKLY_COHORT_WEEKS)[0]

    # Intercom's search API can't filter on the "Product Area" custom
    # attribute (or its prefix-match semantics), so - like the skill - this
    # pulls each whole cohort once and filters/groups by area in Python
    # (`_area_metrics`) rather than querying per area. Each cohort can be
    # hundreds of conversations and Intercom's search endpoint runs
    # ~10s/page regardless of query, so the four independent pulls run
    # concurrently rather than one after another (a full sequential pull
    # took ~185s in practice; see `vercel.json`'s maxDuration for the
    # resulting worst-case budget on the force-refresh endpoint).
    with ThreadPoolExecutor(max_workers=7) as pool:
        open_future = pool.submit(
            lambda: list(client.search_conversations({"field": "state", "operator": "=", "value": "open"}))
        )
        snoozed_future = pool.submit(
            lambda: list(client.search_conversations({"field": "state", "operator": "=", "value": "snoozed"}))
        )
        created_future = pool.submit(
            lambda: list(
                client.search_conversations({"field": "created_at", "operator": ">=", "value": int(week_start)})
            )
        )
        # Everything *updated* in the cohort window. Every conversation
        # created in the window was also updated in it, so this is a strict
        # superset of the "created >= cohort_since" pull it replaces (the
        # cohort is derived from it below) - and it additionally catches
        # older tickets that got a Stellic reply this window, which the
        # weekly-engagement series needs. No extra search cost.
        updated_future = pool.submit(
            lambda: list(
                client.search_conversations({"field": "updated_at", "operator": ">=", "value": int(cohort_since)})
            )
        )
        closed_future = pool.submit(
            lambda: list(
                client.search_conversations(
                    {"field": "statistics.first_close_at", "operator": ">=", "value": int(week_start)}
                )
            )
        )
        company_map_future = pool.submit(lambda: build_company_map(client))
        assignee_map_future = pool.submit(lambda: _build_assignee_map(client))
        open_raw = open_future.result()
        snoozed_raw = snoozed_future.result()
        created_raw = created_future.result()
        updated_raw = updated_future.result()
        closed_raw = closed_future.result()
        company_map = company_map_future.result()
        assignee_map = assignee_map_future.result()

    # Weekly cohort = tickets *created* in the window (any state today).
    cohort_raw = [c for c in updated_raw if (c.get("created_at") or 0) >= cohort_since]

    # "Open" = open + snoozed (see module docstring). Resolved, Waiting on
    # fix confirmation, Won't fix, and Submitted feature request are left
    # out even if Intercom still shows the conversation as open. Waiting on
    # Partner (Info needed) and Waiting on Partner (confirm resolution)
    # stay in; their resolution clock is stopped separately.
    open_register = [c for c in open_raw + snoozed_raw if not _excluded_from_open_count(c)]

    # Key User tickets missing a reliable first-reply timestamp need
    # verifying - see `_verify_replies`: open (not snoozed) ones for the
    # table, plus every ticket in the weekly cohort window (any state) so the
    # first-response bars don't count answered tickets as unanswered.
    needs_verification: List[Dict[str, Any]] = []
    seen_verification_ids = set()
    for c in [x for x in open_register if x.get("state") == "open"] + cohort_raw:
        cid = c.get("id")
        if (
            cid
            and cid not in seen_verification_ids
            and _is_key_user(c)
            and not (c.get("statistics") or {}).get("first_admin_reply_at")
        ):
            seen_verification_ids.add(cid)
            needs_verification.append(c)
    # These two extra lookups are independent of each other, so run them
    # side by side rather than one after another.
    ku_updated = [c for c in updated_raw if _is_key_user(c) and c.get("id")]
    # Open Key User tickets first (their linked Linear issues drive the "Ticket
    # Type" column), then everything else touched in the window; open tickets
    # older than the window aren't in `ku_updated`, so add them too.
    ku_open_all = [c for c in open_register if _is_key_user(c) and c.get("id")]
    seen_ids = set()
    engagement_tickets: List[Dict[str, Any]] = []
    for c in ku_open_all + ku_updated:
        if c["id"] not in seen_ids:
            seen_ids.add(c["id"])
            engagement_tickets.append(c)
    with ThreadPoolExecutor(max_workers=3) as pool:
        reply_future = pool.submit(_verify_replies, client, needs_verification)
        contact_name_future = pool.submit(
            _build_contact_name_map, client, open_register + created_raw + closed_raw
        )
        engagement_future = pool.submit(
            _collect_stellic_responses,
            client,
            engagement_tickets,
            cohort_since,
            now,
            started + ENGAGEMENT_DEADLINE_SECONDS,
        )
        reply_overrides = reply_future.result()
        contact_name_map = contact_name_future.result()
        engagement = engagement_future.result()

    # Parts-scan timestamps (assignment bodies included, notes excluded).
    # Earlier than Intercom's statistic when both exist — see `_first_reply_at`.
    for cid, ts in (engagement.get("firstReplyByTicket") or {}).items():
        prev = reply_overrides.get(cid)
        if ts and (prev is None or ts < prev):
            reply_overrides[cid] = ts

    linear_by_ticket = engagement.get("linearByTicket") or {}
    issue_types = _issue_types_for([i for ids in linear_by_ticket.values() for i in ids], now)
    ticket_types = {
        cid: _ticket_type_label(ids, issue_types) for cid, ids in linear_by_ticket.items()
    }

    areas = [
        {
            "squad": area["squad"],
            "label": area["label"],
            "metrics": _area_metrics(
                area["squad"],
                area["label"],
                open_register,
                created_raw,
                closed_raw,
                reply_overrides,
                company_map,
                contact_name_map,
                assignee_map,
                now,
                week_start,
                ticket_types,
            ),
        }
        for area in AREAS
    ]

    weekly_cohorts = _build_weekly_sla_cohorts(cohort_raw, reply_overrides, now, company_map)
    _attach_resolution_touches(weekly_cohorts, engagement)

    report = {
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "asOf": datetime.fromtimestamp(now, timezone.utc).isoformat(),
        # "This week" resets every Monday (Pacific) rather than being a
        # rolling N-day window - see `_current_week_start` and the module
        # docstring. `weekStartAt` tells the frontend exactly which Monday
        # this particular report's "this week" figures are counting from.
        "weekStartAt": datetime.fromtimestamp(week_start, timezone.utc).isoformat(),
        "frTargetHours": FR_TARGET_HOURS,
        "resTargetDays": RES_TARGET_DAYS,
        "weeklyCohorts": weekly_cohorts,
        "dailyEngagement": _build_daily_engagement(ku_updated, engagement, cohort_since, now, company_map),
        "engagement": {
            "complete": engagement["complete"],
            "ticketsTracked": len(engagement["byTicket"]),
            "ticketsNotYetFetched": engagement["notFetched"],
            "countsBots": ENGAGEMENT_COUNT_BOTS,
        },
        "areas": areas,
    }
    _record_history(report)
    return report
