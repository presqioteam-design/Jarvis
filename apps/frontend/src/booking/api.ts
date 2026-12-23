// Booking engine: calls to the API's /booking endpoints (apps/api/app/booking/router.py)
import { call } from "../lib/api";

export type Next = { action: string; slot?: string; say: string; summary?: string; changes?: string[]; options?: string[] };
export type MapPt = { lat: number; lng: number; label?: string };
export type Screen = {
  pickup: MapPt | null; dropoff: MapPt | null; options?: { pickup?: MapPt[]; dropoff?: MapPt[] }; path: MapPt[];
  miles: number | null; minutes: number | null; fare: string | null; fares: { there: number | null; back: number | null } | null;
  /** a price check before the booking is complete */
  quote?: { one_way: number; return: number | null; priced_for?: string; includes?: string | null; vehicle?: string | null } | null;
  reference: number | string | null;
};
export type BookingView = {
  state: "collecting" | "confirming" | "booking" | "booked" | "uncertain" | "cancelled" | "closed" | "unavailable";
  known: Record<string, unknown>;
  missing?: string[];
  changed?: string[];
  next: Next;
  error?: string;
  session_id?: string;
  screen?: Screen;
};
export type StepResult = { result: string; view: BookingView; session_id: string };

export type BookingRow = {
  bookingId: number; session: string; bookedAt: string; customer?: string; phone: string;
  pickup: string; dropoff: string; date: string; time: string; journey: string; fare: number | null; warning?: string | null;
};
export type SessionRow = { id: string; channel: string; state: string; updatedAt: string; known: Record<string, unknown>; events: number };
export type SessionDetail = {
  id: string; state: string; known: Record<string, unknown>;
  events: { t: string; type: string; [k: string]: unknown }[];
  transcript: { t: string; who: string; text: string }[];
};

/** Set on the public booking page once its call starts: booking steps then go to /public/booking with the
 *  call's ticket instead of the admin's login. */
let open: { sid: string; ticket: string } | null = null;
export const setPublicBooking = (sid: string, ticket: string) => { open = { sid, ticket }; };

export const bookingStatus = () => call<{ configured: boolean; company?: string; depot?: string; error?: string }>("/booking/status");
export const bookingStep = (session_id: string, name: string, args: Record<string, unknown> = {}, channel: "voice" | "page" = "page") =>
  call<StepResult>("/booking/tool", { session_id, name, args, channel });
export const recentBookings = () => call<{ bookings: BookingRow[] }>("/booking/bookings");
export const recentSessions = () => call<{ sessions: SessionRow[] }>("/booking/sessions");
export const sessionDetail = (id: string) => call<SessionDetail>(`/booking/sessions/${id}`);

export const newSessionId = () => `s${Date.now().toString(36)}${Math.random().toString(36).slice(2, 8)}`;

// the voice call relays Jarvis's booking tools here, under the call's id
export const bookingTool = (session_id: string, name: string, args: Record<string, unknown>) =>
  (open
    ? call<StepResult>("/public/booking/tool", { session_id: open.sid, ticket: open.ticket, name, args }, true)
    : bookingStep(session_id, name, args, "voice")
  ).then((r) => ({ result: r.result, display: null, view: r.view }));

/** One voice call's booking id and transcript. Lines are kept from the start of the call, and sent
 *  to the booking log only once Jarvis has started a booking (other calls aren't logged). */
export class CallLog {
  private own = newSessionId();
  /** on the public page the call's id comes from the server, with its ticket */
  get id() { return open?.sid ?? this.own; }
  private lines: { who: string; text: string }[] = [];
  private active = false;

  async tool(name: string, args: Record<string, unknown>, run: typeof bookingTool) {
    this.active = true;
    const out = await run(this.id, name, args);
    this.flush();
    return out;
  }

  line(who: "you" | "jarvis", text: string) {
    if (text.trim()) this.lines.push({ who, text: text.trim() });
    if (this.active && this.lines.length >= 4) this.flush();
  }

  end(reason: string) {
    if (this.active) this.flush(reason);
    this.active = false;
  }

  private flush(ended?: string) {
    if (!this.lines.length && !ended) return;
    const lines = this.lines.splice(0);
    (open
      ? call("/public/booking/transcript", { session_id: open.sid, ticket: open.ticket, lines: lines.slice(-60), ended }, true)
      : call("/booking/transcript", { session_id: this.id, lines, ended })
    ).catch(() => undefined);
  }
}

export const BOOKING_TOOL_LABELS: Record<string, string> = {
  booking_quote: "Price check",
  booking_update: "Booking",
  booking_confirm: "Book ride",
  booking_status: "Booking status",
  booking_cancel: "Drop booking",
  booking_new: "New booking",
};

export const money = (amount: number | null | undefined) => amount == null ? "Set by Orion" :
  new Intl.NumberFormat("en-GB", { style: "currency", currency: "GBP", maximumFractionDigits: amount % 1 ? 2 : 0 }).format(amount);
