"""/booking: the voice call's booking tools, the dashboard page, and the diagnostic logs."""

from fastapi import APIRouter, Depends, HTTPException
from google.cloud import firestore
from pydantic import BaseModel, Field

from ..deps import require_user
from ..firebase import col
from ..timeutil import now_utc
from . import client, session, tools

router = APIRouter(prefix="/booking", tags=["booking"], dependencies=[Depends(require_user)])

SID = r"^[\w-]+$"


class ToolIn(BaseModel):
    session_id: str = Field(min_length=6, max_length=60, pattern=SID)
    name: str = Field(max_length=60)
    args: dict = Field(default_factory=dict)
    channel: str = Field(default="voice", pattern=r"^(voice|page)$")


@router.post("/tool")
async def tool(body: ToolIn):
    """A booking step: from a voice call (Jarvis's tool call, relayed by the browser) or from the page."""
    if body.name not in tools.NAMES:
        raise HTTPException(400, "Unknown booking step")
    return await tools.run(tools.active_sid(body.session_id), body.name, body.args, body.channel)


@router.get("/status")
async def status():
    out = {"configured": client.configured()}
    if out["configured"]:
        try:
            op = await client.operational()
            out |= {"company": op.get("company_name"), "depot": op.get("depot_address")}
        except client.OrionError as e:
            out["error"] = str(e)
    return out


class TranscriptIn(BaseModel):
    session_id: str = Field(min_length=6, max_length=60, pattern=SID)
    lines: list[dict] = Field(default_factory=list, max_length=200)
    ended: str | None = Field(default=None, max_length=80)


@router.post("/transcript")
async def transcript(body: TranscriptIn):
    """What was said on a call that worked on a booking, for the diagnostic log."""
    sid = tools.active_sid(body.session_id)
    async with session.lock(sid):
        s = session.load(sid)
        for line in body.lines[-200:]:
            who, text = str(line.get("who", ""))[:10], str(line.get("text", ""))[:1000]
            if text:
                s.setdefault("transcript", []).append({"t": now_utc().isoformat(), "who": who, "text": text})
        s["transcript"] = s.get("transcript", [])[-300:]
        if body.ended:
            session.close(s, body.ended)
        tools.save_later(s)
    return {"ok": True}


@router.get("/sessions")
async def sessions(limit: int = 20):
    """Recent bookings in progress or done, newest first, for the page's log."""
    q = col("booking_sessions").order_by("updatedAt", direction=firestore.Query.DESCENDING).limit(min(limit, 50))
    out = []
    for d in q.stream():
        s = d.to_dict()
        out.append({"id": s["id"], "channel": s.get("channel"), "state": s.get("state"), "updatedAt": s.get("updatedAt"),
                    "known": session.known(s), "events": len(s.get("events", []))})
    return {"sessions": out}


@router.get("/sessions/{sid}")
async def session_detail(sid: str):
    s = session.load(sid)
    if not s.get("events"):
        raise HTTPException(404, "No such booking session")
    return {"id": sid, "state": s["state"], "known": session.known(s), "events": s.get("events", []),
            "transcript": s.get("transcript", []), "booking": s.get("booking")}


@router.get("/bookings")
async def recent():
    q = col("bookings").order_by("bookedAt", direction=firestore.Query.DESCENDING).limit(30)
    return {"bookings": [d.to_dict() for d in q.stream()]}
