import { auth } from "./firebase";
import type { Display } from "./display";

const API_URL = import.meta.env.VITE_API_URL as string;

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

/**
 * The API's own explanation for refusals (e.g. the daily scan limit, or 503 when the free
 * database quota is used up), else `fallback`.
 */
export const errorText = (e: unknown, fallback: string) =>
  e instanceof ApiError && e.message && e.status !== 401 && (e.status < 500 || e.status === 503) ? e.message : fallback;

/** POSTs `body` as JSON; without a body it's a GET. `open`: a public endpoint, sent without the login. */
export async function call<T>(path: string, body?: unknown, open = false): Promise<T> {
  const token = open ? null : await auth.currentUser?.getIdToken();
  const authHeader: Record<string, string> = token ? { Authorization: `Bearer ${token}` } : {};
  const res = await fetch(`${API_URL}${path}`, body === undefined
    ? { headers: authHeader }
    : {
        method: "POST",
        headers: { "Content-Type": "application/json", ...authHeader },
        body: JSON.stringify(body),
      });
  if (!res.ok) {
    // FastAPI sends {"detail": "..."}; show that sentence when there is one
    const text = await res.text();
    let detail = "";
    try {
      detail = typeof JSON.parse(text).detail === "string" ? JSON.parse(text).detail : "";
    } catch {
      /* not JSON */
    }
    throw new ApiError(res.status, detail || text);
  }
  return res.json() as Promise<T>;
}

/** Wake the free Render server early (it sleeps after 15 min), so a call starts without the wait. */
export const warmUp = () => fetch(`${API_URL}/health`).catch(() => undefined);

/** Let the server gather Jarvis's briefing before the call, so tapping Call starts faster. */
export const prepareVoice = () => call<{ ok: boolean }>("/voice/prepare", {}).catch(() => undefined);

export type VoiceMode = "jarvis" | "booking";
export const startVoiceSession = (mode: VoiceMode = "jarvis") =>
  call<{ url: string; maxSeconds: number; callsLeft: number | null; callsPerDay: number; greeting?: string; mode?: VoiceMode }>("/voice/session", { mode });
/** The public booking line (/book, no login): the call, plus a ticket for its booking steps. */
export type PublicSession = Awaited<ReturnType<typeof startVoiceSession>> & { session_id: string; ticket: string };
export const startPublicBooking = () => call<PublicSession>("/public/booking/session", {}, true);
export const publicBookingInfo = () => call<{ company: string | null; open: boolean }>("/public/booking/info", undefined, true);
export const voiceCommand = (command: string) => call<{ result: string; display?: Display | null }>("/voice/command", { command });
export const voiceShow = (topic: string, date?: string, symbol?: string) =>
  call<{ result: string; display: Display | null }>("/voice/show", { topic, date, symbol });
export const sendChat = (message: string) => call<{ reply: string }>("/chat", { message });
export type ScanEvent = { at: string; icon: string; text: string };
export type ScanRun = {
  id: string; kind: "scan" | "explorer"; place: string; city: string; what: string;
  status: "running" | "done" | "failed"; step: "map" | "osm" | "websites" | "saving" | "done";
  startedAt: string; updatedAt: string; finishedAt: string | null;
  map: { kind: string; kindsDone: number; kindsTotal: number; square: number; searches: number; places: number };
  osm: { places: number | null };
  websites: { total: number; done: number; withEmail: number; startedAt: string | null };
  saved: number; events: ScanEvent[]; result: string; error: string;
};
/** What the business search is doing right now (and the last few runs), live from the server's memory. */
export const scansLive = () => call<{ runs: ScanRun[] }>("/campaigns/live");
export const blockLead = (leadId: string) => call<{ ok: true }>(`/leads/${leadId}/block`, {});
export const scanPlace = (place: string, radiusKm: number | null, category: string) =>
  call<{ id: string }>("/campaigns", { place, radiusKm, category });
export const resumeScan = (id: string) => call<{ ok: true }>(`/campaigns/${id}/resume`, {});
export const setLeadStatus = (ids: string[], status: "new" | "ready" | "not_interested") => call<{ ok: true }>("/leads/status", { ids, status });
export const approveAllWithEmail = (city: string, area: string | null, category: string | null = null) =>
  call<{ approved: number }>("/leads/approve-all", { city, area, category });

export type SendingSettings = {
  enabled: boolean;
  perRun: number;
  dailyAuto: number;
  dailyCap: number;
  from: string;
  until: string;
  days: number[];          // 0 = Monday … 5 = Saturday
  followUps: boolean;
  followUpDays: [number, number];
  countries: string[];     // "US", "CA", "GB", "AU", "IN": hours and days are each business's local time
};
export type Country = { code: string; name: string };
export type SendingView = {
  settings: SendingSettings;
  runsPerDay: number;
  sentToday: number;
  limits: { earliest: string; latest: string; maxPerRun: number; maxDaily: number; days: number[] };
  countries: Country[];
};
export const getSending = () => call<SendingView>("/settings/sending");
export const saveSending = (patch: Partial<SendingSettings>) => call<SendingView>("/settings/sending", patch);

export type FindingSettings = { categories: string[]; exploreEnabled: boolean; areasPerNight: number; countries: string[] };
export type ExploreCity = {
  id: string; city: string; country: string; skipped: boolean; prioritised: boolean; areasListed: boolean;
  areas: number; areasDone: number; next: string | null; found: number;
};
export type FindingView = {
  settings: FindingSettings;
  categories: { key: string; label: string; presqio: boolean }[];
  countries: Country[];
  maxAreasPerNight: number;
  queue: ExploreCity[];
  tonight: { areas: number; added: number; done: string[] };
};
export const getFinding = () => call<FindingView>("/settings/finding");
export const saveFinding = (patch: Partial<FindingSettings>) => call<FindingView>("/settings/finding", patch);
export const prioritiseCity = (city: string) => call<FindingView & { note: string }>("/settings/explore/prioritise", { city });
export const skipCity = (id: string, skipped: boolean) => call<FindingView>("/settings/explore/skip", { id, skipped });

export type EmailSettings = { senderName: string; phone: string; website: string; postalAddress: string };
export type EmailsView = { settings: EmailSettings; categories: { key: string; label: string }[] };
export type EmailPreview = { from: string; emails: { label: string; subject: string; body: string }[] };
export const getEmails = () => call<EmailsView>("/settings/emails");
export const saveEmails = (patch: Partial<EmailSettings>) => call<EmailsView>("/settings/emails", patch);
export const previewEmails = (body: Partial<EmailSettings> & { category: string; name: string; area: string }) =>
  call<EmailPreview>("/settings/emails/preview", body);

export type DncEntry = { key: string; kind: "email" | "phone"; reason: string; business: string; area: string; createdAt: string };
export type BouncedLead = { id: string; name: string; email: string; area: string; city: string; category: string };
export type DncView = { entries: DncEntry[]; bounced: BouncedLead[] };
export const getDnc = () => call<DncView>("/settings/dnc");
export const blockAddress = (address: string) => call<DncView>("/settings/dnc/block", { address });
export const unblockAddress = (key: string) => call<DncView & { restored: number }>("/settings/dnc/unblock", { key });

export type UsageMeter = { key: string; label: string; used: number; limit: number; resetsAt: string; note: string };
export type DatabaseUsage =
  | { reads: number; writes: number; deletes: number; limits: { reads: number; writes: number; deletes: number }; resetsAt: string; error?: undefined }
  | { error: "permission"; serviceAccount: string; project: string; resetsAt: string }
  | { error: "unavailable"; resetsAt: string };
export type UsageView = { meters: UsageMeter[]; database: DatabaseUsage };
export const getUsage = () => call<UsageView>("/settings/usage");

export type AiLimits = { voiceCallsPerDay: number; minutesPerCall: number; aiPerDay: number; ttsPerDay: number };
export type AiView = {
  settings: AiLimits;
  bounds: Record<keyof AiLimits, { min: number; max: number }>;
  usedToday: { voiceCallsPerDay: number; aiPerDay: number; ttsPerDay: number };
};
export const getAiLimits = () => call<AiView>("/settings/ai");
export const saveAiLimits = (patch: Partial<AiLimits>) => call<AiView>("/settings/ai", patch);

export type ServiceStatus = { ok: boolean; detail: string; checkedAt?: string };
export type JobStatus = { label: string; lastRun: string | null; ok: boolean | null; detail: string };
export type ConnectionsView = {
  services: Partial<Record<"gmail" | "telegram" | "gemini" | "usagePermission" | "tomtom", ServiceStatus>>;
  jobs: Record<string, JobStatus>;
  checkedAt: string;
  chatHours: number;
  chatHoursOptions: number[];
};
export const getConnections = (refresh = false) => call<ConnectionsView>(`/settings/connections${refresh ? "?refresh=true" : ""}`);
export const checkTomTom = () => call<ServiceStatus>("/settings/connections/tomtom", {});
export const saveChatHours = (hours: number) => call<{ chatHours: number }>("/settings/chat-history", { hours });

// ── Portfolio: businesses that need a website ───────────────────────────────
export type SiteGroup = "none" | "social" | "listing" | "dead" | "weak";
export type ProspectStatus = "new" | "ready" | "emailed" | "replied" | "interested" | "not_interested" | "unsubscribed" | "bounced";
export type PortfolioTab = "review" | "approved" | "contacted" | "closed";
export type PortfolioCity = {
  city: string;
  total: number;
  n: Partial<Record<ProspectStatus, Partial<Record<SiteGroup, { email?: number; call?: number }>>>>;   // per status, group, reach
  c: Partial<Record<ProspectStatus, Record<string, number>>>;                                         // per status, kind of business
};
export type PortfolioCheck = { running: boolean; checked: number; added: number; finished: boolean; finishedAt: string | null; error: string };
export type PortfolioSending = {
  enabled: boolean; perRun: number; dailyCap: number; from: string; until: string; days: number[];
  followUps: boolean; followUpDays: [number, number]; countries: string[];
};
export type PortfolioMe = { senderName: string; phone: string; email: string; website: string; postalAddress: string };
export type PortfolioView = {
  collect: boolean;
  check: PortfolioCheck;
  cities: PortfolioCity[];
  groups: { key: SiteGroup; label: string }[];
  categories: { key: string; label: string }[];
  mailbox: { address: string; connected: boolean; sharedCap: number; sharedSentToday: number };   // shared with Presqio
  sending: PortfolioSending;
  me: PortfolioMe;
  sentToday: number;
  busy: boolean;
  countries: Country[];
  limits: { earliest: string; latest: string; maxPerRun: number; maxDaily: number };
};
export type Prospect = {
  id: string; name: string; category: string; categoryLabel: string; city: string; area: string; address: string;
  phone: string; emails: string[]; website: string; site: SiteGroup; siteLabel: string; issues: string[];
  reach: "email" | "call"; status: ProspectStatus; emailedTo: string; followUps: number; lastContactAt: string | null; replySummary: string;
};
export type ProspectEmail = { label: string; to: string; subject: string; body: string };
export const getPortfolio = () => call<PortfolioView>("/portfolio");
export const setPortfolioCollect = (collect: boolean) => call<PortfolioView>("/portfolio/collect", { collect });
export const startPortfolioCheck = (restart = false) => call<PortfolioView>("/portfolio/check", { restart });
export const listProspects = (f: { city: string; tab: PortfolioTab; site?: string; reach?: string; category?: string; after?: string }) =>
  call<{ items: Prospect[]; next: string | null }>(
    `/portfolio/prospects?${new URLSearchParams(Object.entries(f).filter(([, v]) => v) as [string, string][])}`);
export const reviewProspects = (ids: string[], approved: boolean) => call<{ changed: number }>("/portfolio/review", { ids, approved });
export const approveAllProspects = (city: string, site: string | null, category: string | null) =>
  call<{ approved: number }>("/portfolio/approve-all", { city, site, category });
export const savePortfolioSending = (patch: Partial<PortfolioSending>) => call<PortfolioView>("/portfolio/sending", patch);
export const savePortfolioMe = (patch: Partial<PortfolioMe>) => call<PortfolioView>("/portfolio/me", patch);
export const portfolioSendNow = (count: number) => call<{ note: string }>("/portfolio/send-now", { count });
export const previewProspect = (id: string) => call<{ emails: ProspectEmail[] }>(`/portfolio/${encodeURIComponent(id)}/preview`);
export const skipProspect = (id: string) => call<{ ok: true }>(`/portfolio/${encodeURIComponent(id)}/skip`, {});
export const blockProspect = (id: string) => call<{ ok: true }>(`/portfolio/${encodeURIComponent(id)}/block`, {});
