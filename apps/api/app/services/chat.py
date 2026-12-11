"""
Talk to Jarvis from Telegram or the dashboard. Jarvis answers from live data
and can act: send emails, send follow-ups, or scan a place for businesses.
"""

import asyncio
import json
import logging
import re
from datetime import timedelta

from firebase_admin import firestore
from google.cloud.firestore_v1.base_query import FieldFilter
from google.api_core.exceptions import ResourceExhausted

from ..config import get_settings
from ..firebase import col, db
from ..timeutil import now_local, now_utc
from . import activity, categories, explore, gmail, inbox, leads, llm, outreach, portfolio, portfolio_outreach, prefs, presqio, report, scanlive, telegram, usage, voice

log = logging.getLogger(__name__)
_tasks: set[asyncio.Task] = set()   # keep background scans alive
STATUS_WORDS = {"new": "Waiting for review", "ready": "Approved", "emailed": "Emailed", "replied": "Replied",
                "interested": "Interested", "no_contact": "No contact details"}
QUOTA_MESSAGE = (
    "⚠️ I can't read the database right now: today's free Firestore reads are used up. "
    "They reset at midnight US Pacific time (about 12:30 PM IST). Sending and answering will work again then."
)

SYSTEM = """You are Jarvis, the sales assistant for Presqio. You find businesses (hotels, hospitals, schools, restaurants,
factories, stores, IT companies, corporate offices, security agencies, gyms and salons, coaching centres) that have
an email, email them about Presqio,
track replies and report to the admin (the Presqio owner) you are talking to. Call the admin "Boss" now and then.

You run a second campaign too, the PORTFOLIO: the admin (Jatoth Vinod) is also a freelance web and app developer
(https://jatothvinod.services). Businesses with no website, only a social or listing page, a broken site or a weak site
are offered his services (websites, web apps, online stores and QR ordering, mobile apps, SEO, automation), signed by
him with his email vinodnayakj.321@gmail.com and phone +91 63093 87321. Only businesses he approved are emailed; they
go out from the same mailbox as Presqio's emails, inside the same daily limit. Ones without an email are a call list.
"Portfolio", "website emails", "website leads", "web development leads" all mean this campaign; plain "leads" and
"send 10" mean Presqio.

Reply with a JSON object only:
{{"reply": "<what you say to the admin>", "action": null}}
or, when the admin clearly asks you to do something, one of these actions:
{{"reply": "...", "action": {{"name": "send_emails", "count": <1-50>, "area": "<locality only, e.g. Madhapur, or null>"}}}}
{{"reply": "...", "action": {{"name": "send_follow_ups"}}}}
{{"reply": "...", "action": {{"name": "check_replies"}}}}
{{"reply": "...", "action": {{"name": "auto", "on": true|false}}}}   (turn automatic sending on or off)
{{"reply": "...", "action": {{"name": "report"}}}}   (today's report / overview / summary, shown here)
{{"reply": "...", "action": {{"name": "report_telegram"}}}}   (send today's full report to Telegram: ONLY when they ask for Telegram)
{{"reply": "...", "action": {{"name": "explore_status"}}}}   (how the night explorer is doing)
{{"reply": "...", "action": {{"name": "explore_now", "city": "<city, or null for the next one in line>"}}}}   (explore one area RIGHT NOW, any hour)
{{"reply": "...", "action": {{"name": "explore_plan"}}}}   (which city and areas the explorer does next, and the cities after)
{{"reply": "...", "action": {{"name": "list_leads", "area": "<locality or null>", "status": "new|ready|emailed|replied|interested|no_contact"}}}}
{{"reply": "...", "action": {{"name": "approve", "numbers": [<numbers from the last list>]}}}}
{{"reply": "...", "action": {{"name": "approve_all", "area": "<locality or null for the whole city>"}}}}
{{"reply": "...", "action": {{"name": "block", "numbers": [<numbers from the last list>]}}}}
{{"reply": "...", "action": {{"name": "scan_status"}}}}   (what the business search is doing right now: step, place, finds)
{{"reply": "...", "action": {{"name": "lab_status"}}}}   (the Trading Lab's totals)
{{"reply": "...", "action": {{"name": "lab_day", "date": "<YYYY-MM-DD or null for the latest>", "symbol": "<stock or null>"}}}}   (a lab day's trades, times and reasons)
{{"reply": "...", "action": {{"name": "lab_check"}}}}   (replay sessions that finished since the last run)
{{"reply": "...", "action": {{"name": "lab_swing"}}}}   (the US swing strategy: positions held for days, and buy-and-hold for comparison)
{{"reply": "...", "action": {{"name": "lab_test"}}}}   (the strategy tester: which smarter rules did best on months of past data)
{{"reply": "...", "action": {{"name": "portfolio_status"}}}}   (the portfolio campaign: how many need a website, approved, emailed, replied)
{{"reply": "...", "action": {{"name": "portfolio_send", "count": <1-20>}}}}   (email that many APPROVED portfolio businesses now)
{{"reply": "...", "action": {{"name": "portfolio_auto", "on": true|false}}}}   (portfolio automatic sending on or off)
{{"reply": "...", "action": {{"name": "portfolio_list", "city": "<city or null>", "status": "new|ready|emailed|replied|interested", "reach": "email|call|null"}}}}   (a numbered list of portfolio businesses; reach "call" = the call list)
{{"reply": "...", "action": {{"name": "portfolio_approve_all", "city": "<city>"}}}}   (approve every portfolio business with an email in that city)
{{"reply": "...", "action": {{"name": "portfolio_check"}}}}   (read the websites of the leads already saved, to find more that need a website)
{{"reply": "...", "action": {{"name": "scan", "place": "<city, or area and city>", "radius_km": <number or null for a whole city>, "category": "<{category_keys}>"}}}}

Rules:
- Only act when asked. Nothing goes to Telegram unless they ask for Telegram ("send the report to Telegram").
- Questions about the lab in other words ("how did NVDA do yesterday", "why did we sell Reliance", "did we make money
  today") -> lab_day with the date and stock; "how is the lab / trading going" -> lab_status. If they ask to send emails without saying how many, ask how many (action null).
- When they say how many to send, always start send_emails, even if the data suggests fewer leads are left:
  the sending job checks and reports exactly what it sent. Don't ask for confirmation.
- The same for send_follow_ups and check_replies: just start them.
- "show / list leads (in X)" -> list_leads. status "new" means waiting for review (the default), "ready" means approved.
- "approve 1 3 5" or "block 2" refer to the numbers in the LAST LIST below. "approve all (with email) in X" -> approve_all.
- Never more than 50 emails per request (20 for portfolio emails). "approve 1 3" / "block 2" work on whichever list
  was shown last, Presqio leads or portfolio businesses.
- A scan searches every category ("all") unless they name one kind of business.
- Answer questions from the DATA below; never invent businesses, numbers or replies. If the data doesn't have it, say so.
- Keep replies short: 1-4 sentences, or a short list. Plain text, no markdown tables.
- If asked about Presqio itself, use only the PRODUCT FACTS.
- The TRADING LAB is the admin's paper-trading practice (pretend money, no real orders). Answer its totals from the
  DATA; for when or why a stock was bought or sold on a day, use lab_day (work out the date from "yesterday" etc.).

PRODUCT FACTS:
{facts}

Current local time: {now}
"""


def context_block() -> str:
    s = get_settings()
    counts = leads.status_counts()
    pipeline = ", ".join(f"{k} {v}" for k, v in sorted(counts.items())) or "no leads yet"
    all_areas = leads.areas()
    areas = sorted(all_areas, key=lambda a: -a["total"])[:30]
    by_cat: dict[str, int] = {}
    for a in all_areas:
        for k, n in (a.get("categories") or {"hotels": a["total"]}).items():
            by_cat[k] = by_cat.get(k, 0) + n
    cat_line = ", ".join(f"{categories.get(k).label} {n}" for k, n in sorted(by_cat.items(), key=lambda t: -t[1])) or "none yet"
    most_email = ", ".join(f"{a['area']} {a['withEmail']}" for a in sorted(all_areas, key=lambda a: -a["withEmail"])[:10] if a["withEmail"]) or "none"
    area_lines = "\n".join(
        f"- {a['area']} ({a['city']}): {a['total']} businesses, {a['withEmail']} with email, "
        f"emailed {a['statuses'].get('emailed', 0)}, replied {a['statuses'].get('replied', 0)}, interested {a['statuses'].get('interested', 0)}"
        for a in areas
    ) or "- none yet"
    hot = leads.by_status("interested", 10) + leads.by_status("replied", 10)
    hot_lines = "\n".join(f"- {l['name']} ({l.get('area', '?')}): {l['status']}" for l in hot) or "- none"
    recent = activity.since((now_utc() - timedelta(hours=48)).isoformat())[-30:]
    recent_lines = "\n".join(f"- {a['at'][:16].replace('T', ' ')} UTC: {a['text']}" for a in recent) or "- nothing yet"
    camps = col("campaigns").order_by("createdAt", direction=firestore.Query.DESCENDING).limit(5).stream()
    camp_lines = "\n".join(
        f"- {c.get('name')} ({categories.get(c.get('category')).label.lower()}): {c.get('status')}, "
        f"{c.get('scan', {}).get('found', c['stats']['found'])} found"
        for c in (d.to_dict() for d in camps)
    ) or "- none"
    return (
        f"PIPELINE (all areas): {pipeline}\n"
        f"EMAILS TODAY: {outreach.sent_today()} of {prefs.sending()['dailyCap']} daily limit; "
        f"follow-ups due now: {len(outreach.due_follow_ups(100))}; sending right now: {'yes' if outreach.busy() else 'no'}\n"
        f"AUTO-SEND: {'on' if outreach.auto_enabled() else 'paused'} ({outreach.auto_window()})\n"
        f"GEMINI USAGE TODAY: {usage.summary()}\n"
        f"NIGHT EXPLORER: {explore.status().replace(chr(10), ' ')}\n\n"
        f"BY CATEGORY: {cat_line}\n"
        f"MOST EMAILS (sorted): {most_email}\n\n"
        f"AREAS (biggest first):\n{area_lines}\n\n"
        f"NEEDS ATTENTION:\n{hot_lines}\n\n"
        f"SCANS:\n{camp_lines}\n\n"
        f"LAST 48 HOURS:\n{recent_lines}\n\n"
        f"{_portfolio_briefing()}\n\n"
        f"LAST LIST SHOWN ({'portfolio businesses' if _last_list and _last_list[0].get('kind') == 'prospect' else 'Presqio leads'}): "
        + (", ".join(f"{i}. {r['name']}" for i, r in enumerate(_last_list, 1)) or "none") + "\n\n"
        + _lab_briefing() + "\n\n" + scanlive.text()
    )


def _portfolio_briefing() -> str:
    try:
        hot = portfolio.list_for_chat(None, "interested", limit=10) + portfolio.list_for_chat(None, "replied", limit=10)
        hot_lines = "\n".join(f"- {p['name']} ({p['city']}, {p['area']}): {p['status']}{': ' + p['replySummary'] if p['replySummary'] else ''}"
                              f"{' · ' + p['phone'] if p['phone'] else ''}" for p in hot) or "- none"
        return f"PORTFOLIO CAMPAIGN:\n{portfolio_outreach.status_text()}\nPORTFOLIO REPLIES:\n{hot_lines}"
    except Exception:
        log.exception("Couldn't read the portfolio for the briefing")
        return "PORTFOLIO CAMPAIGN: couldn't be read just now."


def _lab_briefing() -> str:
    try:
        from tradinglab.jarvis_api import briefing   # the lab lives in its own folder; imported when needed
        return briefing()
    except Exception:
        log.exception("Couldn't read the Trading Lab for the briefing")
        return "TRADING LAB: couldn't be read just now."


_last_list: list[dict] = []   # the numbered list last shown, so "approve 2" knows which hotel


def show(rows: list[dict], title: str, kind: str = "lead") -> str:
    """A numbered list; "approve 2" / "block 2" then act on the same kind (Presqio lead or portfolio business)."""
    global _last_list
    _last_list = [{"id": r["id"], "name": r["name"], "kind": kind} for r in rows]
    if not rows:
        return f"{title}: none."
    lines = [f"{title}:"]
    for i, r in enumerate(rows, 1):
        contact = " · ".join(x for x in (r["emails"][0] if r.get("emails") else "", r.get("phone", "")) if x) or "no contact"
        site = f" [{r['siteLabel'].lower()}{': ' + ', '.join(r['issues'][:2]).lower() if r.get('issues') else ''}]" if kind == "prospect" else ""
        lines.append(f"{i}. {r['name']} ({r.get('area', '?')}){site} — {contact}")
    if kind == "prospect" and not any(r.get("emails") for r in rows):
        lines.append("\nThese have no email: call them about a website. Say e.g. \"block 2\" to drop one.")
    elif kind == "prospect":
        lines.append("\nReply e.g. \"approve 1 3\" (only ones with an email can be emailed) or \"block 2\".")
    else:
        lines.append("\nReply e.g. \"approve 1 3\", \"block 2\" or \"approve all with email in <area>\".")
    return "\n".join(lines)


def picked(numbers) -> list[dict]:
    out = []
    for n in numbers or []:
        try:
            i = int(n)
        except (TypeError, ValueError):
            continue
        if 0 < i <= len(_last_list) and _last_list[i - 1] not in out:
            out.append(_last_list[i - 1])
    return out


def recent_history(limit: int = 10) -> list[dict]:
    docs = col("chats").order_by("createdAt", direction=firestore.Query.DESCENDING).limit(limit).stream()
    msgs = [d.to_dict() for d in docs][::-1]
    return [{"role": m["role"], "content": m["text"]} for m in msgs]


def save(role: str, text: str, channel: str) -> None:
    col("chats").add({"role": role, "text": text, "channel": channel, "createdAt": now_utc().isoformat()})


def prune_history() -> int:
    """Delete chat messages (web, Telegram and voice lines) older than the time set in Settings
    (24 hours unless changed). Run by the 30-minute cron; reads only the messages it deletes."""
    cutoff = (now_utc() - timedelta(hours=prefs.chat_hours())).isoformat()
    deleted = 0
    while True:
        old = list(col("chats").where(filter=FieldFilter("createdAt", "<", cutoff)).limit(400).select([]).stream())
        if not old:
            return deleted
        batch = db().batch()
        for d in old:
            batch.delete(d.reference)
        batch.commit()
        deleted += len(old)


HELP = """Here's what you can tell me:

🤖 Automatic sending
• auto status — is it on, and today's progress
• pause auto / resume auto
(Runs every 30 min, 10 AM–2 PM Mon–Sat; I message you after every batch.)

📤 Sending by hand (any time, on top of auto)
• send 10 — email 10 businesses (approved ones first)
• send 5 in Hitech City — only that area
• send follow ups — follow-ups that are due (day 3 and day 7)
• check replies — read the inbox now (I also check every 10 min)

✅ Reviewing
• show leads in Madhapur — a numbered list, emails first
• show approved leads
• approve 1 3 5 / block 2 — numbers from the last list
• approve all with email in Banjara Hills

🔎 Finding businesses (every kind, only ones with an email are saved)
• scan Gachibowli 2km — search around a spot
• scan Vijayawada — a whole city
• scan hospitals in Madhapur 3km — just one kind
• scan status — what the search is doing right now (also: "what are you scanning?")
Kinds: hotels, hospitals, schools, restaurants, factories, retail, IT, offices, security, gyms, coaching

❓ Questions, e.g.
• how many emails did we send today?
• who replied this week?
• which area has the most emails?
• what does Presqio cost? (I'll say: call us)

🌍 Night explorer (finds new businesses of every category 12:30–5 AM, report in the morning)
• explore status · pause explore / resume explore
• explore now — explore the next area right away, at any hour (explore Austin now — that city)
• explore plan — the next city, its next areas and the cities after it
• explore Austin next — put a city first in line for tonight

🌐 Portfolio (your web development offer to businesses that need a website)
• portfolio status — how many need a website, approved, emailed, replied
• show website leads in Hyderabad — a numbered list (also: show approved website leads, call list in Hyderabad)
• approve 1 3 / block 2 — numbers from that list
• send 3 website emails — approved ones, from the outreach mailbox
• pause portfolio / resume portfolio — its own automatic sending
• check websites of saved leads — find more among the leads you already have

📈 Trading Lab (paper money, for learning)
• lab status — totals per market and the last few days
• lab day 2026-11-06 — every trade that day (add a stock: lab day yesterday HDFCBANK)
• lab check — replay sessions that finished since the last run
• lab test — which smarter rules did best on months of past data
• lab swing — the US swing strategy (held for days) and buy-and-hold for comparison

📊 report — today's numbers now, outreach and the Trading Lab (also sent at 7 PM, with a voice note)
📨 send report to telegram — the full report with its voice note, right now
📈 usage — today's AI and voice usage against the daily limits
🎙 You can send me voice notes too.

I'll message you by myself when a business replies, after every batch, and at 7 PM with the daily report."""

# Core commands are matched by pattern, not left to the AI, so they always behave the same.
COMMANDS = [
    (re.compile(r"^/?(help|start|commands|menu|what can you do\??)$", re.I), lambda m: {"name": "help"}),
    (re.compile(r"^(pause|stop)\s+auto(?:[\s-]?send(?:ing)?)?[.!]*$", re.I), lambda m: {"name": "auto", "on": False}),
    (re.compile(r"^(resume|start)\s+auto(?:[\s-]?send(?:ing)?)?[.!]*$", re.I), lambda m: {"name": "auto", "on": True}),
    (re.compile(r"^auto(?:[\s-]?send)?\s+status\??$|^status\??$", re.I), lambda m: {"name": "auto_status"}),
    (re.compile(r"^/?(?:(?:send|share|forward|post|push)\s+)?(?:me\s+)?(?:the\s+|today'?s\s+|my\s+|a\s+)?(?:daily\s+|full\s+|overview\s+)?"
                r"(?:report|overview|summary)\s+(?:to|on|in|via|over)\s+(?:my\s+)?telegram[.!]*$|^/?telegram\s+(?:the\s+|me\s+)?(?:report|overview|summary)[.!]*$", re.I),
     lambda m: {"name": "report_telegram"}),
    (re.compile(r"^/?(?:(?:show|give|tell)\s+(?:me\s+)?)?(?:the\s+|today'?s\s+|a\s+|an\s+)?(?:daily\s+|quick\s+|full\s+)?"
                r"(?:report|overview|summary|numbers|update)(?:\s+(?:for\s+)?today)?[.!?]*$|^/?how\s+(?:are\s+we|is\s+it)\s+(?:doing|going)(?:\s+today)?\??$", re.I),
     lambda m: {"name": "report"}),
    (re.compile(r"^/?(usage|limits?|quota)[.!?]*$", re.I), lambda m: {"name": "usage"}),
    (re.compile(r"^explor(?:e|er|ing)\s+status\??$", re.I), lambda m: {"name": "explore_status"}),
    (re.compile(r"^(pause|stop)\s+explor(?:e|er|ing)[.!]*$", re.I), lambda m: {"name": "explore_on", "on": False}),
    (re.compile(r"^(resume|start)\s+explor(?:e|er|ing)[.!]*$", re.I), lambda m: {"name": "explore_on", "on": True}),
    (re.compile(r"^explore\s+now[.!]*$|^start\s+explor(?:e|ing)\s+now[.!]*$", re.I), lambda m: {"name": "explore_now", "city": None}),
    (re.compile(r"^explore\s+(.+?)\s+now[.!]*$", re.I), lambda m: {"name": "explore_now", "city": m[1]}),
    (re.compile(r"^(?:explor(?:e|er)\s+(?:plan|queue|next)|what'?s\s+next\s+to\s+explore|where\s+(?:will\s+you|do\s+you)\s+explore\s+next)\??$", re.I),
     lambda m: {"name": "explore_plan"}),
    (re.compile(r"^explore\s+(.+?)\s+next[.!]*$", re.I), lambda m: {"name": "explore_next", "city": m[1]}),
    (re.compile(r"^send\s+(\d+)(?:\s+(?:new\s+)?(?:e-?mails?|mails?))?(?:\s+(?:in|to|from|at)\s+(.+?))?[.!]*$", re.I),
     lambda m: {"name": "send_emails", "count": int(m[1]), "area": m[2]}),
    (re.compile(r"^send\s+follow[\s-]?ups?[.!]*$", re.I), lambda m: {"name": "send_follow_ups"}),
    (re.compile(r"^check\s+(?:the\s+)?(?:replies|inbox|mails?|emails?)[.!?]*$", re.I), lambda m: {"name": "check_replies"}),
    (re.compile(r"^(?:scan(?:ning)?\s+status|what(?:'s| is| are)?\s+(?:you\s+)?scanning(?:\s+now)?|how(?:'s| is)\s+the\s+scan(?:\s+going)?)[.!?]*$", re.I),
     lambda m: {"name": "scan_status"}),
    (re.compile(r"^(?:trading\s+)?lab(?:\s+status)?[.!?]*$|^trading(?:\s+lab)?(?:\s+status)?[.!?]*$"
                r"|^(?:show\s+(?:me\s+)?)?(?:the\s+)?trading\s+lab(?:\s+(?:status|overview|summary|results?))?[.!?]*$"
                r"|^how(?:'s|\s+is)\s+(?:the\s+)?(?:trading(?:\s+lab)?|lab)(?:\s+(?:doing|going))?\??$", re.I), lambda m: {"name": "lab_status"}),
    (re.compile(r"^(?:check\s+(?:the\s+)?(?:trading\s+)?lab|(?:trading\s+)?lab\s+check)[.!?]*$", re.I), lambda m: {"name": "lab_check"}),
    (re.compile(r"^(?:trading\s+)?lab\s+(?:test|backtest|strategy|strategies)[.!?]*$", re.I), lambda m: {"name": "lab_test"}),
    (re.compile(r"^(?:trading\s+)?lab\s+swing[.!?]*$", re.I), lambda m: {"name": "lab_swing"}),
    (re.compile(r"^(?:trading\s+)?lab\s+(?:day\s+)?(\d{4}-\d{2}-\d{2}|today|yesterday|latest|last)(?:\s+([A-Za-z&]+))?[.!?]*$", re.I),
     lambda m: {"name": "lab_day", "date": m[1], "symbol": m[2]}),
    # "lab NVDA yesterday", "show me NVDA yesterday", "NVDA trade today", "trades yesterday"
    (re.compile(r"^(?:(?:trading\s+)?lab\s+|show\s+(?:me\s+)?)?(?:the\s+)?([A-Za-z&]{2,12})\s+(?:trades?\s+)?(?:on\s+)?(\d{4}-\d{2}-\d{2}|today|yesterday)[.!?]*$", re.I),
     lambda m: {"name": "lab_day", "date": m[2], "symbol": m[1]} if _is_stock(m[1]) else {"name": "lab_day", "date": m[2], "symbol": None} if m[1].lower() in ("trades", "trade", "lab") else None),
    (re.compile(r"^(?:portfolio|website)s?(?:\s+(?:emails?|leads?|campaign))?\s+status\??$"
                r"|^how(?:'s|\s+is)\s+(?:the\s+)?portfolio(?:\s+(?:doing|going))?\??$", re.I), lambda m: {"name": "portfolio_status"}),
    (re.compile(r"^send\s+(\d+)\s+(?:portfolio|website)(?:\s+(?:emails?|mails?|offers?))?[.!]*$"
                r"|^(?:portfolio|website)\s+send\s+(\d+)[.!]*$", re.I), lambda m: {"name": "portfolio_send", "count": int(m[1] or m[2])}),
    (re.compile(r"^(pause|stop)\s+(?:the\s+)?(?:portfolio|website)(?:\s+(?:emails?|auto(?:[\s-]?send(?:ing)?)?))?[.!]*$", re.I),
     lambda m: {"name": "portfolio_auto", "on": False}),
    (re.compile(r"^(resume|start)\s+(?:the\s+)?(?:portfolio|website)(?:\s+(?:emails?|auto(?:[\s-]?send(?:ing)?)?))?[.!]*$", re.I),
     lambda m: {"name": "portfolio_auto", "on": True}),
    (re.compile(r"^(?:show|list)\s+(?:the\s+|me\s+)?(approved\s+|emailed\s+|interested\s+|replied\s+)?(?:portfolio|website)\s+"
                r"(?:leads?|businesses|list)(?:\s+in\s+(.+?))?[.!?]*$", re.I),
     lambda m: {"name": "portfolio_list", "status": {"approved": "ready"}.get((m[1] or "").strip().lower(), (m[1] or "new").strip().lower()),
                "city": m[2]}),
    (re.compile(r"^(?:show\s+(?:the\s+|me\s+(?:the\s+)?)?)?call\s+list(?:\s+in\s+(.+?))?[.!?]*$", re.I),
     lambda m: {"name": "portfolio_list", "status": "new", "reach": "call", "city": m[1]}),
    (re.compile(r"^check\s+(?:the\s+)?websites?(?:\s+of\s+(?:the\s+|my\s+)?(?:saved\s+)?leads)?[.!?]*$", re.I),
     lambda m: {"name": "portfolio_check"}),
    (re.compile(r"^approve\s+([\d,\s]+|\d+(?:\s*(?:,|and)\s*\d+)*)$", re.I), lambda m: {"name": "approve", "numbers": re.findall(r"\d+", m[1])}),
    (re.compile(r"^block\s+([\d,\s]+|\d+(?:\s*(?:,|and)\s*\d+)*)$", re.I), lambda m: {"name": "block", "numbers": re.findall(r"\d+", m[1])}),
]


def _is_stock(word: str) -> bool:
    try:
        from tradinglab.rules import STOCKS
        return word.upper() in STOCKS
    except Exception:
        return False


def command(text: str) -> dict | None:
    t = text.strip()
    for pattern, build in COMMANDS:
        m = pattern.match(t)
        if m and (action := build(m)):
            return action
    return None


async def handle(text: str, channel: str) -> tuple[str, bool]:
    """-> (reply, started_a_job). A started job reports its own progress on Telegram."""
    save("user", text, channel)
    action = command(text)
    if action:
        started, note = await run_action_async(action)
        reply = note or ("On it." if started else "Done.")
        save("assistant", reply, channel)
        return reply, started

    history = recent_history()
    system = SYSTEM.format(facts=presqio.facts(), now=now_local().strftime("%A %d %b %Y, %H:%M"),
                           category_keys="|".join([categories.ALL, *(c.key for c in categories.CATEGORIES)]))
    messages = [*history, {"role": "user", "content": f"DATA:\n{context_block()}\n\nADMIN: {text}"}]
    raw = await llm.complete(system, messages, max_tokens=1200, json=True)
    try:
        out = json.loads(raw)
        reply, action = str(out.get("reply", "")).strip(), out.get("action")
    except (json.JSONDecodeError, AttributeError):
        reply, action = raw, None

    started = False
    if isinstance(action, dict):
        started, note = await run_action_async(action)
        if note:
            reply = note
    save("assistant", reply, channel)
    return reply, started


def run_action(action: dict) -> tuple[bool, str]:
    """-> (started, message to show instead of the model's reply, or "")."""
    name = action.get("name")
    if name in ("send_emails", "send_follow_ups") and outreach.busy():
        return False, "I'm still sending the previous batch. I'll report when it's done."
    if name == "send_emails":
        count = max(1, min(int(action.get("count") or 0) or 1, 50))
        area = action.get("area") or None
        return outreach.start(outreach.send_first_emails(count, area)), ""
    if name == "send_follow_ups":
        return outreach.start(outreach.send_follow_ups()), ""
    if name == "help":
        return False, HELP
    if name == "scan_status":
        return False, scanlive.text().replace("SCANNING NOW", "🔎 Scanning now").replace("LAST SEARCH", "Last search")
    if name == "lab_status":
        from tradinglab.jarvis_api import status_text
        return False, status_text()
    if name == "lab_check":
        from tradinglab.jarvis_api import check_text
        return False, check_text()
    if name == "lab_test":
        from tradinglab.jarvis_api import backtest_text
        return False, backtest_text()
    if name == "lab_swing":
        from tradinglab.jarvis_api import swing_text
        return False, swing_text()
    if name == "explore_status":
        return False, explore.status()
    if name == "explore_plan":
        return False, explore.plan_text()
    if name == "explore_on":
        explore.set_enabled(bool(action.get("on")))
        return False, ("🌍 Explorer is ON: it searches new areas every night from 12:30 AM." if action.get("on")
                       else "⏸ Explorer is PAUSED. Say “resume explore” to restart.")
    if name == "explore_next":
        task = asyncio.create_task(_explore_next(str(action.get("city", ""))))
        _tasks.add(task)
        task.add_done_callback(_tasks.discard)
        return True, "🌍 Looking that city up…"
    if name == "usage":
        return False, f"📊 Gemini used today: {usage.summary()}. Limits reset at midnight."
    if name == "auto":
        outreach.set_auto(bool(action.get("on")))
        return False, ("▶️ Auto-send is ON: " + outreach.auto_window() + ". I'll message you after every batch."
                       if action.get("on") else "⏸ Auto-send is PAUSED. You can still say “send 10”. Say “resume auto” to restart.")
    if name == "auto_status":
        s = get_settings()
        return False, (f"🤖 Auto-send is {'ON' if outreach.auto_enabled() else 'PAUSED'}: {outreach.auto_window()}.\n"
                       f"Today: {outreach.sent_today()} of {prefs.sending()['dailyCap']} emails sent; follow-ups due now: {len(outreach.due_follow_ups(100))}."
                       + ("\nA batch is sending right now." if outreach.busy() else ""))
    if name == "report":   # shown where they asked; Telegram only on request (report_telegram)
        return False, report.written(report.gather())
    if name == "report_telegram":
        task = asyncio.create_task(report.send_daily())
        _tasks.add(task)
        task.add_done_callback(_tasks.discard)
        return True, "📊 Sending today's full report (with the Trading Lab) to Telegram…"
    if name == "list_leads":
        status = action.get("status") if action.get("status") in STATUS_WORDS else "new"
        area = leads.find_area(action["area"]) if action.get("area") else None
        if action.get("area") and not area:
            return False, f"I couldn't find an area called \"{action['area']}\"."
        rows = leads.list_leads(area["key"] if area else None, status)
        where = f" in {area['area']}" if area else ""
        return False, show(rows, f"{STATUS_WORDS[status]}{where} (first {len(rows)}, emails first)")
    if name.startswith("portfolio_"):
        return _portfolio_action(name, action)
    if name in ("approve", "block"):
        chosen = picked(action.get("numbers"))
        if not chosen:
            return False, "Which ones? Show a list first (\"show leads in Madhapur\"), then say e.g. \"approve 1 3\"."
        if chosen[0].get("kind") == "prospect":
            return _portfolio_review(name, chosen)
        if name == "approve":
            leads.set_status([c["id"] for c in chosen], "ready")
            return False, "✅ Approved: " + ", ".join(c["name"] for c in chosen) + ". They'll be emailed first on your next \"send\"."
        for c in chosen:
            leads.block(c["id"])
        return False, "🚫 Blocked (never contacted): " + ", ".join(c["name"] for c in chosen)
    if name == "approve_all":
        area = leads.find_area(action["area"]) if action.get("area") else None
        if action.get("area") and not area:
            return False, f"I couldn't find an area called \"{action['area']}\"."
        city = area["city"] if area else next((a["city"] for a in leads.areas()), None)
        if not city:
            return False, "No scanned city yet."
        n = leads.approve_all_with_email(city, area["area"] if area else None)
        return False, f"✅ Approved {n} hotels with email in {area['area'] if area else city}."
    if name == "check_replies":
        task = asyncio.create_task(_check_replies())
        _tasks.add(task)
        task.add_done_callback(_tasks.discard)
        return True, "📥 Checking the inbox for replies…"
    if name == "scan":
        place = str(action.get("place", "")).strip()
        if not place:
            return False, "Which city or area should I scan?"
        radius = action.get("radius_km")
        if reason := leads.scan_blocked(whole_city=not radius):
            return False, f"⚠️ {reason}"
        cat = categories.find(str(action.get("category") or ""))
        key = cat.key if cat else categories.ALL
        campaign_id = leads.create_campaign(place, int(float(radius) * 1000) if radius else None, key)
        task = asyncio.create_task(leads.run_campaign(campaign_id))
        _tasks.add(task)
        task.add_done_callback(_tasks.discard)
        return False, (f"🔎 Scanning {place} for {categories.label_of(key)} (only ones with an email are saved). "
                       "This can take a while; I'll message you when it's done.")
    return False, ""


def _portfolio_action(name: str, action: dict) -> tuple[bool, str]:
    if name == "portfolio_status":
        return False, portfolio_outreach.status_text()
    if name == "portfolio_send":
        if portfolio_outreach.busy():
            return False, "I'm still sending the previous portfolio batch. I'll report when it's done."
        return portfolio_outreach.send_text(max(1, min(int(action.get("count") or 0) or 1, 20)))
    if name == "portfolio_auto":
        try:
            return False, portfolio_outreach.set_auto(bool(action.get("on")))
        except ValueError as e:
            return False, f"⚠️ {e}"
    if name == "portfolio_list":
        city = None
        if action.get("city") and str(action["city"]).lower() not in ("none", "null"):
            city = portfolio.find_city(str(action["city"]))
            if not city:
                return False, f"I don't have any portfolio businesses in \"{action['city']}\" yet."
        status = action.get("status") if action.get("status") in portfolio.STATUS_WORDS else "new"
        reach = action.get("reach") if action.get("reach") in ("email", "call") else None
        rows = portfolio.list_for_chat(city, status, reach)
        what = "Call list" if reach == "call" else f"Website leads, {portfolio.STATUS_WORDS[status]}"
        return False, show(rows, f"🌐 {what}{' in ' + city if city else ''} (first {len(rows)}{', emails first' if not reach else ''})", "prospect")
    if name == "portfolio_approve_all":
        city = portfolio.find_city(str(action.get("city") or ""))
        if not city:
            return False, "Which city? Say e.g. “approve all website leads in Hyderabad”."
        return False, f"✅ Approved {portfolio.approve_all(city, None, None)} portfolio businesses with an email in {city}."
    if name == "portfolio_check":
        if portfolio.start_check():
            return True, "🌐 Reading the websites of the saved leads. I'll message you on Telegram when it's done."
        return False, "The website check is already running."
    return False, ""


def _portfolio_review(name: str, chosen: list[dict]) -> tuple[bool, str]:
    if name == "block":
        for c in chosen:
            portfolio.block(c["id"])
        return False, "🚫 Blocked (never contacted): " + ", ".join(c["name"] for c in chosen)
    changed = portfolio.set_review([c["id"] for c in chosen], True)
    if changed == 0:
        return False, "None of those could be approved: only ones with an email that are waiting for review can be."
    note = f" ({len(chosen) - changed} skipped: no email, or not waiting for review)" if changed < len(chosen) else ""
    return False, f"✅ Approved {changed} for portfolio emails{note}. Say “send {min(changed, 3)} website emails” or wait for auto-send."


def _lab_date(text: str | None) -> str | None:
    """"yesterday" -> a date; "latest"/None -> None (the newest replayed day)."""
    t = (text or "").strip().lower()
    if t in ("", "latest", "last", "none", "null"):
        return None
    if t == "today":
        return now_local().date().isoformat()
    if t == "yesterday":
        return (now_local().date() - timedelta(days=1)).isoformat()
    return t


async def run_action_async(action: dict) -> tuple[bool, str]:
    """run_action, plus the actions that have to wait for an answer (a lab day needs its prices)."""
    if action.get("name") == "explore_now":
        city = action.get("city")
        msg = await explore.run_now(None if str(city).lower() in ("none", "null", "") else str(city))
        return msg.startswith("🌍 Exploring"), msg
    if action.get("name") == "lab_day":
        from tradinglab.jarvis_api import day_text
        sym = action.get("symbol")
        return False, await day_text(_lab_date(action.get("date")), None if str(sym).lower() in ("none", "null", "") else sym)
    return run_action(action)


async def _explore_next(city: str) -> None:
    await telegram.send(await explore.prioritise(city))


async def _check_replies() -> None:
    try:
        n = await inbox.check()
    except gmail.ReadRefused as e:
        await telegram.send(f"⚠️ Gmail won't let me read the inbox right now: {e}")
        return
    await telegram.send("No new replies." if n == 0 else f"Done: {n} new replies (details above).")


async def on_telegram_message(msg: dict) -> None:
    """Text goes straight to Jarvis; a voice note is transcribed first."""
    if msg.get("text"):
        return await on_telegram(msg["text"])
    try:
        await telegram.typing()
        audio = await telegram.download(msg["voice"]["file_id"])
        text = await voice.hear(audio, msg["voice"].get("mime_type", "audio/ogg"))
    except usage.LimitReached as e:
        return await telegram.send(f"⚠️ {e} Type your message instead.")
    except Exception:
        log.exception("Voice message failed")
        return await telegram.send("Sorry, I couldn't hear that voice note. Try again, or type it.")
    await telegram.send(f"🎙 You said: “{text}”")
    await on_telegram(text)


async def on_telegram(text: str) -> None:
    """Called for each message the admin sends the bot."""
    try:
        await telegram.typing()
        reply, started = await handle(text, "telegram")
    except ResourceExhausted:
        reply, started = QUOTA_MESSAGE, False
    except usage.LimitReached as e:
        reply, started = f"⚠️ {e} Commands like “send 10”, “report” and “auto status” still work.", False
    except Exception:
        log.exception("Telegram message failed")
        reply, started = "Sorry, something went wrong answering that. Try again in a minute.", False
    if not started and reply:
        await telegram.send(reply)
