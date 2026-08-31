import { createFreshApplyServerClient } from "../../../lib/supabase/server";

function safeReturnTo(value: string | null) {
  return value && value.startsWith("/") && !value.startsWith("//") ? value : "/";
}

export async function GET(request: Request) {
  const url = new URL(request.url);
  const code = url.searchParams.get("code");
  const next = safeReturnTo(url.searchParams.get("next"));
  const client = await createFreshApplyServerClient();
  if (code && client) {
    const { error } = await client.auth.exchangeCodeForSession(code);
    if (!error) return Response.redirect(new URL(next, url.origin));
  }
  return Response.redirect(new URL("/auth?error=callback", url.origin));
}
