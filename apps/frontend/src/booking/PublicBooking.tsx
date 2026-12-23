// The customers' booking line, without a login (/book): call Sophie, watch the booking fill in.
// Phone first: everything stacks in one column, the call button stays in reach at the bottom; on a wide
// screen the board sits beside the orb. Calls and booking steps go to /public/booking (see app/booking/public.py).
import { useEffect, useState } from "react";
import Orb from "../components/Orb";
import Icon, { Logo } from "../components/Icon";
import BookingBoard from "./BookingBoard";
import { CallProvider, clockOf, useCall } from "../lib/call";
import { publicBookingInfo, warmUp } from "../lib/api";
import type { CallState } from "../lib/voice";
import "./public.css";

const STATUS: Record<CallState | "idle", string> = {
  idle: "", connecting: "Connecting…", listening: "Listening", thinking: "One moment",
  speaking: "Sophie is speaking", ended: "Call ended", error: "Call failed",
};

export default function PublicBooking() {
  return (
    <CallProvider publicLine>
      <Line />
    </CallProvider>
  );
}

function Line() {
  const { state, live, you, jarvis, error, muted, seconds, begin, end, toggleMute, levels, booking } = useCall();
  const [company, setCompany] = useState("St Michaels Car Hire");

  useEffect(() => {
    document.title = "Book a car";
    void warmUp();   // the free server sleeps; wake it while the customer reads the page
    publicBookingInfo().then((i) => { if (i.company) setCompany(i.company); }).catch(() => undefined);
  }, []);

  return (
    <div className={`pub state-${state}`}>
      <header className="pub-head">
        <Logo size={28} />
        <div>
          <strong>{company}</strong>
          <span>Book a car · 24 hours</span>
        </div>
        {live && <span className="pub-clock"><span className="rec" aria-hidden="true" />{clockOf(seconds)}</span>}
      </header>

      <main className="pub-main">
        <section className="pub-call" aria-label="Call">
          <div className="pub-orb"><Orb state={state} levels={levels} /></div>
          <div className="pub-status" aria-live="polite">{STATUS[state]}</div>
          <div className="pub-captions" aria-live="polite">
            {you && <p className="cap-you"><span>YOU</span>{you}</p>}
            {jarvis && <p className="cap-jarvis"><span>SOPHIE</span>{jarvis}</p>}
            {!you && !jarvis && !live && !error && (
              <p className="pub-intro">
                Talk to Sophie, our booking assistant. Ask for a price or book a ride, like
                <em> “How much from Ashford station to Gatwick?”</em>
              </p>
            )}
            {error && <p className="cap-error" role="alert">{error}</p>}
          </div>
        </section>

        <BookingBoard view={booking} idleState="READY" idleHint="Your pickup, drop-off, route and fare show here as you talk." />
      </main>

      <footer className="pub-foot">
        <div className="pub-controls">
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
            <button className="call-btn" onClick={() => void begin("booking")}>
              <Icon name="phone" size={22} />
              {state === "ended" || state === "error" ? "Call again" : "Call to book"}
            </button>
          )}
        </div>
        <p>Your microphone is used only during the call. Headphones work best.</p>
      </footer>
    </div>
  );
}
