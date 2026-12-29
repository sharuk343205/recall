"use client";

import { useCallback, useEffect, useState } from "react";
import { Loader2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { ApiError, request, setApiKey } from "@/lib/http";

// Only the published version is built with a fixed server address, and only it has a password.
const PUBLISHED = Boolean(process.env.NEXT_PUBLIC_API_URL);

const SLOW_MS = 3_000;
const RETRY_MS = 4_000;
const GIVE_UP_MS = 120_000;

type State = "checking" | "open" | "locked" | "unreachable";

/** Waits for the server to wake up and asks for the password before anything else is loaded. */
export function AccessGate({ children }: { children: React.ReactNode }) {
  const [state, setState] = useState<State>(PUBLISHED ? "checking" : "open");
  const [slow, setSlow] = useState(false);
  const [password, setPassword] = useState("");
  const [message, setMessage] = useState("");

  const check = useCallback(async (afterTyping: boolean) => {
    setState("checking");
    setSlow(false);
    setMessage("");
    const slowTimer = setTimeout(() => setSlow(true), SLOW_MS);
    const started = Date.now();
    try {
      while (true) {
        try {
          await request("/api/voice/status");
          setPassword("");
          return setState("open");
        } catch (err) {
          if (err instanceof ApiError && err.status === 429) {
            setMessage(err.message);
            return setState("locked");
          }
          if (err instanceof ApiError && err.status === 401) {
            setApiKey(""); // never keep sending a wrong one
            if (afterTyping) setMessage("That password is not right.");
            return setState("locked");
          }
          if (Date.now() - started > GIVE_UP_MS) return setState("unreachable");
          await new Promise((resolve) => setTimeout(resolve, RETRY_MS));
        }
      }
    } finally {
      clearTimeout(slowTimer);
    }
  }, []);

  useEffect(() => {
    if (PUBLISHED) check(false);
  }, [check]);

  if (state === "open") return <>{children}</>;

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    if (!password.trim()) return;
    setApiKey(password);
    check(true);
  };

  return (
    <main className="flex min-h-screen flex-col items-center justify-center gap-6 bg-background p-6">
      <h1 className="text-2xl font-bold">ReCall</h1>
      {state === "checking" && (
        <div role="status" className="flex flex-col items-center gap-3 text-center text-sm text-muted-foreground">
          <Loader2 className="h-6 w-6 animate-spin" aria-hidden />
          {slow ? "Waking up. This can take about a minute." : "Loading..."}
        </div>
      )}
      {state === "locked" && (
        <form onSubmit={handleSubmit} className="w-full max-w-xs space-y-3">
          <Label htmlFor="password">Password</Label>
          <Input
            id="password"
            type="password"
            autoComplete="current-password"
            autoFocus
            value={password}
            onChange={(e) => setPassword(e.target.value)}
          />
          {message && <p role="alert" className="text-sm text-destructive">{message}</p>}
          <Button type="submit" className="w-full">Open</Button>
        </form>
      )}
      {state === "unreachable" && (
        <div className="space-y-3 text-center text-sm">
          <p>ReCall is not answering.</p>
          <Button onClick={() => check(false)}>Try again</Button>
        </div>
      )}
    </main>
  );
}
