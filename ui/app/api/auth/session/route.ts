import { currentSupabaseSession } from "../../../../lib/supabase/server";

export async function GET() {
  const identity = await currentSupabaseSession();
  return Response.json({
    configured: identity.configured,
    user: identity.user ? { id: identity.user.id, email: identity.user.email } : null,
  }, { headers: { "Cache-Control": "no-store" } });
}
