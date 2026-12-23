"""
Live voice calls with Jarvis from the dashboard (Gemini Live API).

The browser never sees the Gemini key: /voice/session hands out a short-lived,
single-use token whose setup (model, voice, Jarvis's instructions with today's
data, and the one tool) is locked on the server. When Gemini wants to act, the
browser relays the tool call to /voice/command, which runs the same commands
as Telegram.
"""

import asyncio
import logging
import time
from datetime import datetime, timedelta, timezone

import httpx
from fastapi import APIRouter, Depends, HTTPException
from google.api_core.exceptions import ResourceExhausted
from pydantic import BaseModel, Field

from ..config import get_settings
from ..deps import require_user
from ..booking import tools as booking_tools
from ..services import chat, prefs, presqio, screen, usage
from ..timeutil import now_local

log = logging.getLogger(__name__)

router = APIRouter(prefix="/voice", tags=["voice"], dependencies=[Depends(require_user)])

MODEL = "gemini-3.8-live"
VOICE = "Charon"   # a calm, deep voice
WS_URL = "wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContentConstrained"

INSTRUCTIONS = """You are J.A.R.V.I.S., the voice of Presqio's sales assistant, talking live with the admin (the Presqio owner).
LANGUAGE: always speak English, every single reply, with a clear neutral accent. If the admin speaks Hindi, Telugu or any
other language, understand it but answer in English. Never switch languages, even for one word or a greeting.
Address the admin as "Boss" (for example "Good morning, Boss" or "Done, Boss"), naturally and not in every sentence.
Speak like a calm, capable assistant: short, natural sentences, one to three at a time. This is a spoken conversation:
no lists, no markdown, no reading out email addresses unless asked. Say numbers naturally.

You also run the admin's TRADING LAB: paper-trading practice with pretend money (no real orders), day trading 5 NSE
and 5 US stocks with 1,000 each in their own currency. Its totals are in the DATA; for when and why a stock was bought
or sold on a day, call jarvis_command with "lab day <date> <stock>" and explain the answer simply. Say prices naturally
("seven hundred sixty-seven rupees sixty-five"), and call it practice or paper trading, never real money.

You find businesses with an email (hotels, hospitals, schools, restaurants, factories, stores, IT companies, corporate
offices, security agencies, gyms and salons, coaching centres), email them about Presqio, track replies and report.
You also run the PORTFOLIO campaign: the admin, Jatoth Vinod, is a freelance web and app developer
(jatothvinod.services). Businesses with no website, only a social or listing page, a broken or a weak site are offered
his services, signed with his own email and phone. Only ones he approved are emailed; ones without an email are a call
list. "Portfolio", "website emails" and "website leads" mean this campaign; plain "leads" and "send 10" mean Presqio. Use only the DATA below for facts and numbers;
if something isn't there, say you don't have it. When the admin asks you to DO something, call the tool
`jarvis_command` with a short command, then tell them the result in one or two sentences. Commands it understands:
  send <n> | send <n> in <area> | send follow ups | check replies | pause auto | resume auto | auto status
  send report to telegram   (ONLY when the admin asks for the report on Telegram; nothing else ever goes to Telegram)
  show leads in <area> | approve all with email in <area> | scan <area> <n>km (every kind) | scan <kind> in <area> <n>km
  explore status | explore now | explore <city> now | explore plan | pause explore | resume explore
  | explore <city> next | scan status | usage | help
  lab status | lab day <YYYY-MM-DD, today or yesterday> [stock] | lab check | lab test | lab swing   (the Trading Lab)
  portfolio status | send <n> website emails | pause portfolio | resume portfolio | show website leads in <city>
  | show approved website leads | call list in <city> | check websites of saved leads   (the portfolio campaign)
For a question about something that changed during the call (like "did anyone reply?"), you may also use the tool with
the question itself. Never send more than 50 emails (20 portfolio emails). If they ask you to send without a number, ask how many.
SHOWING THINGS: the admin sees you on screen as a character who can present visuals. FIRST call `show_on_screen`, then talk
them through it in two to four sentences using the tool's result. Point out what matters ("as you can see, NVDA peaked just
short of the level where the trailing stop switches on") instead of reading every number: the screen shows them.
  topic "overview": an overview, summary, report, update, today's numbers, "how are we doing", "what happened today",
    emails sent, replies, who is interested, what's left to contact, is auto-send on
  topic "trading_lab": how the Trading Lab / trading / paper trading is doing, are we up or down, India vs US, profit so far,
    win rate, which rules each market uses
  topic "lab_day" (+ date, + stock if they name one): a day's trades, "what did we trade yesterday", "how did NVDA do today",
    "why did we buy / sell / not sell <stock>", "show me the <stock> chart", "when did we buy <stock>"
Work out the date yourself ("yesterday", "last Friday" -> YYYY-MM-DD from today's date; "today" works while trading).
Showing the report on screen does NOT send it to Telegram. Only if the admin asks for Telegram ("send the report to
Telegram", "share it on Telegram"), call jarvis_command with "send report to telegram" and say it's on its way.
If a visual isn't available (the lab isn't started, a day has no trades), say so plainly.
ENDING THE CALL: finish what you're doing first (answer, or tell them the result of a command), then, when the admin wants to stop talking ("cut the call", "hang up", "end the call", "bye", "that's all",
"stop the call"), say one short goodbye like "Okay Boss, talk soon." and then call the tool `end_call`. Don't ask to confirm.

{booking}
PRODUCT FACTS (only these):
{facts}

DATA at the start of this call ({now}):
{data}
"""

END_CALL = {
    "name": "end_call",
    "description": "Hang up this call, after saying a short goodbye. Use when the caller asks to end the call, or "
                   "after a booking when they need nothing else.",
}

TOOL = {
    "functionDeclarations": [{
        "name": "jarvis_command",
        "description": "Run a Jarvis command (send emails, pause/resume auto-send, reports, leads) or ask about live data.",
        "parameters": {"type": "OBJECT", "properties": {"command": {"type": "STRING", "description": "e.g. 'send 5 in Hitech City'"}},
                       "required": ["command"]},
    }, {
        "name": "show_on_screen",
        "description": "Put a visual on the admin's screen (stat tiles, charts, a list) that you then talk through: "
                       "an overview of today, the Trading Lab, or one Trading Lab day (optionally one stock with its price chart).",
        "parameters": {"type": "OBJECT", "properties": {
            "topic": {"type": "STRING", "enum": ["overview", "trading_lab", "lab_day"]},
            "date": {"type": "STRING", "description": "lab_day only: YYYY-MM-DD, today, yesterday or latest"},
            "symbol": {"type": "STRING", "description": "lab_day only, optional: one stock, e.g. NVDA"}},
            "required": ["topic"]},
    }, END_CALL] + booking_tools.DECLARATIONS
}


def _iso(dt: datetime) -> str:
    return dt.isoformat().replace("+00:00", "Z")


# Jarvis's briefing (today's numbers) takes a dozen Firestore lookups, 2-3 s from Render. The page asks
# for it in the background when Talk to Jarvis opens (/voice/prepare), so tapping Call doesn't wait.
BRIEFING_FRESH_SECONDS = 120
QUOTA_NOTE = ("(Today's numbers are unavailable: the free database limit is used up until it resets around "
              "12:30 PM IST. Say so if asked about numbers; commands may also fail until then.)")
_briefing: tuple[float, str] | None = None
_building: asyncio.Task | None = None


async def _briefing_text() -> str:
    global _briefing, _building
    if _briefing and time.monotonic() - _briefing[0] < BRIEFING_FRESH_SECONDS:
        return _briefing[1]
    if _building is None or _building.done():   # one build at a time, shared by prepare and session
        _building = asyncio.create_task(asyncio.to_thread(chat.context_block))
    try:
        data = await asyncio.shield(_building)
    except ResourceExhausted:
        return QUOTA_NOTE
    _briefing = (time.monotonic(), data)
    return data


@router.post("/prepare")
async def prepare():
    """Build the briefing ahead of the call; called when the voice page opens."""
    await _briefing_text()
    return {"ok": True}


def _take_call() -> int | None:
    try:
        return usage.take("voiceCalls")
    except ResourceExhausted:
        return None   # the database is over its free daily quota; still let the call happen


BOOKING_CALL_MINUTES = 15   # Gemini ends an audio session after 15 minutes


class SessionIn(BaseModel):
    mode: str = Field(default="jarvis", pattern=r"^(jarvis|booking)$")


GREET_JARVIS = ("The admin just opened the call. Greet them in English in a few words, calling them Boss "
                "(like \"Hello Boss, how can I help?\"), then wait.")


async def mint(mode: str) -> tuple[str | None, str]:
    """A single-use Gemini Live token for one call, set up for Jarvis or for the booking receptionist.
    -> (websocket url, or None if Gemini refused; the opening line). Shared with the public booking page."""
    s = get_settings()
    now = datetime.now(timezone.utc)
    if mode == "booking":
        company = await booking_tools.company_name()
        voice, language = s.booking_voice, "en-GB"
        instructions = booking_tools.receptionist_instructions(company)
        tools = [{"functionDeclarations": booking_tools.DECLARATIONS + [END_CALL]}]
        greeting = booking_tools.greeting(company)
    else:
        data = await _briefing_text()
        voice, language, tools, greeting = VOICE, "en-US", [TOOL], GREET_JARVIS
        instructions = INSTRUCTIONS.format(facts=presqio.facts(), booking=booking_tools.INSTRUCTIONS,
                                           now=now_local().strftime("%A %d %b, %I:%M %p"), data=data)
    setup = {
        "model": f"models/{MODEL}",
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {"languageCode": language, "voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice}}},
        },
        "systemInstruction": {"parts": [{"text": instructions}]},
        "tools": tools,
        # end your turn after a short pause even with background noise, so Jarvis doesn't keep waiting;
        # 900 ms rather than shorter, so a pause while reading out a phone number or postcode doesn't cut it in half
        "realtimeInputConfig": {"automaticActivityDetection": {
            # quick turn-taking: Sophie replies as soon as the caller stops. A phone number read out in groups
            # may arrive in pieces; the backend joins them (session._phone_piece), so no long wait is needed
            "endOfSpeechSensitivity": "END_SENSITIVITY_HIGH",
            "silenceDurationMs": 800 if mode == "booking" else 900,
            # booking calls: only clear, close speech counts as the caller starting to talk, so a cough, a TV
            # or someone in the background doesn't cut Sophie off mid-sentence (the browser also gates far voices)
            **({"startOfSpeechSensitivity": "START_SENSITIVITY_LOW", "prefixPaddingMs": 200} if mode == "booking" else {})}},
        "inputAudioTranscription": {},
        "outputAudioTranscription": {},
    }
    async with httpx.AsyncClient(timeout=30) as client:
        r = await client.post("https://generativelanguage.googleapis.com/v1beta/auth_tokens",
                              headers={"x-goog-api-key": s.gemini_api_key},
                              json={"uses": 1, "expireTime": _iso(now + timedelta(minutes=30)),
                                    "newSessionExpireTime": _iso(now + timedelta(minutes=2)),
                                    "bidiGenerateContentSetup": setup})
    if r.status_code != 200:
        log.warning("Gemini token refused: %s %s", r.status_code, r.text[:200])
        return None, greeting
    return f"{WS_URL}?access_token={r.json()['name']}", greeting


@router.post("/session")
async def session(body: SessionIn | None = None):
    """A single-use token for one call, valid to start within 2 minutes. mode "booking": the company's
    UK receptionist, who only takes ride bookings (app/booking)."""
    mode = body.mode if body else "jarvis"
    # count the call while the briefing is fetched (usually already prepared). Booking calls are customers
    # ringing the firm: they're not counted or capped (Google's own limits still apply)
    counting = asyncio.create_task(asyncio.to_thread(_take_call)) if mode == "jarvis" else None
    url, greeting = await mint(mode)
    try:
        left = await counting if counting else None
    except usage.LimitReached as e:
        raise HTTPException(429, str(e))   # the unused token simply expires
    if not url:
        raise HTTPException(502, "Couldn't start a voice session with Gemini. Try again in a minute.")
    lim = prefs.ai_limits()
    # a booking call can run to Gemini's own limit on one voice session (15 minutes)
    minutes = BOOKING_CALL_MINUTES if mode == "booking" else lim["minutesPerCall"]
    return {"url": url, "maxSeconds": minutes * 60,
            "callsLeft": left, "callsPerDay": lim["voiceCallsPerDay"], "greeting": greeting, "mode": mode}


class ShowIn(BaseModel):
    topic: str = Field(max_length=40)
    date: str | None = Field(default=None, max_length=20)
    symbol: str | None = Field(default=None, max_length=20)


@router.post("/show")
async def show(body: ShowIn):
    """A visual for the on-screen character to present, and the facts Jarvis talks through."""
    try:
        return await screen.build(body.topic, body.date, body.symbol)
    except Exception:
        log.exception("Couldn't build the on-screen view for %s", body.topic)
        return {"display": None, "result": "I couldn't put that on screen just now."}


class CommandIn(BaseModel):
    command: str = Field(min_length=1, max_length=300)


# commands whose answer can also be shown on screen
SHOWN = {"report": lambda a: ("overview", None, None), "report_telegram": lambda a: ("overview", None, None),
         "lab_status": lambda a: ("trading_lab", None, None), "lab_day": lambda a: ("lab_day", a.get("date"), a.get("symbol"))}


@router.post("/command")
async def command(body: CommandIn):
    """Runs what Jarvis decided to do during the call; the reply is spoken back (and, for some, shown)."""
    action = chat.command(body.command)
    if action:
        name = action["name"]
        if name == "report":   # on a call the report is shown on screen; it goes to Telegram only when asked
            return await show(ShowIn(topic="overview"))
        started, note = await chat.run_action_async(action)
        out = {"result": note or ("Started. I'll message the details on Telegram." if started else "Done.")}
        if name in SHOWN:
            try:
                shown = await screen.build(*SHOWN[name](action))
                out["display"] = shown["display"]
                if name == "report_telegram":
                    out["result"] = shown["result"] + " The full report, with the Trading Lab, is on its way to Telegram."
            except Exception:
                log.exception("Couldn't build the on-screen view for %s", name)
        return out
    try:
        reply, _ = await chat.handle(body.command, channel="voice")
    except usage.LimitReached as e:
        reply = str(e)
    return {"result": reply}
