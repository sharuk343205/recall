"use client";

import { useCallback, useEffect, useState } from "react";
import { Loader2, Sparkles, Undo2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { PageHeader } from "@/components/shared/PageHeader";
import { LoadingSpinner } from "@/components/shared/LoadingSpinner";
import { ErrorState } from "@/components/shared/ErrorState";
import { toast } from "@/hooks/use-toast";
import {
  createCapture, deleteMixup, getMemorySuggestions, getMixups, getRetiredFacts, markMixupFixed, resolveSuggestion,
  restoreFact, runTidy,
} from "@/lib/api";
import { formatRelativeDate } from "@/lib/utils";
import type { MemorySuggestion, Mixup, RetiredFact } from "@/types/api";

export default function MemoryPage() {
  const [suggestions, setSuggestions] = useState<MemorySuggestion[]>([]);
  const [retired, setRetired] = useState<RetiredFact[]>([]);
  const [mixups, setMixups] = useState<Mixup[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const [open, history, mixed] = await Promise.all([getMemorySuggestions(), getRetiredFacts(), getMixups()]);
      setMixups(mixed);
      setSuggestions(open);
      setRetired(history);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Couldn't load this page.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  /** Run one action, reload, and say plainly if it failed. */
  const run = async (id: string, action: () => Promise<string | void>) => {
    setBusy(id);
    try {
      const message = await action();
      if (message) toast({ title: message });
      await load();
    } catch (err) {
      toast({
        title: "That didn't work",
        description: err instanceof Error ? err.message : undefined,
        variant: "destructive",
      });
    } finally {
      setBusy(null);
    }
  };

  const tidy = () =>
    run("tidy", async () => {
      const { suggestions: found } = await runTidy();
      return found ? `Found ${found} ${found === 1 ? "pair" : "pairs"} to look at` : "Nothing new to tidy up";
    });

  const openMixups = mixups.filter((m) => !m.resolved_at);
  const fixedCount = mixups.length - openMixups.length;

  if (loading) return <LoadingSpinner message="Loading..." />;
  if (error) return <ErrorState message={error} onRetry={load} />;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <PageHeader title="Tidy up" />
          <p className="mt-1 text-sm text-muted-foreground">
            Facts that repeat or contradict each other. ReCall checks every night.
          </p>
        </div>
        <Button variant="outline" onClick={tidy} disabled={busy !== null}>
          {busy === "tidy" ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <Sparkles className="mr-2 h-4 w-4" />}
          Check now
        </Button>
      </div>

      {suggestions.length === 0 ? (
        <p className="rounded-xl border border-dashed border-border py-10 text-center text-sm text-muted-foreground">
          Nothing to decide right now.
        </p>
      ) : (
        <div className="space-y-3">
          {suggestions.map((s) => (
            <Card key={s.id}>
              <CardContent className="space-y-4 pt-6">
                <div className="flex flex-wrap items-center gap-2">
                  <Badge variant={s.kind === "conflict" ? "destructive" : "secondary"}>
                    {s.kind === "conflict" ? "These disagree" : "These say the same"}
                  </Badge>
                  <span className="text-xs text-muted-foreground">{s.reason}</span>
                </div>
                <div className="grid gap-3 sm:grid-cols-2">
                  {[
                    { id: s.keep_id, content: s.keep_content, date: s.keep_created_at },
                    { id: s.other_id, content: s.other_content, date: s.other_created_at },
                  ].map((fact) => (
                    <div key={fact.id} className="flex flex-col justify-between gap-3 rounded-lg border border-border p-3">
                      <div>
                        <p className="text-sm">{fact.content}</p>
                        <p className="mt-1 text-xs text-muted-foreground">Saved {formatRelativeDate(fact.date)}</p>
                      </div>
                      <Button
                        size="sm"
                        variant="outline"
                        disabled={busy !== null}
                        onClick={() => run(s.id, () => resolveSuggestion(s.id, fact.id))}
                      >
                        Keep only this one
                      </Button>
                    </div>
                  ))}
                </div>
                <Button
                  size="sm"
                  variant="ghost"
                  disabled={busy !== null}
                  onClick={() => run(s.id, () => resolveSuggestion(s.id, null))}
                >
                  Keep both
                </Button>
              </CardContent>
            </Card>
          ))}
        </div>
      )}

      <section className="space-y-3">
        <div>
          <h2 className="text-sm font-semibold">What you mix up</h2>
          <p className="text-xs text-muted-foreground">
            Your tutor checks these again. One counts as fixed when you get it right on a later day without help.
            {fixedCount > 0 && ` Fixed so far: ${fixedCount}.`}
          </p>
        </div>
        {openMixups.length === 0 ? (
          <p className="rounded-xl border border-dashed border-border py-6 text-center text-sm text-muted-foreground">
            No open mix-ups.
          </p>
        ) : (
          <ul className="divide-y divide-border rounded-xl border border-border">
            {openMixups.map((m) => (
              <li key={m.id} className="space-y-3 p-4">
                <div className="space-y-1 text-sm">
                  <p className="text-muted-foreground">You said: {m.said}</p>
                  <p>Really: {m.correction}</p>
                  <p className="text-xs text-muted-foreground">
                    {formatRelativeDate(m.last_seen_at)}
                    {m.times_seen > 1 && ` · ${m.times_seen} times`}
                  </p>
                </div>
                <div className="flex flex-wrap gap-2">
                  {!m.question_id && (
                    <Button
                      size="sm"
                      variant="outline"
                      disabled={busy !== null}
                      onClick={() =>
                        run(m.id, async () => {
                          const saved = await createCapture({ raw_text: m.correction, source_type: "text" });
                          return saved.questions_count ? "Added to your reviews" : "Already in your notes";
                        })
                      }
                    >
                      Quiz me on this
                    </Button>
                  )}
                  <Button
                    size="sm"
                    variant="ghost"
                    disabled={busy !== null}
                    onClick={() => run(m.id, () => markMixupFixed(m.id))}
                  >
                    I know it now
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    disabled={busy !== null}
                    onClick={() => run(m.id, () => deleteMixup(m.id))}
                  >
                    Not a mix-up
                  </Button>
                </div>
              </li>
            ))}
          </ul>
        )}
      </section>

      {retired.length > 0 && (
        <section className="space-y-3">
          <div>
            <h2 className="text-sm font-semibold">Replaced or merged</h2>
            <p className="text-xs text-muted-foreground">
              These no longer come up in reviews or search. Nothing is deleted.
            </p>
          </div>
          <ul className="divide-y divide-border rounded-xl border border-border">
            {retired.map((fact) => (
              <li key={fact.id} className="flex items-start justify-between gap-3 p-4">
                <div className="min-w-0 space-y-1 text-sm">
                  <p className="text-muted-foreground line-through">{fact.content}</p>
                  {fact.replaced_by && <p>Now: {fact.replaced_by}</p>}
                  <p className="text-xs text-muted-foreground">
                    {formatRelativeDate(fact.superseded_at)}
                    {fact.superseded_reason && ` · ${fact.superseded_reason}`}
                  </p>
                </div>
                <Button
                  size="sm"
                  variant="ghost"
                  disabled={busy !== null}
                  onClick={() => run(fact.id, () => restoreFact(fact.id))}
                >
                  <Undo2 className="mr-1.5 h-3.5 w-3.5" />
                  Undo
                </Button>
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}
