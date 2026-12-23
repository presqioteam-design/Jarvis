"""
/public/booking: the booking line for customers, without a login (the frontend's /book page).

It can do exactly one thing: start a call with Sophie and run that call's booking steps. It can't list
sessions, bookings or customers, and nothing of Jarvis's. Every call gets a signed ticket (its session id
and an HMAC of it), so a caller can only touch their own booking. Calls are limited per device per hour
and per day overall (PUBLIC_BOOKING_CALLS_PER_HOUR / _PER_DAY), so a stranger can't run up the Gemini bill;
customers aren't recognised by phone here (see session._recognise).
"""

import hashlib
import hmac
import time
from collections import defaultdict, deque
from datetime import date

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from ..config import get_settings
from ..routers import voice
from . import client, session, tools

router = APIRouter(prefix="/public/booking", tags=["public booking"])

TICKET_HOURS = 2            # a call's ticket works for this long (calls end at 15 minutes)
STEPS_PER_CALL = 150        # booking steps one call can make
_per_ip: dict[str, deque] = defaultdict(deque)
_today = {"date": "", "calls": 0}
_steps: dict[str, int] = {}


def _key() -> bytes:
    st = get_settings()
    seed = st.cron_secret or st.gemini_api_key or st.agent_booking_api_token
    return hashlib.sha256(f"public-booking:{seed}".encode()).digest()


def _sign(sid: str, ts: int) -> str:
    return f"{ts}.{hmac.new(_key(), f'{sid}:{ts}'.encode(), hashlib.sha256).hexdigest()[:32]}"


def _check(sid: str, ticket: str) -> None:
    try:
        ts = int(ticket.split(".")[0])
    except ValueError:
        raise HTTPException(403, "This call has expired. Please call again.")
    if not hmac.compare_digest(ticket, _sign(sid, ts)) or time.time() - ts > TICKET_HOURS * 3600:
        raise HTTPException(403, "This call has expired. Please call again.")


def _ip(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for", "")
    return fwd.split(",")[0].strip() if fwd else (request.client.host if request.client else "?")


def _allow_call(ip: str) -> None:
    st, now = get_settings(), time.time()
    q = _per_ip[ip]
    while q and now - q[0] > 3600:
        q.popleft()
    if len(q) >= st.public_booking_calls_per_hour:
        raise HTTPException(429, "You've called a few times in the last hour. Please try again a little later.")
    today = date.today().isoformat()
    if _today["date"] != today:
        _today.update(date=today, calls=0)
    if _today["calls"] >= st.public_booking_calls_per_day:
        raise HTTPException(429, "The booking line is very busy today. Please try again later.")
    q.append(now)
    _today["calls"] += 1


@router.get("/info")
async def info():
    return {"company": await tools.company_name() if client.configured() else None, "open": client.configured()}


@router.post("/session")
async def start(request: Request):
    """A call with Sophie: the voice connection, and the ticket for this call's booking steps."""
    if not client.configured():
        raise HTTPException(503, "Online booking isn't available right now. Please phone us instead.")
    _allow_call(_ip(request))
    url, greeting = await voice.mint("booking")
    if not url:
        raise HTTPException(502, "We couldn't connect the call. Please try again in a minute.")
    sid = "w" + session.new_id()
    return {"url": url, "maxSeconds": voice.BOOKING_CALL_MINUTES * 60, "callsLeft": None, "callsPerDay": 0,
            "greeting": greeting, "mode": "booking", "session_id": sid, "ticket": _sign(sid, int(time.time()))}


SID = r"^w[a-f0-9]{12}$"


class ToolIn(BaseModel):
    session_id: str = Field(pattern=SID)
    ticket: str = Field(max_length=60)
    name: str = Field(max_length=40)
    args: dict = Field(default_factory=dict)


@router.post("/tool")
async def tool(body: ToolIn):
    _check(body.session_id, body.ticket)
    if body.name not in tools.NAMES:
        raise HTTPException(400, "Unknown booking step")
    _steps[body.session_id] = _steps.get(body.session_id, 0) + 1
    if _steps[body.session_id] > STEPS_PER_CALL:
        raise HTTPException(429, "This call has made too many steps.")
    if len(str(body.args)) > 2000:
        raise HTTPException(413, "Too much detail in one step.")
    out = await tools.run(tools.active_sid(body.session_id, "public"), body.name, body.args, "public")
    return out


class TranscriptIn(BaseModel):
    session_id: str = Field(pattern=SID)
    ticket: str = Field(max_length=60)
    lines: list[dict] = Field(default_factory=list, max_length=60)
    ended: str | None = Field(default=None, max_length=80)


@router.post("/transcript")
async def transcript(body: TranscriptIn):
    _check(body.session_id, body.ticket)
    sid = tools.active_sid(body.session_id, "public")
    async with session.lock(sid):
        s = session.load(sid, "public")
        if not s.get("events"):        # nothing was booked on this call: don't keep its chatter
            return {"ok": True}
        for line in body.lines[-60:]:
            who, text = str(line.get("who", ""))[:10], str(line.get("text", ""))[:500]
            if text:
                s.setdefault("transcript", []).append({"t": session.now_utc().isoformat(), "who": who, "text": text})
        s["transcript"] = s.get("transcript", [])[-300:]
        if body.ended:
            session.close(s, body.ended)
        tools.save_later(s)
    return {"ok": True}
