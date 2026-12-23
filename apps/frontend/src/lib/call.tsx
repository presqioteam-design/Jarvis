/**
 * The Jarvis call lives here, above the pages, so it keeps going while you move between
 * Home, Leads, Chat and back. It ends only when you hang up or tell Jarvis to.
 */
import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { scansLive, type VoiceMode } from "./api";
import type { BookingView } from "../booking/api";
import { VoiceCall, type CallState, type Task } from "./voice";

type Allowance = { callsLeft: number | null; callsPerDay: number; maxSeconds: number };

type Call = {
  state: CallState | "idle";
  live: boolean;
  you: string;
  jarvis: string;
  error: string;
  muted: boolean;
  seconds: number;
  allowance: Allowance | null;
  begin: (mode?: VoiceMode) => Promise<void>;
  end: () => void;
  toggleMute: () => void;
  levels: () => { you: number; jarvis: number };
  /** The last few commands Jarvis ran in this call, newest first. */
  tasks: Task[];
  /** the booking taken on this call, as it stands */
  booking: BookingView | null;
};

const CallContext = createContext<Call | null>(null);

export function useCall(): Call {
  const c = useContext(CallContext);
  if (!c) throw new Error("useCall needs <CallProvider>");
  return c;
}

export const isLive = (s: CallState | "idle") => s === "connecting" || s === "listening" || s === "thinking" || s === "speaking";

export const clockOf = (seconds: number) =>
  `${String(Math.floor(seconds / 60)).padStart(2, "0")}:${String(seconds % 60).padStart(2, "0")}`;

/** publicLine: the customers' booking page (no login): no Jarvis extras, and the call goes to /public/booking */
export function CallProvider({ children, publicLine = false }: { children: ReactNode; publicLine?: boolean }) {
  const [state, setState] = useState<CallState | "idle">("idle");
  const [you, setYou] = useState("");
  const [jarvis, setJarvis] = useState("");
  const [error, setError] = useState("");
  const [muted, setMuted] = useState(false);
  const [seconds, setSeconds] = useState(0);
  const [allowance, setAllowance] = useState<Allowance | null>(null);
  const [tasks, setTasks] = useState<Task[]>([]);
  const [booking, setBooking] = useState<BookingView | null>(null);
  const call = useRef<VoiceCall | null>(null);
  const live = isLive(state);

  useEffect(() => {
    if (!live) return;
    const id = setInterval(() => setSeconds((s) => s + 1), 1000);
    return () => clearInterval(id);
  }, [live]);

  // once the call is over, clear the last lines and the board so the screen is clean for the next one
  useEffect(() => {
    if (state !== "ended" && state !== "error") return;
    const id = setTimeout(() => { setYou(""); setJarvis(""); setTasks([]); }, 1800);   // the board fades out too
    return () => clearTimeout(id);
  }, [state]);

  // keep the screen on during a call (a sleeping phone pauses the mic); the browser drops
  // the lock whenever the page is hidden, so take it again on return
  useEffect(() => {
    if (!live || !("wakeLock" in navigator)) return;
    let lock: WakeLockSentinel | null = null;
    const take = () => {
      if (document.visibilityState === "visible")
        navigator.wakeLock.request("screen").then((l) => { lock = l; }).catch(() => undefined);
    };
    take();
    document.addEventListener("visibilitychange", take);
    return () => {
      document.removeEventListener("visibilitychange", take);
      void lock?.release().catch(() => undefined);
    };
  }, [live]);

  // a scan that finishes during the call: Jarvis says so (the server's live search state, read from
  // memory every 5 s while the call is on; no database or map requests)
  const announced = useRef(new Set<string>());
  useEffect(() => {
    if (!live || publicLine) return;
    const startedAt = Date.now();
    const t = setInterval(() => {
      scansLive().then(({ runs }) => {
        for (const r of runs) {
          if (r.kind !== "scan" || r.status === "running" || announced.current.has(r.id)) continue;
          if (!r.finishedAt || Date.parse(r.finishedAt) < startedAt) { announced.current.add(r.id); continue; }   // finished before the call
          announced.current.add(r.id);
          call.current?.notify(r.status === "done"
            ? `The scan of ${r.place} has finished: ${r.result}`
            : `The scan of ${r.place} stopped: ${r.error}`);
        }
      }).catch(() => undefined);
    }, 5000);
    return () => clearInterval(t);
  }, [live, publicLine]);

  // signing out (or closing the app shell) ends the call
  useEffect(() => () => call.current?.stop(), []);

  const begin = useCallback(async (mode: VoiceMode = "jarvis") => {
    if (call.current && isLive(state)) return;
    setError("");
    setYou("");
    setJarvis("");
    setSeconds(0);
    setMuted(false);
    setTasks([]);
    setBooking(null);
    const c = new VoiceCall({
      booking: setBooking,
      state: setState,
      caption: (who, text) => (who === "you" ? setYou(text) : setJarvis(text)),
      error: setError,
      info: setAllowance,
      task: (t) => setTasks((list) => [t, ...list.filter((x) => x.id !== t.id)].slice(0, 3)),
    }, mode, publicLine);
    call.current = c;
    await c.start();
  }, [state, publicLine]);

  const end = useCallback(() => call.current?.stop(), []);

  const toggleMute = useCallback(() => {
    setMuted((m) => {
      call.current?.setMuted(!m);
      return !m;
    });
  }, []);

  const levels = useCallback(() => call.current?.levels() ?? { you: 0, jarvis: 0 }, []);

  return (
    <CallContext.Provider value={{ state, live, you, jarvis, error, muted, seconds, allowance, begin, end, toggleMute, levels, tasks, booking }}>
      {children}
    </CallContext.Provider>
  );
}
