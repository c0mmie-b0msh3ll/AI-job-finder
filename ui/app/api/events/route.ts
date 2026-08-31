import { freshapplyFetch } from "../../../lib/freshapply";

export async function GET(request: Request) {
  const last = request.headers.get("last-event-id");
  const response = await freshapplyFetch("/v1/events", {
    headers: last ? { "Last-Event-ID": last } : undefined,
  });
  if (!response.ok || !response.body) {
    return new Response("event: offline\ndata: {}\n\n", {
      status: 200,
      headers: { "Content-Type": "text/event-stream", "Cache-Control": "no-cache" },
    });
  }
  return new Response(response.body, {
    headers: { "Content-Type": "text/event-stream", "Cache-Control": "no-cache, no-transform" },
  });
}
