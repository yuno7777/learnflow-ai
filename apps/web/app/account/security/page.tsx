"use client";

import { useQuery } from "@tanstack/react-query";
import Image from "next/image";
import Link from "next/link";
import { useState, type FormEvent } from "react";

import { ThemeToggle } from "@/components/theme";
import { Button, Card, CardContent, Input, Label } from "@/components/ui";
import { ApiError, api, tokens } from "@/lib/api";
import type { Me } from "@/lib/types";

const root = "/api/v1/auth/mfa";
type Setup = { secret: string; ticket: string; qr: string };
type Status = { enabled: boolean; available: boolean; managed?: boolean };

export default function SecurityPage() {
  const [setup, setSetup] = useState<Setup>();
  const [codes, setCodes] = useState<string[]>();
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const { data, isError, isLoading } = useQuery({
    queryKey: ["account-security"],
    queryFn: async () => {
      const me = await api.get<Me>("/api/v1/auth/me");
      const status = await api.get<Status>(root);
      return { ...status, me };
    },
    enabled: !codes,
    retry: false,
    gcTime: 0,
    refetchOnWindowFocus: false,
  });

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (busy || !data) return;
    setBusy(true);
    setError("");
    try {
      if (data.enabled) {
        await api.post(root + "/disable", { password, code: code.trim() });
        tokens.clear();
        window.location.replace("/login");
      } else if (setup) {
        const result = await api.post<{ recovery_codes: string[] }>(root + "/enable", {
          ticket: setup.ticket, code: code.trim(),
        });
        tokens.clear();
        setSetup(undefined);
        setCode("");
        setCodes(result.recovery_codes);
      } else {
        setSetup(await api.post<Setup>(root + "/setup", { password }));
        setPassword("");
      }
    } catch (reason) {
      setError(reason instanceof ApiError ? reason.message : "Could not update security settings.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="mx-auto max-w-lg px-5 py-8 sm:py-16">
      <div className="mb-8 flex items-center justify-between">
        {codes ? <span className="text-sm font-semibold">LearnFlow AI</span> : (
          <Link className="text-sm text-primary hover:underline"
            href={data ? (data.me.role === "learner" ? "/learn" : "/dashboard") : "/login"}>
            {data ? "Back to workspace" : "Sign in"}
          </Link>
        )}
        <ThemeToggle />
      </div>
      <h1 className="text-2xl font-semibold tracking-tight">Account security</h1>
      <p className="mt-1 break-words text-sm text-muted-foreground">{data?.me.user.email}</p>
      <Card className="mt-6">
        <CardContent className="space-y-4 text-sm">
          {codes ? (
            <>
              <h2 className="font-semibold">Save your recovery codes</h2>
              <p>Two-step verification is on. Store these single-use codes somewhere safe. You will only see them once.</p>
              <ul aria-label="Recovery codes" className="grid gap-2 rounded-md bg-muted p-3 font-mono text-xs sm:grid-cols-2">
                {codes.map(value => <li key={value}>{value}</li>)}
              </ul>
              <Button onClick={() => window.location.replace("/login")}>I saved my codes. Sign in</Button>
            </>
          ) : isLoading ? <p>Checking your settings…</p> : isError || !data ? (
            <p role="alert">Could not load your account. Try signing in again.</p>
          ) : data.managed ? (
            <p>Your organization manages sign-in and two-step verification. Contact your administrator for help.</p>
          ) : (
            <>
              <h2 className="font-semibold">Two-step verification {data.enabled ? "is on" : ""}</h2>
              {!data.available ? <p>Authenticator setup is unavailable. Contact your administrator.</p> : (
                <form className="space-y-4" onSubmit={submit} onChange={() => setError("")}>
                  {setup ? (
                    <>
                      <p>Scan this QR code with your authenticator app, or enter the setup key manually within five minutes.</p>
                      <Image unoptimized className="mx-auto" width={196} height={196}
                        src={setup.qr} alt="Authenticator setup QR code" />
                      <code aria-label="Setup key" className="block break-all rounded-md bg-muted p-2 text-center text-xs">{setup.secret}</code>
                    </>
                  ) : (
                    <>
                      <p>{data.enabled ? "To turn it off, confirm your password and a fresh code." :
                        "Add an authenticator app to protect your account across all workspaces."}</p>
                      <div className="space-y-1">
                        <Label htmlFor="password">Current password</Label>
                        <Input id="password" type="password" autoComplete="current-password" required
                          value={password} onChange={event => setPassword(event.target.value)} />
                      </div>
                    </>
                  )}
                  {(setup || data.enabled) && (
                    <div className="space-y-1">
                      <Label htmlFor="code">{setup ? "Six-digit code" : "Authenticator or recovery code"}</Label>
                      <Input id="code" autoComplete="one-time-code" required value={code}
                        inputMode={setup ? "numeric" : "text"} pattern={setup ? "[0-9]{6}" : undefined}
                        onChange={event => setCode(event.target.value)} />
                    </div>
                  )}
                  <p className="text-xs text-muted-foreground">Changing this setting signs you out on all devices.</p>
                  {error && <p role="alert" className="text-xs text-danger">{error}</p>}
                  <div className="flex flex-wrap gap-2">
                    <Button type="submit" loading={busy}>
                      {data.enabled ? "Turn off verification" : setup ? "Turn on verification" : "Set up authenticator"}
                    </Button>
                    {setup && <Button type="button" variant="ghost" disabled={busy} onClick={() => {
                      setSetup(undefined);
                      setCode("");
                      setError("");
                    }}>Cancel</Button>}
                  </div>
                </form>
              )}
            </>
          )}
        </CardContent>
      </Card>
    </main>
  );
}
