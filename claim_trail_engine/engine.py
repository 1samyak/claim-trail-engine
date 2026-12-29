"""Deterministic in-memory event replay with explicit transition guards."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import re

TOKEN = re.compile(r"[A-Z][A-Z0-9_-]{0,31}", re.ASCII)
ACTORS = {"intake", "reviewer", "supervisor", "requester", "appeal_reviewer"}
EVENT_FIELDS = {"id", "claim", "at", "role", "action", "reason"}
# Closed vocabulary; no arbitrary free text enters the trail.
REASONS = {"received", "documents_needed", "documents_received",
           "schedule_change", "review_complete", "request_review", "appeal_complete"}
TRANSITIONS = {
    ("unopened", "register"): ("intake", "queued", "received"),
    ("queued", "begin"): ("reviewer", "reviewing", "received"),
    ("reviewing", "request_documents"): ("reviewer", "waiting", "documents_needed"),
    ("waiting", "receive_documents"): ("intake", "queued", "documents_received"),
    ("queued", "reassign"): ("supervisor", "queued", "schedule_change"),
    ("reviewing", "reassign"): ("supervisor", "queued", "schedule_change"),
    ("reviewing", "close_review"): ("reviewer", "review_closed", "review_complete"),
    ("review_closed", "request_appeal"): ("requester", "appeal_queued", "request_review"),
    ("appeal_queued", "begin_appeal"): ("appeal_reviewer", "appeal_reviewing", "received"),
    ("appeal_reviewing", "close_appeal"): ("appeal_reviewer", "appeal_closed", "appeal_complete"),
}


class InvalidInput(ValueError):
    """Error messages contain only fixed schema labels, not raw values."""


def utc(value):
    if not isinstance(value, str) or not re.fullmatch(
            r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", value, re.ASCII):
        raise InvalidInput("invalid UTC timestamp")
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        raise InvalidInput("invalid UTC timestamp") from None


def stamp(value):
    return value.isoformat(timespec="seconds").replace("+00:00", "Z") if value else None


def token(value):
    return isinstance(value, str) and TOKEN.fullmatch(value) is not None


def validate(document):
    if type(document) is not dict or set(document) != {"policy", "as_of", "events"}:
        raise InvalidInput("invalid document fields")
    policy = document["policy"]
    if type(policy) is not dict or set(policy) != {"version", "review_hours", "appeal_hours"}:
        raise InvalidInput("invalid policy fields")
    if not token(policy["version"]):
        raise InvalidInput("invalid policy version")
    for field in ("review_hours", "appeal_hours"):
        if type(policy[field]) is not int or not 1 <= policy[field] <= 8760:
            raise InvalidInput("invalid policy duration")
    as_of = utc(document["as_of"])
    events = document["events"]
    if type(events) is not list or len(events) > 10000:
        raise InvalidInput("invalid event collection")
    for event in events:
        if type(event) is not dict or set(event) != EVENT_FIELDS:
            raise InvalidInput("invalid event fields")
        if not token(event["id"]) or not token(event["claim"]):
            raise InvalidInput("invalid event identifier")
        if not isinstance(event["role"], str) or event["role"] not in ACTORS:
            raise InvalidInput("invalid event role")
        if not isinstance(event["reason"], str) or event["reason"] not in REASONS:
            raise InvalidInput("invalid reason code")
        if not isinstance(event["action"], str) or event["action"] not in {a for _, a in TRANSITIONS}:
            raise InvalidInput("invalid action")
        if utc(event["at"]) > as_of:
            raise InvalidInput("event later than as-of")
    return policy, as_of, events


def deadline(start, hours):
    try:
        return start + timedelta(hours=hours)
    except OverflowError:
        raise InvalidInput("deadline exceeds timestamp domain") from None


@dataclass
class Claim:
    state: str = "unopened"
    review_due: datetime | None = None
    appeal_due: datetime | None = None
    review_closed: datetime | None = None
    review_late: bool | None = None


def replay(document):
    """Replay supplied order; return positional audit, excluding raw identifiers.

    Well-formed rejected events consume their event ID. Conflicting IDs cannot
    overwrite the first result. A unique well-formed event advances the stream
    watermark if its timestamp is not older than the previous one, even if
    rejected by the workflow. Exact retries never advance that watermark.
    """
    policy, as_of, events = validate(document)
    claims, slots, seen, trail = {}, {}, {}, []
    watermark = None
    for pos, event in enumerate(events):
        key, cid, at = event["id"], event["claim"], utc(event["at"])
        audit = {"position": pos, "policy_version": policy["version"]}
        if key in seen:
            prior_event, prior_index, prior_result = seen[key]
            if event == prior_event:
                audit.update(status="replayed", original_position=prior_index,
                             original_status=prior_result)
            else:
                audit.update(status="rejected", code="event_id_conflict")
            trail.append(audit)
            continue
        state = claims.get(cid, Claim())
        audit["before"] = state.state
        if cid in slots:
            audit["claim_slot"] = slots[cid]
        rule = TRANSITIONS.get((state.state, event["action"]))
        code = None
        if watermark is not None and at < watermark:
            code = "out_of_order"
        else:
            watermark = at
            if rule is None:
                code = "transition_denied"
            elif event["role"] != rule[0]:
                code = "role_denied"
            elif event["reason"] != rule[2]:
                code = "reason_mismatch"
            elif event["action"] == "request_appeal" and (
                    state.appeal_due is None or at > state.appeal_due):
                code = "appeal_window_expired"
        if code:
            audit.update(status="rejected", code=code, after=state.state)
        else:
            state.state = rule[1]
            if event["action"] == "register":
                state.review_due = deadline(at, policy["review_hours"])
            elif event["action"] == "close_review":
                state.review_closed = at
                state.review_late = at > state.review_due
                state.appeal_due = deadline(at, policy["appeal_hours"])
            claims[cid] = state
            if cid not in slots:
                slots[cid] = len(slots) + 1
            audit["claim_slot"] = slots[cid]
            audit.update(status="accepted", after=state.state)
        seen[key] = (dict(event), pos, audit["status"])
        trail.append(audit)
    # Stable labels are based on accepted registration order, not source IDs.
    results = []
    for i, claim in enumerate(claims.values(), start=1):
        results.append({
            "claim_slot": i, "state": claim.state,
            "review_due": stamp(claim.review_due), "appeal_due": stamp(claim.appeal_due),
            "review_closed": stamp(claim.review_closed),
            "review_late": claim.review_late,
            "review_overdue": claim.review_closed is None and as_of > claim.review_due,
            "appeal_window_open": claim.state == "review_closed" and as_of <= claim.appeal_due,
        })
    return {"policy_version": policy["version"], "as_of": stamp(as_of),
            "claims": results, "audit": trail}
