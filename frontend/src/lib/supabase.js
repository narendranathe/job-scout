import { createClient } from '@supabase/supabase-js'

const URL = import.meta.env.VITE_SUPABASE_URL
const KEY = import.meta.env.VITE_SUPABASE_ANON_KEY

// Sign-in is optional. Without both variables there is no client, the
// dashboard opens straight away and the backend decides who the user is.
export const authEnabled = Boolean(URL && KEY)

export const supabase = authEnabled ? createClient(URL, KEY) : null

// Synchronous token read for authHeaders() in api.js.
// Updated by the onAuthStateChange listener below.
export let currentAccessToken = null

if (supabase) {
  // Seed from existing session on page load
  supabase.auth.getSession().then(({ data: { session } }) => {
    currentAccessToken = session?.access_token ?? null
  })

  // Keep in sync as auth state changes (sign-in, sign-out, token refresh)
  supabase.auth.onAuthStateChange((_event, session) => {
    currentAccessToken = session?.access_token ?? null
  })
}
