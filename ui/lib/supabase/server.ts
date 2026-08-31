import { createServerClient } from "@supabase/ssr";
import { cookies } from "next/headers";

export function serverSupabaseConfigured() {
  return Boolean(process.env.NEXT_PUBLIC_SUPABASE_URL && process.env.NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY);
}

export async function createFreshApplyServerClient() {
  const url = process.env.NEXT_PUBLIC_SUPABASE_URL;
  const key = process.env.NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY;
  if (!url || !key) return null;
  const store = await cookies();
  return createServerClient(url, key, {
    cookies: {
      getAll() { return store.getAll(); },
      setAll(values) {
        try { values.forEach(({ name, value, options }) => store.set(name, value, options)); }
        catch { /* Server Components cannot always write; callback routes can. */ }
      },
    },
  });
}

export async function currentSupabaseSession() {
  const client = await createFreshApplyServerClient();
  if (!client) return { configured: false, user: null, session: null };
  const [{ data: userData }, { data: sessionData }] = await Promise.all([
    client.auth.getUser(), client.auth.getSession(),
  ]);
  return { configured: true, user: userData.user, session: sessionData.session };
}
