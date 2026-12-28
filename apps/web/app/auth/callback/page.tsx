"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";

import { request, tokens } from "@/lib/api";
import type { TokenPair } from "@/lib/types";

async function finishLogin() {
  const query = new URLSearchParams(window.location.search);
  window.history.replaceState(window.history.state, "", window.location.pathname);
  const state = query.get("state");
  const code = query.get("code");
  const saved = JSON.parse(sessionStorage.getItem("learnflow.oidc") ?? "null");
  if (!state || saved?.state !== state || !saved.verifier) throw new Error();
  sessionStorage.removeItem("learnflow.oidc");
  if (!code || query.has("error")) throw new Error();
  const pair = await request<TokenPair>("/api/v1/auth/oidc/callback", {
    method: "POST", skipAuth: true, referrerPolicy: "no-referrer",
    body: { state, code, verifier: saved.verifier },
  });
  tokens.save(pair);
  window.location.replace("/learn");
}

export default function CallbackPage() {
  const started = useRef(false);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    if (started.current) return;
    started.current = true;
    finishLogin().catch(() => setFailed(true));
  }, []);

  return (
    <main className="flex min-h-screen items-center justify-center px-6">
      <div className="max-w-sm space-y-3">
        <h1 className="text-xl font-semibold">Organization sign-in</h1>
        {failed ? (
          <>
            <p role="alert">We couldn’t verify this sign-in. Start again in the same tab or contact your administrator.</p>
            <Link className="inline-block text-primary hover:underline" href="/login">Return to sign in</Link>
          </>
        ) : <p role="status">Verifying your account…</p>}
      </div>
    </main>
  );
}
