"""
Booking engine: Jarvis books rides in Orion (the taxi dispatch system) by voice or from the dashboard.

The LLM manages the conversation; the backend controls memory, workflow, rules and the booking itself.

  session.py  the booking from first word to last: memory, the steps, checks, loop detection, booking once, the log
  tools.py    the voice call's tools (booking_update, booking_confirm, ...) and what Jarvis is told
  address.py  UK addresses as people say them: postcodes, landmarks, house names, partial and saved addresses
  geo.py      Google geocoding and driving routes (with traffic), OpenStreetMap as a fallback
  pricing.py  the fare from Orion's pricing (never made up)
  parse.py    dates, times, phone numbers, counts as said
  client.py   Orion's HTTP API
  router.py   /booking endpoints

Nothing is booked until the caller has heard the read-back of exactly those details and said yes.
"""
