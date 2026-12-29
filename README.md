# Claim Trail Engine

A small, offline claims-workflow simulator for developers testing event-processing rules before connecting a claims product to any real system. It answers questions such as: did review start before intake, does replay advance the workflow twice, was a deadline crossed, and can a regular reviewer start an appeal?

It does **not** decide whether a claim should be approved, estimate its value, pay money, or implement any jurisdiction's insurance requirements.

## Try the synthetic example

Requires Python 3.11 or later. No runtime dependencies or credentials.

```sh
python -m claim_trail_engine replay examples/fictional-claims.json
python -m unittest discover -s tests -v
```

To install and use the command:

```sh
python -m pip install .
claim-trail-engine replay examples/fictional-claims.json
```

The example deliberately closes a review three hours after its fictional deadline, files an appeal exactly at the inclusive appeal boundary, repeats the appeal input, and denies an attempt to begin the appeal using the wrong role. With the correct role, the appeal then closes. Expected audit dispositions: seven accepted events, one replay, one rejection, and two accepted events. The final state is `appeal_closed`, and `review_late` is true. Closing a process does not mean accepting or rejecting a claim.

## State machine

| From | Action | Role | To | Reason code |
|---|---|---|---|---|
| unopened | register | intake | queued | received |
| queued | begin | reviewer | reviewing | received |
| reviewing | request_documents | reviewer | waiting | documents_needed |
| waiting | receive_documents | intake | queued | documents_received |
| queued or reviewing | reassign | supervisor | queued | schedule_change |
| reviewing | close_review | reviewer | review_closed | review_complete |
| review_closed | request_appeal | requester | appeal_queued | request_review |
| appeal_queued | begin_appeal | appeal_reviewer | appeal_reviewing | received |
| appeal_reviewing | close_appeal | appeal_reviewer | appeal_closed | appeal_complete |

Reassignment returns the work to the queue; no actual assignee identity is recorded. This is a single-appeal reference model, not a general workflow editor. The host supplies authenticated roles and a trusted chronology; names of roles are not authorization credentials.

## Replay contract

Each JSON document has precisely three keys: `policy`, `as_of`, and `events`. Policy fields are `version` (opaque token), `review_hours`, and `appeal_hours` (integers 1–8760). Use separate documents for different version epochs; v0.1 does not migrate in-flight claims across versions. The version is a caller-supplied label, not a signed registry.

Each event has exactly `id`, `claim`, `at`, `role`, `action`, and `reason`. Identifiers must be opaque uppercase ASCII tokens (first character A–Z, up to 32 characters, remaining characters A–Z, 0–9, underscore, hyphen). Timestamps must be UTC second-resolution ISO strings ending in Z. Replay uses only the supplied events and as-of time, not the system clock.

- All schema fields and timestamps are checked before replay. Invalid structure aborts the complete batch, as do timestamps after as-of, duplicate JSON keys, or impossible deadline arithmetic. CLI exit 2 signals invalid input, exit 0 means replay completed (inspect individual audit statuses).
- Events are processed in supplied order, with a global non-decreasing timestamp watermark. Equal timestamps retain input order. A newly seen, well-formed non-backdated event advances the watermark even if its action is rejected. Backdated events are rejected and do not advance it.
- Event IDs are globally scoped per replay. Exact retries report the original position and result, even if the original event was rejected. A conflicting payload cannot overwrite the first record. Corrected requests require new IDs and must meet current chronology and workflow guards.
- Invalid transitions, mismatched roles/reasons and expired appeals leave claim state unchanged. Only accepted registrations create claim slots.
- Review due = registration UTC + policy review hours. Waiting or reassignment does not stop/reset the timer; it is a deliberately simple continuous elapsed-hour policy. Review at due is on time, late review is permitted but marked. Open reviews are overdue only after due.
- Appeal due = review close UTC + policy appeal hours. Appeal may be requested at or before due. Starting/closing a previously accepted appeal has no separate deadline in this preview.

Audit rows report position, status, fixed rejection code (where applicable), policy version, workflow states and a positional claim slot where the claim is known. Retries refer to their original row. No raw event or claim IDs, reasons, free text or input payload are output. Claims are identified by accepted registration order. Policy label and dates remain visible; they too must be synthetic. This is output minimization, **not anonymization**: source identifiers remain in process memory and positional records can be linked back by someone with the input file.

## Scope and next steps

Use synthetic inputs only. There is no HTTP server, database, persistent idempotency, cryptographic attestation, actor identity, access control, calendar/business-day policy, compliance verification, document intake, payment, or financial decision. The engine is not thread-safe storage; replay is a pure batch simulation. The CLI bounds JSON input to 2 MB and the schema accepts up to 10,000 events per document, but these are safeguards, not a hardened hostile-input sandbox.

Useful extensions include a separately signed policy registry, migration replay, actor identity binding, business-hour calendar adapters with explicit coverage, transactional state/event storage, and versioned clock proofs. Those extensions require independent security and domain review rather than a quiet expansion of the simple policy.

Apache-2.0. Contributions with small synthetic event histories and explicit boundary cases are welcome.
