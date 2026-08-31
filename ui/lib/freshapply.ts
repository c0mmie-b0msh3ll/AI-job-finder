const API_BASE = process.env.FRESHAPPLY_API_BASE_URL || "http://127.0.0.1:8765";
const TOKEN = process.env.FRESHAPPLY_SESSION_TOKEN || "";

export async function freshapplyFetch(path: string, init: RequestInit = {}) {
  const headers = new Headers(init.headers);
  const { currentSupabaseSession } = await import("./supabase/server");
  const identity = await currentSupabaseSession();
  const token = identity.session?.access_token || TOKEN;
  if (token) headers.set("Authorization", `Bearer ${token}`);
  if (init.body && !(init.body instanceof FormData) && !headers.has("Content-Type")) headers.set("Content-Type", "application/json");
  return fetch(`${API_BASE}${path}`, { ...init, headers, cache: "no-store" });
}

export function apiConfigured() {
  return Boolean(TOKEN || process.env.NEXT_PUBLIC_SUPABASE_URL);
}

export function mutationGuard(request: Request, maxBytes = 100_000): Response | null {
  const origin = request.headers.get("origin");
  if (!origin) return Response.json({ error: "origin_required" }, { status: 403 });
  try {
    if (new URL(origin).host !== new URL(request.url).host) {
      return Response.json({ error: "foreign_origin" }, { status: 403 });
    }
  } catch {
    return Response.json({ error: "invalid_origin" }, { status: 403 });
  }
  const length = Number(request.headers.get("content-length") || 0);
  return length > maxBytes ? Response.json({ error: "too_large" }, { status: 413 }) : null;
}
