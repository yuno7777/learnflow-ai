"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { useForm } from "react-hook-form";
import { toast } from "sonner";
import { z } from "zod";

import { Button, Card, CardContent, Input, Label } from "@/components/ui";
import { ApiError, api, request, tokens } from "@/lib/api";
import type { TokenPair } from "@/lib/types";

const schema = z.object({
  email: z.string().email("Enter a valid email address"),
  password: z.string().min(1, "Password is required"),
  code: z.string().optional(),
});

type Values = z.infer<typeof schema>;

export default function LoginPage() {
  const router = useRouter();
  const [redirecting, setRedirecting] = useState(false);
  const { data: sso } = useQuery({
    queryKey: ["oidc-config"],
    queryFn: () => request<{ enabled: boolean }>("/api/v1/auth/oidc/config", { skipAuth: true }),
    retry: false,
  });

  async function startLogin() {
    setMessage("");
    setRedirecting(true);
    try {
      const { url, state, verifier } = await request<{ url: string; state: string; verifier: string }>(
        "/api/v1/auth/oidc/start", { method: "POST", skipAuth: true },
      );
      if (new URL(url).protocol !== "https:") throw new Error();
      sessionStorage.setItem("learnflow.oidc", JSON.stringify({ state, verifier }));
      window.location.assign(url);
    } catch {
      setMessage("Single sign-on is unavailable. Please try again.");
      setRedirecting(false);
    }
  }

  const [challenge, setChallenge] = useState(false);
  const [message, setMessage] = useState("");
  const {
    register,
    handleSubmit,
    setValue,
    formState: { errors, isSubmitting, isReady },
  } = useForm<Values>({ resolver: zodResolver(schema) });

  async function onSubmit(values: Values) {
    setMessage("");
    if (challenge && !values.code?.trim()) {
      setMessage("Enter your authenticator code or a recovery code.");
      return;
    }
    try {
      const pair = await api.post<TokenPair>("/api/v1/auth/login", values);
      tokens.save(pair);
      toast.success(`Signed in to ${pair.memberships[0]?.organization_name ?? "your workspace"}`);
      // Learners get the portal; the admin dashboard would 403 on every panel.
      router.push(pair.role === "learner" ? "/learn" : "/dashboard");
    } catch (error) {
      if (error instanceof ApiError && error.code === "mfa_required") {
        setChallenge(true);
        return;
      }
      setMessage(error instanceof ApiError ? error.message : "Sign in failed");
    }
  }

  function useDemoCredentials() {
    setMessage("");
    setValue("email", "admin@learnflow.dev");
    setValue("password", "LearnFlow!2026");
  }

  return (
    <div className="flex min-h-screen items-center justify-center px-6">
      <div className="w-full max-w-sm">
        <Link href="/" className="text-sm font-semibold tracking-tight">
          LearnFlow AI
        </Link>
        <h1 className="mt-6 text-xl font-semibold">{challenge ? "Verify your sign-in" : "Sign in"}</h1>
        <p className="mt-1 text-xs text-muted-foreground">
          {challenge ? "Use a new six-digit code from your authenticator or a saved recovery code." : "Use your organization account."}
        </p>

        <Card className="mt-6">
          <CardContent>
            <form method="post" onSubmit={handleSubmit(onSubmit)} onChange={() => setMessage("")} noValidate>
              <fieldset disabled={!isReady || redirecting} className="min-w-0 space-y-4">
                <div hidden={challenge} className="space-y-4">
                  <div className="space-y-1">
                    <Label htmlFor="email">Email</Label>
                    <Input id="email" type="email" autoComplete="email" {...register("email")} />
                    {errors.email && (
                      <p role="alert" className="text-2xs text-danger">
                        {errors.email.message}
                      </p>
                    )}
                  </div>
                  <div className="space-y-1">
                    <Label htmlFor="password">Password</Label>
                    <Input
                      id="password"
                      type="password"
                      autoComplete="current-password"
                      {...register("password")}
                    />
                    {errors.password && (
                      <p role="alert" className="text-2xs text-danger">
                        {errors.password.message}
                      </p>
                    )}
                  </div>
                </div>
                {challenge && (
                  <div className="space-y-1">
                    <Label htmlFor="code">Verification code</Label>
                    <Input id="code" autoComplete="one-time-code" autoFocus maxLength={64} {...register("code")} />
                  </div>
                )}
                {message && <p role="alert" className="text-xs text-danger">{message}</p>}
                <Button type="submit" className="w-full" loading={isSubmitting}>
                  {challenge ? "Verify" : "Sign in"}
                </Button>
                {challenge && <Button type="button" variant="ghost" onClick={() => {
                  setValue("code", "");
                  setValue("password", "");
                  setMessage("");
                  setChallenge(false);
                }}>Back to sign in</Button>}
              </fieldset>
            </form>

            {sso?.enabled && !challenge && (
              <Button className="mt-3 w-full" variant="secondary" loading={redirecting}
                disabled={isSubmitting} onClick={startLogin}>
                Continue with single sign-on
              </Button>
            )}
            <div hidden={challenge} className="mt-4 border-t border-border pt-4">
              <p className="text-2xs text-muted-foreground">
                Running the local demo seed? Fill in the demo administrator.
              </p>
              <Button variant="ghost" size="sm" className="mt-1 px-0" onClick={useDemoCredentials}>
                Use demo credentials
              </Button>
            </div>
          </CardContent>
        </Card>

        <p className="mt-4 text-xs text-muted-foreground">
          No workspace yet?{" "}
          <Link href="/register" className="text-primary hover:underline">
            Create one
          </Link>
        </p>
      </div>
    </div>
  );
}
