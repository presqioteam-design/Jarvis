/**
 * Jarvis cron worker.
 * Each Cron Trigger calls one job on the API. The first request also wakes
 * the free Render instance, so we allow a long timeout and one retry.
 */

export interface Env {
  API_URL: string;
  CRON_SECRET: string;
}

const JOBS: Record<string, string> = {
  "*/30 * * * *": "/jobs/tick",            // every 30 min, all day: emails go out in each business's local hours; replies
  "30 13 * * MON-SAT": "/jobs/daily-report",        // 7 PM IST
  "*/30 19-23 * * *": "/jobs/explore",              // every 30 min, 12:30–5:00 AM IST: the night explorer
  "30 2 * * TUE-SAT": "/tradinglab/job",            // 8 AM IST: Trading Lab catches up on anything missed
  "*/5 3-10,13-21 * * MON-FRI": "/tradinglab/live", // every 5 min around NSE and US hours; the API only asks
                                                    // for prices while a market is actually open
};

async function runJob(env: Env, path: string): Promise<void> {
  const url = `${env.API_URL.replace(/\/$/, "")}${path}`;
  for (let attempt = 1; attempt <= 2; attempt++) {
    try {
      // a sleeping free Render instance takes up to a minute to wake, hence the long timeout
      const res = await fetch(url, {
        method: "POST",
        headers: { "X-Cron-Secret": env.CRON_SECRET },
        signal: AbortSignal.timeout(90_000),
      });
      console.log(`${path} → ${res.status}`);
      if (res.ok) return;
    } catch (err) {
      console.warn(`${path} attempt ${attempt} failed`, err);
    }
  }
}

export default {
  async scheduled(event: ScheduledController, env: Env, ctx: ExecutionContext) {
    const path = JOBS[event.cron];
    if (!path) {
      console.warn(`No job mapped for cron "${event.cron}"`);
      return;
    }
    ctx.waitUntil(runJob(env, path));
  },

  async fetch(): Promise<Response> {
    return new Response("jarvis-cron is running", { status: 200 });
  },
} satisfies ExportedHandler<Env>;
