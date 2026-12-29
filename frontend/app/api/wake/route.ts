/**
 * Called by Vercel's timer a few times a day (see vercel.json). The free server sleeps when
 * unused, and only an awake server can send reminders, retry notes and tidy up.
 */
export const dynamic = "force-dynamic";
export const maxDuration = 180;

const TRY_FOR_MS = 150_000;

export async function GET(request: Request) {
  const secret = process.env.CRON_SECRET;
  if (!secret || request.headers.get("authorization") !== `Bearer ${secret}`) {
    return new Response("Unauthorized", { status: 401 });
  }
  const api = process.env.NEXT_PUBLIC_API_URL;
  if (!api) return new Response("No server configured", { status: 500 });

  const started = Date.now();
  while (Date.now() - started < TRY_FOR_MS) {
    try {
      const res = await fetch(`${api}/healthz`, { cache: "no-store", signal: AbortSignal.timeout(75_000) });
      if (res.ok) return new Response("awake");
    } catch {
      // still waking up
    }
    await new Promise((resolve) => setTimeout(resolve, 3_000));
  }
  return new Response("The server did not wake up", { status: 504 });
}
