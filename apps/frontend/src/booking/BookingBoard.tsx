// The live booking on a call: fills in as the caller speaks. Map once places are known, the road route,
// miles, time and fare once priced, and the reference once booked.
import { useEffect, useRef, useState } from "react";
import Icon from "../components/Icon";
import RouteMap from "./RouteMap";
import { money, type BookingView } from "./api";
import "./booking.css";

const STATE: Record<string, string> = {
  collecting: "TAKING DETAILS", confirming: "READY TO BOOK", booking: "BOOKING…", booked: "BOOKED",
  uncertain: "TEAM WILL CONFIRM", cancelled: "CANCELLED", closed: "DONE",
};
const ROWS: [string, string][] = [
  ["customer", "Customer"], ["phone", "Phone"], ["pickup", "Pickup"], ["dropoff", "Drop-off"], ["when", "When"],
  ["journey_type", "Journey"], ["return_time", "Return pickup"], ["passengers", "Passengers"], ["cases", "Cases"],
  ["vehicle", "Vehicle"], ["flight_number", "Flight"], ["notes", "For the driver"],
];

type Props = {
  view: BookingView | null;
  /** the waiting line before a call (the public page speaks to the customer) */
  idleState?: string;
  idleHint?: string;
};

export default function BookingBoard({ view, idleState = "WAITING FOR A CALLER",
  idleHint = "Details, the route and the fare appear here as the caller speaks." }: Props) {
  // the map fills the board's width, so it fits a phone as well as the desktop panel
  const ref = useRef<HTMLElement>(null);
  const [mapW, setMapW] = useState(420);
  useEffect(() => {
    const el = ref.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(() => setMapW(Math.max(240, Math.min(640, el.clientWidth - 32))));
    ro.observe(el);
    return () => ro.disconnect();
  }, [view === null]);
  if (!view) {
    return (
      <aside ref={ref} className="booking-board idle">
        <div className="bb-head"><span>BOOKING</span><span className="bb-state">{idleState}</span></div>
        <p className="bb-hint">{idleHint}</p>
      </aside>
    );
  }
  const k = view.known as Record<string, unknown>;
  const sc = view.screen;
  const optionPts = [...(sc?.options?.pickup ?? []), ...(sc?.options?.dropoff ?? [])];
  const rows = ROWS.filter(([key]) => k[key] != null && k[key] !== "")
    .map(([key, label]) => [label, String(k[key]).replace(/ \((returning|new) customer\)/, "")]);
  const returning = String(k.customer ?? "").includes("returning");
  return (
    <aside ref={ref} className={`booking-board state-${view.state}`}>
      <div className="bb-head">
        <span>BOOKING</span>
        <span className="bb-state">{STATE[view.state] ?? view.state.toUpperCase()}</span>
      </div>
      {sc?.reference && (
        <div className="bb-ref"><Icon name="check" size={18} /> Reference <strong>{sc.reference}</strong></div>
      )}
      {(sc?.pickup || sc?.dropoff || optionPts.length > 0) && (
        <RouteMap pickup={sc?.pickup} dropoff={sc?.dropoff} path={sc?.path} options={optionPts} width={mapW} height={Math.round(mapW / 2)} />
      )}
      {sc?.miles != null && (
        <div className={`bb-stats ${sc.quote ? "quote" : ""}`}>
          <div><span>MILES</span><strong>{sc.miles}</strong></div>
          <div><span>DRIVE</span><strong>{sc.minutes} min</strong></div>
          {sc.quote ? (
            <>
              <div className="fare"><span>ONE WAY</span><strong>{money(sc.quote.one_way)}</strong></div>
              <div className="fare"><span>RETURN</span><strong>{sc.quote.return != null ? money(sc.quote.return) : "–"}</strong></div>
            </>
          ) : (
            <div className="fare"><span>FARE</span><strong>{sc.fare}</strong></div>
          )}
        </div>
      )}
      {sc?.quote && (
        <p className="bb-note">
          Price check · {sc.quote.priced_for}{sc.quote.vehicle ? ` · ${sc.quote.vehicle}` : ""}
          {sc.quote.includes ? ` · includes ${sc.quote.includes}` : ""}
        </p>
      )}
      {sc?.fares?.back != null && <p className="bb-note">£{sc.fares.there} there · £{sc.fares.back} back</p>}
      <dl className="bb-rows">
        {rows.map(([label, value]) => (
          <div key={label}><dt>{label}</dt><dd>{value}{label === "Customer" && returning ? <em> · returning</em> : null}</dd></div>
        ))}
      </dl>
      {view.state === "collecting" && !!view.missing?.length && (
        <p className="bb-note">Still to get: {view.missing.map((m) => m.replace("_", " ")).join(", ")}</p>
      )}
    </aside>
  );
}
