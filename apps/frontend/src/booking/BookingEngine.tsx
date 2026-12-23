import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import Icon from "../components/Icon";
import {
  bookingStatus, bookingStep, money, newSessionId, recentBookings, recentSessions, sessionDetail,
  type BookingRow, type BookingView, type SessionDetail, type SessionRow,
} from "./api";
import RouteMap from "./RouteMap";
import "./booking.css";

const todayUK = () => new Date().toLocaleDateString("en-CA", { timeZone: "Europe/London" });   // YYYY-MM-DD
const errText = (e: unknown) => (e instanceof Error ? e.message : String(e));
const plainName = (s: unknown) => String(s ?? "").replace(/ \((returning|new) customer\)/, "");
const STATE_LABEL: Record<string, string> = {
  collecting: "Collecting details", confirming: "Ready to book", booking: "Booking…", booked: "Booked",
  uncertain: "Check in Orion", cancelled: "Cancelled", closed: "Done", unavailable: "Not connected",
};

type Form = {
  phone: string; customer_name: string; pickup: string; dropoff: string; date: string; time: string;
  journey_type: "One Way" | "Return"; return_time: string; passengers: string; cases: string; flight_number: string; extras: string;
};
const EMPTY: Form = { phone: "", customer_name: "", pickup: "", dropoff: "", date: todayUK(), time: "", journey_type: "One Way",
  return_time: "", passengers: "1", cases: "0", flight_number: "", extras: "" };

export default function BookingEngine() {
  const [status, setStatus] = useState<{ configured: boolean; company?: string; depot?: string } | null>(null);
  const [refresh, setRefresh] = useState(0);
  const [open, setOpen] = useState<string | null>(null);

  useEffect(() => { bookingStatus().then(setStatus).catch(() => setStatus(null)); }, []);

  return (
    <div className="page wide booking-page">
      <header className="booking-head">
        <div>
          <h1 className="title">Booking engine</h1>
          <p className="muted sub">
            {status?.company ? `${status.company} · depot ${status.depot}. ` : ""}
            Or say it on a call: “Book a ride for 07915 902947 tomorrow at 9:30 to Maidstone Hospital.”
          </p>
        </div>
        <Link to="/voice" className="btn talk-btn"><Icon name="mic" size={18} /> Book by voice</Link>
      </header>
      {status?.configured === false && (
        <div className="banner"><Icon name="alert" /><div>
          <strong>The booking engine isn't connected.</strong>
          <div className="small">Set ORION_API_URL and AGENT_BOOKING_API_TOKEN on the server.</div>
        </div></div>
      )}
      <div className="booking-grid">
        <div className="booking-main"><NewBooking onChange={() => setRefresh((n) => n + 1)} /></div>
        <aside className="booking-side">
          <Booked refresh={refresh} />
          <Log refresh={refresh} onOpen={setOpen} />
        </aside>
      </div>
      {open && <SessionModal id={open} onClose={() => setOpen(null)} />}
    </div>
  );
}

function NewBooking({ onChange }: { onChange: () => void }) {
  const [sid, setSid] = useState(newSessionId);
  const [f, setF] = useState<Form>(EMPTY);
  const [view, setView] = useState<BookingView | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const set = <K extends keyof Form>(k: K, v: Form[K]) => setF((x) => ({ ...x, [k]: v }));
  const known = view?.known ?? {};
  const returning = String(known.customer ?? "").includes("returning");
  const usedBefore = Array.isArray(known.used_before) ? (known.used_before as string[]) : [];

  const run = async (name: string, args: Record<string, unknown> = {}) => {
    setBusy(true); setError("");
    try {
      const r = await bookingStep(sid, name, args);
      setView(r.view);
      if (r.session_id !== sid) setSid(r.session_id);
      if (["booked", "uncertain", "cancelled"].includes(r.view.state)) onChange();
    } catch (e) {
      setError(errText(e));
    } finally {
      setBusy(false);
    }
  };
  const lookup = () => { if (f.phone.replace(/\D/g, "").length >= 10) run("booking_update", { phone: f.phone }); };
  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    const args: Record<string, unknown> = {};
    for (const [k, v] of Object.entries(f)) if (String(v).trim()) args[k] = v;
    if (f.journey_type === "One Way") delete args.return_time;
    if (returning) delete args.customer_name;
    args.extras = f.extras.trim() || "none";
    args.flight_number = f.flight_number.trim() || "none";
    run("booking_update", args);
  };
  const startOver = () => { setSid(newSessionId()); setF(EMPTY); setView(null); setError(""); };

  const booked = view?.state === "booked";
  const finished = booked || view?.state === "cancelled" || view?.state === "uncertain";
  return (
    <section className="card">
      <div className="card-head">
        <h2>New booking</h2>
        {view && <span className={`pill state-${view.state}`}>{STATE_LABEL[view.state] ?? view.state}</span>}
      </div>
      {booked ? (
        <div className="booking-done"><Icon name="check" size={22} /><div>
          <strong>Booked: reference {String(known.booking_reference)}</strong>
          <div className="small">{plainName(known.customer)} · {String(known.pickup ?? "")} → {String(known.dropoff ?? "")} · {String(known.when ?? "")}</div>
        </div></div>
      ) : !finished && (
        <form className="booking-form" onSubmit={submit}>
          <div className="booking-row">
            <div className="field grow"><label>Customer phone</label>
              <input className="input" type="tel" value={f.phone} onChange={(e) => set("phone", e.target.value)} onBlur={lookup} placeholder="07… or +44…" />
            </div>
            <div className="field grow"><label>{returning ? "Customer (from Orion)" : "Name (new customer)"}</label>
              {returning
                ? <div className="input booking-known">{plainName(known.customer)}</div>
                : <input className="input" value={f.customer_name} onChange={(e) => set("customer_name", e.target.value)} placeholder="First name and surname" />}
            </div>
          </div>
          {usedBefore.length > 0 && (
            <div className="chips">{usedBefore.map((a) => (
              <button type="button" key={a} className="chip" onClick={() => set(f.pickup ? "dropoff" : "pickup", a.replace(" (home)", ""))}>{a}</button>
            ))}</div>
          )}
          <div className="segmented">
            {(["One Way", "Return"] as const).map((j) => (
              <button type="button" key={j} className={f.journey_type === j ? "active" : ""} onClick={() => set("journey_type", j)}>{j}</button>
            ))}
          </div>
          <div className="field grow"><label>Pickup</label>
            <input className="input" value={f.pickup} onChange={(e) => set("pickup", e.target.value)} placeholder="Address, postcode, place, house name, or “home”" />
          </div>
          <div className="field grow"><label>Drop-off</label>
            <input className="input" value={f.dropoff} onChange={(e) => set("dropoff", e.target.value)} placeholder="Address, postcode or place" />
          </div>
          <div className="booking-row">
            <div className="field"><label>Date</label><input className="input" type="date" min={todayUK()} value={f.date} onChange={(e) => set("date", e.target.value)} /></div>
            <div className="field"><label>Pickup time</label><input className="input" type="time" value={f.time} onChange={(e) => set("time", e.target.value)} /></div>
            {f.journey_type === "Return" && <div className="field"><label>Return pickup</label><input className="input" type="time" value={f.return_time} onChange={(e) => set("return_time", e.target.value)} /></div>}
            <div className="field narrow"><label>Passengers</label><input className="input" type="number" min={1} max={7} value={f.passengers} onChange={(e) => set("passengers", e.target.value)} /></div>
            <div className="field narrow"><label>Cases</label><input className="input" type="number" min={0} max={10} value={f.cases} onChange={(e) => set("cases", e.target.value)} /></div>
          </div>
          <div className="booking-row">
            <div className="field"><label>Flight (airport pickups)</label><input className="input" value={f.flight_number} onChange={(e) => set("flight_number", e.target.value)} /></div>
            <div className="field grow"><label>For the driver</label><input className="input" value={f.extras} onChange={(e) => set("extras", e.target.value)} placeholder="Child seat, wheelchair, ring on arrival…" /></div>
          </div>
          <button className="btn primary booking-cta" disabled={busy}>{busy ? "Checking…" : view?.state === "confirming" ? "Update" : "Check and price"}</button>
        </form>
      )}

      {error && <p className="error booking-gap">{error}</p>}
      {view?.error && <p className="error booking-gap">{view.error}</p>}
      {view && !finished && <NextBox view={view} busy={busy} onChoose={(slot, i) => run("booking_update", { [`${slot}_choice`]: i })}
        onConfirm={() => run("booking_confirm")} onCancel={() => run("booking_cancel")} />}
      {view?.state === "uncertain" && <NextBox view={view} busy={busy} onChoose={() => undefined} onConfirm={() => undefined} onCancel={() => undefined} />}
      {finished && <div className="booking-actions"><button className="btn primary" onClick={startOver}>New booking</button></div>}
    </section>
  );
}

function NextBox({ view, busy, onChoose, onConfirm, onCancel }: {
  view: BookingView; busy: boolean; onChoose: (slot: string, i: number) => void; onConfirm: () => void; onCancel: () => void;
}) {
  const n = view.next;
  if (n.action === "read_back" || n.action === "await_yes") {
    const fare = String(view.known.fare ?? "");
    const summary = n.summary ?? ["customer", "pickup", "dropoff", "when", "journey_type", "passengers", "fare"]
      .filter((k) => view.known[k] != null).map((k) => plainName(view.known[k])).join(" · ");
    return (
      <div className="booking-quote booking-gap">
        {view.screen?.pickup && view.screen?.dropoff && (
          <RouteMap pickup={view.screen.pickup} dropoff={view.screen.dropoff} path={view.screen.path} width={560} height={220} />
        )}
        {view.screen?.miles != null && <p className="muted small">{view.screen.miles} miles · {view.screen.minutes} min · fare {view.screen.fare}</p>}
        <p className="booking-summary">{summary}</p>
        {!!n.changes?.length && <p className="muted small">Changed: {n.changes.join("; ")}</p>}
        <div className="booking-actions">
          <button className="btn" onClick={onCancel} disabled={busy}>Don't book</button>
          <button className="btn primary" onClick={onConfirm} disabled={busy}>{busy ? "Booking…" : fare.startsWith("£") ? `Book for ${fare}` : "Book it"}</button>
        </div>
      </div>
    );
  }
  if (n.action === "choose" && n.options && n.slot) {
    return (
      <div className="booking-next booking-gap booking-choose">
        <p>Which {n.slot === "pickup" ? "pickup" : "drop-off"} did you mean?</p>
        <div className="booking-options">{n.options.map((o, i) => (
          <button key={o} className="btn" onClick={() => onChoose(n.slot!, i + 1)} disabled={busy}>{o.replace(/^\d+\.\s*/, "")}</button>
        ))}</div>
      </div>
    );
  }
  if (n.action === "explain_uncertain") {
    return <div className="banner booking-gap"><Icon name="alert" /><div>Orion had a problem confirming this booking. It was not sent again, to avoid a double booking: check it in Orion.</div></div>;
  }
  if (n.action === "ask" || n.action === "fix") {
    return <p className="booking-next booking-gap"><Icon name="alert" size={16} /> {n.say.replace(/ Ask .*$/, "")}</p>;
  }
  return null;
}

function Booked({ refresh }: { refresh: number }) {
  const [rows, setRows] = useState<BookingRow[] | null>(null);
  const [error, setError] = useState("");
  useEffect(() => { recentBookings().then((r) => setRows(r.bookings)).catch((e) => setError(errText(e))); }, [refresh]);
  return (
    <section className="card">
      <div className="card-head"><h2>Booked by Jarvis</h2></div>
      {error && <p className="error">{error}</p>}
      {rows && !rows.length && <p className="empty">No bookings yet.</p>}
      {rows && rows.length > 0 && (
        <ul className="list">{rows.map((b) => (
          <li key={b.bookingId}>
            <div className="feed-text">
              <div className="list-title ellipsis">#{b.bookingId} · {plainName(b.customer)}</div>
              <div className="muted small ellipsis">{b.date} {b.time} · {b.pickup} → {b.dropoff}</div>
            </div>
            {b.fare != null && <span className="pill">{money(b.fare)}</span>}
          </li>
        ))}</ul>
      )}
    </section>
  );
}

function Log({ refresh, onOpen }: { refresh: number; onOpen: (id: string) => void }) {
  const [rows, setRows] = useState<SessionRow[] | null>(null);
  useEffect(() => { recentSessions().then((r) => setRows(r.sessions)).catch(() => setRows([])); }, [refresh]);
  return (
    <section className="card">
      <div className="card-head"><h2>Booking log</h2><span className="muted small">calls and page</span></div>
      {rows && !rows.length && <p className="empty">Nothing yet.</p>}
      {rows && rows.length > 0 && (
        <ul className="list">{rows.map((s) => (
          <li key={s.id} className="booking-log-row" onClick={() => onOpen(s.id)}>
            <div className="feed-text">
              <div className="list-title ellipsis">{plainName(s.known.customer ?? s.known.phone ?? "Unknown caller")}</div>
              <div className="muted small ellipsis">{s.channel} · {new Date(s.updatedAt).toLocaleString("en-GB", { dateStyle: "short", timeStyle: "short" })} · {s.events} steps</div>
            </div>
            <span className={`pill state-${s.state}`}>{STATE_LABEL[s.state] ?? s.state}</span>
          </li>
        ))}</ul>
      )}
    </section>
  );
}

function SessionModal({ id, onClose }: { id: string; onClose: () => void }) {
  const [d, setD] = useState<SessionDetail | null>(null);
  const [tab, setTab] = useState<"steps" | "transcript">("steps");
  useEffect(() => { sessionDetail(id).then(setD).catch(() => undefined); }, [id]);
  const time = (t: string) => new Date(t).toLocaleTimeString("en-GB");
  return (
    <div className="booking-modal" onClick={onClose}>
      <div className="card booking-modal-card" onClick={(e) => e.stopPropagation()}>
        <div className="card-head">
          <h2>Booking log</h2>
          <button className="icon-btn" onClick={onClose} aria-label="Close">✕</button>
        </div>
        {!d ? <p className="muted">Loading…</p> : <>
          <p className="small muted">{d.id} · {STATE_LABEL[d.state] ?? d.state}</p>
          <div className="segmented">
            <button className={tab === "steps" ? "active" : ""} onClick={() => setTab("steps")}>Steps ({d.events.length})</button>
            <button className={tab === "transcript" ? "active" : ""} onClick={() => setTab("transcript")}>Transcript ({d.transcript.length})</button>
          </div>
          <ol className="booking-events">
            {tab === "steps" ? d.events.map((e, i) => {
              const { t, type, ...rest } = e;
              return <li key={i} className={`ev-${type}`}><span className="muted small">{time(t)}</span> <strong>{type}</strong> <code>{JSON.stringify(rest)}</code></li>;
            }) : d.transcript.map((l, i) => (
              <li key={i} className={`tr-${l.who}`}><span className="muted small">{time(l.t)}</span> <strong>{l.who === "you" ? "You" : "Jarvis"}</strong> {l.text}</li>
            ))}
          </ol>
        </>}
      </div>
    </div>
  );
}
