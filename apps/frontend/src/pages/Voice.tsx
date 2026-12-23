import { lazy, Suspense, useEffect, useRef, useState } from "react";
import Orb from "../components/Orb";
import BookingBoard from "../booking/BookingBoard";
import Presentation from "../components/Presentation";
import type { AvatarFocus } from "../components/Avatar";
import Icon from "../components/Icon";
import type { CallState, Task } from "../lib/voice";
import { clockOf, useCall } from "../lib/call";
import { prepareVoice, voiceShow, warmUp, type VoiceMode } from "../lib/api";
import type { Display } from "../lib/display";

// three.js is only downloaded when someone switches to the avatar
const Avatar = lazy(() => import("../components/Avatar"));

type Look = "orb" | "avatar";
const LOOK_KEY = "jarvis.voice.look";
const MODE_KEY = "jarvis.voice.mode";
const COMPANY = "ST MICHAELS CAR HIRE";
const savedMode = (): VoiceMode => {
  try { return localStorage.getItem(MODE_KEY) === "booking" ? "booking" : "jarvis"; } catch { return "jarvis"; }
};
const savedLook = (): Look => {
  try { return localStorage.getItem(LOOK_KEY) === "avatar" ? "avatar" : "orb"; } catch { return "orb"; }
};
const PRESENT_MS = 15000;   // how long a command's result card stays up
const BOARD_MS = 45000;     // a visual (overview, Trading Lab) stays longer, and while Jarvis talks it through

const STATUS: Record<CallState | "idle", string> = {
  idle: "",   // the button below already says it
  connecting: "Connecting…",
  listening: "Listening",
  thinking: "Working on it",
  speaking: "Jarvis is speaking",
  ended: "Call ended",
  error: "Call failed",
};

export default function Voice() {
  // the call itself lives in CallProvider, so leaving this page doesn't hang up
  const { state, live, you, jarvis, error, muted, seconds, allowance, begin, end, toggleMute, levels, tasks, booking: bookingView } = useCall();
  const [look, setLook] = useState<Look>(savedLook);
  const pick = (l: Look) => {
    setLook(l);
    try { localStorage.setItem(LOOK_KEY, l); } catch { /* private mode: just not remembered */ }
  };
  // booking mode: the firm's receptionist takes ride bookings; no sales numbers on the walls
  const [mode, setMode] = useState<VoiceMode>(savedMode);
  const booking = mode === "booking";
  // bookings always use the orb; Jarvis keeps whichever look was picked
  const shown = booking ? "orb" : look;
  const setVoiceMode = (m: VoiceMode) => {
    setMode(m);
    try { localStorage.setItem(MODE_KEY, m); } catch { /* not remembered */ }
  };
  const toggleBooking = () => setVoiceMode(booking ? "jarvis" : "booking");
  // ORB / AVATAR are Jarvis's looks: picking one leaves booking mode
  const pickJarvis = (l: Look) => { pick(l); if (booking) setVoiceMode("jarvis"); };

  // the newest command: "work" while it runs, "present" for a while after its result arrives
  const task = tasks[0];
  const [shownUntil, setShownUntil] = useState(0);
  const [, tick] = useState(0);
  const [dismissed, setDismissed] = useState("");
  useEffect(() => {
    if (!task?.result) return;
    const ms = task.display ? BOARD_MS : PRESENT_MS;
    setShownUntil(Date.now() + ms);
    const id = setTimeout(() => tick((n) => n + 1), ms + 50);
    return () => clearTimeout(id);
  }, [task?.id, task?.result]);
  const showing = !!task?.result && task.id !== dismissed && (Date.now() < shownUntil || (!!task.display && state === "speaking"));
  const stageRef = useRef<HTMLDivElement>(null);
  const cardRef = useRef<HTMLDivElement>(null);
  const focus: AvatarFocus = !task ? null : !task.result ? "work" : showing ? "present" : null;

  // what the card shows; kept for a moment after it's done so it can fade out
  const cardOn = !!(focus && task && (shown === "avatar" || focus === "present"));
  const [card, setCard] = useState<{ task: Task; focus: "work" | "present" } | null>(null);
  const [leaving, setLeaving] = useState(false);
  useEffect(() => {
    if (cardOn && task && focus) {
      setCard({ task, focus });
      setLeaving(false);
      return;
    }
    setLeaving(true);
    const id = setTimeout(() => { setCard(null); setLeaving(false); }, 450);
    return () => clearTimeout(id);
  }, [cardOn, task, focus]);

  // today's numbers for the avatar's room (its wall panels and ticker), refreshed every few minutes
  const [wall, setWall] = useState<Display | null>(null);
  useEffect(() => {
    if (look !== "avatar" || booking) return;
    const load = () => voiceShow("overview").then((r) => setWall(r.display)).catch(() => undefined);
    void load();
    const id = setInterval(load, 5 * 60 * 1000);
    return () => clearInterval(id);
  }, [look, booking]);

  useEffect(() => {
    warmUp(); // wake the server while you read the page
    if (!live) void prepareVoice(); // and have Jarvis's briefing ready before you tap
  }, []);

  const clock = clockOf(seconds);

  return (
    <div className={`voice-page state-${state} look-${look} mode-${mode}`}>
      <div className="hud hud-top">
        <span className="hud-title">{booking ? "BOOKINGS" : "J.A.R.V.I.S"}</span>
        <span className="hud-sub">{booking ? `${COMPANY} · RECEPTION` : "PRESQIO · SALES ASSISTANT"}</span>
        <span className="hud-toggle hud-mode" role="group" aria-label="Who answers">
          <button type="button" aria-pressed={booking} disabled={live} onClick={toggleBooking}
            title={live ? "End the call to switch" : booking ? "Back to Jarvis" : "Take ride bookings"}>BOOKING</button>
        </span>
        <span className="hud-toggle" role="group" aria-label="How Jarvis looks">
          <button type="button" aria-pressed={!booking && look === "orb"} disabled={live && booking}
            onClick={() => pickJarvis("orb")}>ORB</button>
          <button type="button" aria-pressed={!booking && look === "avatar"} disabled={live && booking}
            onClick={() => pickJarvis("avatar")}>AVATAR</button>
        </span>
        <span className="hud-right">
          {live && <span className="rec" aria-hidden="true" />}
          {live ? (allowance ? `${clock} / ${String(Math.floor(allowance.maxSeconds / 60)).padStart(2, "0")}:00` : clock) : "STANDBY"}
        </span>
      </div>
      <span className="hud-corner tl" aria-hidden="true" />
      <span className="hud-corner tr" aria-hidden="true" />
      <span className="hud-corner bl" aria-hidden="true" />
      <span className="hud-corner br" aria-hidden="true" />
      <span className="hud-rail left" aria-hidden="true" />
      <span className="hud-rail right" aria-hidden="true" />


      {shown === "avatar" && (
        <Suspense fallback={null}>
          <Avatar state={state} levels={levels} focus={focus} onFail={() => pick("orb")}
            frame={stageRef} card={cardRef} wall={booking ? null : wall}
            banner={booking ? `${COMPANY}  ·  BOOKINGS  ·  24 HOURS  ·  ONLINE` : null} />
        </Suspense>
      )}
      {/* the character holds this card up; with the orb it floats at the top instead. It fades out rather than vanishing. */}
      {card && (
        <div ref={cardRef} className={`char-card ${card.focus} ${card.focus === "present" && card.task.display ? "board" : ""} ${shown === "orb" ? "floating" : ""} ${leaving ? "leaving" : ""}`} aria-live="polite">
          <div className="char-card-head">
            {card.focus === "work" ? "EXTRACTING" : card.task.display ? "ON SCREEN" : "RESULT"}
            {card.focus === "present" && (
              <button type="button" className="char-card-close" onClick={() => setDismissed(card.task.id)} aria-label="Close">×</button>
            )}
          </div>
          {card.focus === "work" ? (
            <>
              <div className="char-card-cmd">{card.task.command}</div>
              <div className="char-card-scan" aria-hidden="true" />
            </>
          ) : card.task.display ? (
            <Presentation display={card.task.display} />
          ) : (
            <>
              <div className="char-card-cmd">{card.task.command}</div>
              <div className="char-card-body">{card.task.result}</div>
            </>
          )}
        </div>
      )}

      {booking && <BookingBoard view={bookingView} />}

      {/* the orb, or the empty box the 3D character stands in */}
      <div ref={stageRef} className="orb-wrap">
        {shown === "orb" && <Orb state={state} levels={levels} />}
      </div>

      <div className="voice-status" aria-live="polite">{STATUS[state]}</div>

      <div className="captions" aria-live="polite">
        {you && <p className="cap-you"><span>YOU</span>{you}</p>}
        {jarvis && <p className="cap-jarvis"><span>{booking ? "SOPHIE" : "JARVIS"}</span>{jarvis}</p>}
        {!you && !jarvis && !live && !error && (
          <p className="cap-hint">{booking
            ? "Call as a customer: Sophie from St Michaels Car Hire will take your booking. Try “I need a taxi to Ashford station tomorrow at nine”."
            : "Ask about today's emails and replies, or say things like “send five emails in Hitech City” or “pause auto”."}</p>
        )}
        {error && <p className="cap-error" role="alert">{error}</p>}
      </div>

      <div className="voice-controls">
        {live ? (
          <>
            <button className={`round-btn ${muted ? "on" : ""}`} onClick={toggleMute} aria-pressed={muted} aria-label={muted ? "Unmute" : "Mute"}>
              <Icon name={muted ? "micOff" : "mic"} size={22} />
            </button>
            <button className="round-btn end" onClick={end} aria-label="End call">
              <Icon name="phone" size={24} />
            </button>
          </>
        ) : (
          <button className="call-btn" onClick={() => void begin(mode)} onPointerDown={() => { if (!booking) void prepareVoice(); }}>
            <Icon name={booking ? "phone" : "mic"} size={22} />
            {state === "ended" || state === "error" ? "Call again" : booking ? "Call bookings" : "Talk to Jarvis"}
          </button>
        )}
      </div>
      <p className="voice-foot">
        Works best with headphones.{" "}
        {booking
          ? "No daily limit on booking calls · up to 15 min each."
          : allowance
          ? `${allowance.callsLeft === null ? "Up to" : `${allowance.callsLeft} of ${allowance.callsPerDay} calls left today · up to`} ${Math.round(allowance.maxSeconds / 60)} min each.`
          : "Daily limits keep calls within the free voice allowance."}
      </p>
    </div>
  );
}
