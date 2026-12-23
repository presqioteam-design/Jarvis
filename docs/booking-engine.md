# Voice booking engine: architecture, status and plan

_23 December 2026_

## The principle

The LLM manages the conversation. The backend controls memory, workflow, business rules, validation and the booking itself. The model never decides whether a booking is complete, valid, priced or already made: it reports what the caller said, and the backend answers with the whole booking and the single next step.

## Root causes of the reported problems

Most of the reported behaviour comes from one design choice: the booking lived inside the LLM's conversation history.

| Symptom | Root cause | Fix (code, not prompt) |
|---|---|---|
| Asks again for information already given | Captured details existed only in the model's context; long calls, interruptions and tool round-trips push them out or garble them | A session object per call holds every detail; every tool answer returns `known` (all captured details) |
| Reads the booking back 6–7 times after "yes" | Nothing recorded that the read-back had been heard, so each turn the model re-derived "I should confirm"; the confirm tool also required the model to re-send all details | The backend records each read-back with a fingerprint of the details. After it, the next step is `await_yes` (ask yes/no, don't re-read). `booking_confirm` takes no details, so a "yes" is one call |
| Restarts the booking after a correction | The quote and booking were one monolithic tool call; changing anything meant rebuilding it | `booking_update` merges single fields. Dependencies are recomputed by fingerprint: a time change re-prices and re-reads only the change; a passenger change re-checks the vehicle |
| Double bookings / unclear failures | No idempotency; errors were retried or reported vaguely | The booking is recorded as "sending" before the request. 5xx/timeout = `uncertain`, never resent, staff alerted. The same trip for the same phone within 24 h needs explicit "book again" |
| Escalates to a human at minor difficulty | The model had no recovery path except giving up | The backend offers targeted alternatives: address choice lists, "just the house number", postcode, a landmark, spelling. Hand-off only on system failure or request |
| Loops | Nothing detected repetition | The backend counts repeated next steps, repeated confirmation requests and turns with no progress, and changes the approach (see Loop detection) |

## Architecture

```
caller ⇄ voice model (Gemini Live today; LiveKit + Deepgram on the phone line)
              │ booking_update / booking_confirm / booking_status / booking_cancel / booking_new
              ▼
        session engine (apps/api/app/booking/session.py)  ──►  Firestore: booking_sessions (state, slots, events, transcript)
          │      │        │          │                                booking_customers (saved addresses per phone)
          │      │        │          │                                booking_keys (duplicate guard), bookings
          ▼      ▼        ▼          ▼
     address   geo     pricing    Orion client
   (Places,  (Routes,  (Orion     (lookup by phone, depot,
   postcodes  traffic)  pricing)   POST /agent/bookings)
   .io, saved)
```

### Workflow (deterministic)

`collecting → confirming → booking → booked → closed`, with `uncertain` (Orion failed mid-booking: never resent) and back to `collecting` when a detail changes or Orion rejects a field.

Required details, in the order the backend asks for missing ones: phone → name (only if Orion doesn't know the number) → pickup → drop-off → date → time → one way/return → return time → passengers → cases → flight number (airport pickups) → anything for the driver.

Validation, done as soon as the details it needs exist:
- pickup not in the past
- return pickup after the outbound arrival
- pickup ≠ drop-off
- 1–7 passengers (5+ means a 7-seater automatically)
- 0–10 cases
- UK addresses within 400 km of the depot
- a valid UK postcode (checked with postcodes.io)

### Session memory

There is one session per call, keyed by a call ID that the client sends with every tool call. Everything said is merged into `slots`. Address candidates waiting for a choice and partial addresses are kept in `pending`. A server restart loses nothing, because the session is in Firestore.

### Confirmation and booking

- A booking is only sent from `confirming`, and only if the last read-back's fingerprint matches the current details. Changing anything after the read-back forces a new one, which says only the changes.
- **Idempotency.** The session books once: a second "yes" returns the same reference. The status is saved as "sending" before the request goes out.
- **Duplicate guard.** The same phone, trip and time within 24 hours is refused unless the caller explicitly says "book again".
- **Outcomes:**
  - 2xx with a booking ID: booked. The caller hears the reference, staff get a Telegram message, and the addresses are saved for next time.
  - 5xx, a timeout, or no ID: `uncertain`. It is never resent, and staff are alerted with the full details.
  - 4xx: Orion's reason goes back into `collecting` so the detail can be fixed. After two rejections, it's handed to staff.
- **Payload conventions** (matching the existing gateway):
  - `notes` is empty.
  - `pickup_note` is "Passengers: X. Cases: Y" plus the caller's note.
  - `number_of_luggages` and `tripType: "Airport"` are sent only for airport trips.
  - `route_locations` carries the latitude and longitude of both addresses.
  - Fare fields come from pricing.
  - A return journey is two legs in one request.

### Address recognition

| Input | Handling |
|---|---|
| Full UK postcode | Checked with postcodes.io; a bare postcode asks only for the house number or name |
| House name and postcode (rural) | The postcode places the car; the name goes to the driver |
| Landmarks, businesses ("Tesco", "the hospital") | Google Places text search, biased to 50 km around the depot (from Orion's operational settings) |
| Several different matches | Offers up to 3 for the caller to choose from |
| Street only | Asks only for the house number, then completes the same street |
| A house number with the address | The match must contain that number (prevents "14 High St" becoming "76 High St") |
| "Home", "same as last time" | Addresses this phone number used on earlier Jarvis bookings |
| Phonetic and partial spellings | Places' fuzzy matching; on a second failure the backend switches to postcode or landmark |

Evaluated: Google Places (New) is enabled and used. postcodes.io is free and used. Google Address Validation is not enabled on the key, and isn't needed for spoken input: it validates complete addresses, while callers give partial ones. Ideal Postcodes or getAddress.io (Royal Mail PAF, house-level) would let us read out the houses on a postcode. That's worth adding if rural pickups prove hard.

### Loop detection and recovery

- The same question asked three times or more: the backend switches strategy. For example, it asks for the postcode or a landmark, asks the caller to spell the name, or says the number slowly in groups.
- Confirmation asked three times without an answer: one plain "yes or no?" question.
- Four turns with no new information: summarise what is known in one line, then ask the one missing thing.
- An address not found twice: postcode or nearest landmark, with the exact spot left as a driver note.
- An internal error: retry once, then hand to staff. Orion failures are handled as described under Confirmation and booking.

### Logging

`booking_sessions/{id}` holds every tool call with its arguments, every state transition and its reason, address resolutions, routes, prices, API calls (status, latency, body excerpt), loop and no-progress events, errors, and the call transcript. The Booking engine page shows the log with steps and transcript tabs.

## Status of the 12 requirements

| # | Requirement | Status |
|---|---|---|
| 1 | Session memory | Done |
| 2 | Deterministic workflow | Done (no availability check: Orion has no availability API for the agent key) |
| 3 | Confirm once, idempotent | Done; tested: a second "yes" doesn't book, 500 is never resent |
| 4 | Address recognition | Done (Places, postcodes, house names, partial, saved); PAF lookup recommended later |
| 5 | Interruptions, any order | Done: any field in any call; questions mid-booking answered from `known` |
| 6 | Corrections | Done: fingerprint-based recompute and change-only read-back |
| 7 | Minimal escalation | Done: escalation only on system failure or request |
| 8 | Customer recognition by phone | Done: Orion lookup and saved addresses. Previous bookings and preferences from Orion need an agent route |
| 9 | Loop detection | Done |
| 10 | Voice tuning | Partly: Gemini Live end-of-turn pause raised to 900 ms. Deepgram/LiveKit tuning applies to the phone line (see below) |
| 11 | Call closure | Done: reference, "anything else?", goodbye, automatic hang-up |
| 12 | Logs and tests | Logs done. 48 offline scenario checks (`apps/api/scripts/test_booking.py`). Accent and audio tests and an ORION verification route still to do |

## Blockers on the ORION side

1. **`POST /agent/bookings` returns 500** (seen today on calls and on a direct request). Their server log for those times will show the failing field or step. Until it's fixed, every booking ends in `uncertain`, safely and without a duplicate.
2. **Pricing (solved): the fare comes from the pricing service** (`PRICING_SERVICE_URL`, key in `x-api-key`), not Orion. Each quote sends the road miles from Google (depot → pickup, the ride, drop-off → depot), the local pickup time, the journey type, waiting time and 7-seater. The service then applies the company's rules:
   - A return is sent as `Round Trip`, and the way back is charged at the service's return percentage (50% today).
   - Small-hours pickups carry a night surcharge, and a 7-seater adds a vehicle surcharge.
   - Fixed published fares (airports, stations) apply only when the pickup is at the depot.
   - The read-back names the total, the split between the outward and return legs, and any surcharge. Each leg's share is sent to Orion as `estimated_fare`.
   - If the service can't be reached, the booking goes ahead with "Orion sets the fare". `BOOKING_REQUIRE_FARE=true` blocks booking without a fare.
   - **Price checks:** `booking_quote` answers "how much from A to B, one way or return?" at any point in a call, before any booking details. It returns both fares, the miles and the drive time. If no time is given it prices a daytime pickup. The places are kept, so the caller can go straight on to book.
3. **No booking read-back route for the agent key** (`GET /dashboard/bookings/:id`). With one, the engine would verify each booking after creating it and could answer "what's the status of my booking?".
4. **No previous bookings or saved addresses in `customers/lookup`.** Adding them would let returning callers say "home" on their first call through the agent.
5. **The journey types list.** Only "One Way" is confirmed; "Return" is assumed.

## Recommendations for the phone line (LiveKit and Deepgram)

- **Turn detection:** use LiveKit's turn-detector model rather than silence alone. Set `min_endpointing_delay` around 0.5 s, and raise `max_endpointing_delay` to about 3 s so that callers reading out numbers aren't cut off.
- **Interruptions:** allow interruptions with a short `min_interruption_duration`, around 0.5 s, so coughs don't cancel speech.
- **Deepgram:** use Nova-3 with `smart_format` and `numerals` for phone numbers and postcodes. Set `endpointing` around 300–500 ms and `utterance_end_ms` around 1000 ms. Use keyterm prompting with local town and street names and the company name.
- **Latency:** start the response while the backend works. Every tool already returns in one round trip with everything needed for the next sentence.
- **Use this session engine on the phone line too.** The engine is not tied to any channel: the gateway would call the same `/booking/tool` steps with the call SID as the session ID, and get the same memory, rules and idempotency.

## Plan and timeline

| Phase | Scope | Estimate |
|---|---|---|
| 1 (done) | Session engine, workflow, idempotent booking, phone recognition, depot, addresses, loop detection, logging, dashboard, 48 scenario checks | Done, 23 Dec |
| 2 | Live tests on dev ORION once the 500 is fixed; post-booking verification once a read-back route exists | 1–2 days after each ORION change |
| 3 | Phone line on the same engine (LiveKit/Deepgram gateway calls `/booking/tool`), plus tuning above | 3–5 days |
| 4 | Evaluation: recorded calls covering accents, interruptions, corrections, ambiguous addresses and API failures, run automatically; a metrics view for completion, retention, duplicates, loops and escalations | 1 week |
| 5 | Optional: Royal Mail PAF address lookup, booking amendments and cancellations by voice, repeat bookings | 1 week |

## Measuring the success criteria

All are computed from `booking_sessions` events:
- **Autonomous completion:** sessions that reach `booked` without a staff hand-off, out of sessions with all details.
- **Retention:** no `ask` for a slot that was already filled.
- **Duplicates:** `booking_keys` collisions that were booked.
- **Confirmation loops:** `read_back` count greater than 1 without a change.
- **Escalation rate:** hand-offs not caused by system failure, out of all sessions.
