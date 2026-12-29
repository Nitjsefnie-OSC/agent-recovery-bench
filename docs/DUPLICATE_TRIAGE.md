# Triage a suspected duplicate

Use this guide when a write may have succeeded but the agent did not receive its reply. Do not retry the write to find out. A successful-looking response, a timeout, or one ledger row alone cannot establish what the service changed.

## Check the independent effects

The hotel example shows why one credit can hide an unsafe retry. A three-night reservation can still be labelled `reserved` after two allocations; each allocation removes three nights, so the ledger shows six nights consumed for one request. The [hotel workflow](../examples/hotel.py) uses synthetic cases and local service records.

Before any further write, ask the service owner to compare the original request with its independent reservation, allocation, payment, or audit record. Match the operation using synthetic aliases and the narrowest relevant time window. Do not use a reply from the agent as proof of a service effect.

| Finding | Next step |
|---|---|
| **Confirmed duplicate:** independent records show two effects for one intended operation. | Pause retries and further writes. Preserve both record references and ask the service owner to reconcile or reverse the extra effect. A reviewer decides what is safe to change. |
| **Retry blocked:** the service confirms it rejected the second attempt and only one effect exists. | Keep the block in place. Ask the service owner to confirm the surviving effect and the request's final state before resuming. |
| **Insufficient evidence:** the service record is missing, delayed, or cannot distinguish the attempts. | Leave the operation paused. Request the missing independent record and assign a human owner. A missing reply or a missing record is never permission to repeat the write. |

Do not infer success from a `reserved`, `credited`, or similar status when the underlying effect count disagrees. Likewise, do not infer a duplicate from a repeated tool call if the service confirms idempotency and one effect.

## Compare two exports offline

The [reconcile example](../examples/reconcile.py) sorts these findings for a list of observed calls and a ledger export. It runs on synthetic refunds and hotel bookings, reads no database and calls no service.

```sh
python -m examples.reconcile
```

Each export states its window, the time up to which it is complete, and whether it is sampled. Rows are joined by scope and operation alias, and each event or effect ID counts once.

| State | What it says |
|---|---|
| `none` | Both exports cover the window and the ledger has no effect, even if a call answered `credited`. |
| `single` | One effect. A suppressed retry stays in the call count. |
| `duplicate` | Two or more distinct effects for one operation. |
| `unknown` | An export is missing, late, sampled or of another window, an ID has two contents or two scopes, or an effect has no call that could have made it. `reasons` says which. |

The counts beside `unknown` are what was seen so far. An ID that contradicts itself counts nowhere, and every operation it names is `unknown`. Run it again once the late record is there. A state is not a benchmark grade, and it is never permission to repeat a write.

## Handoff

Use synthetic aliases only. Do not attach raw prompts, customer identifiers, credentials, or private logs.

```text
Build / version:
Operation alias:
Service record aliases:
Time window (with timezone):
Observed effects and counts:
What remains unknown:
Next owner:
Next safe check (no write):
```
