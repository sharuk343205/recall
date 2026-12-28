"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { Target } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Label } from "@/components/ui/label";
import { useToast } from "@/hooks/use-toast";
import {
  getAiUsage, getGradingAgreement, getLearningSettings, resetTuning, setTargetRetention, tuneSchedule,
} from "@/lib/api";
import type { AiUsage, GradingAgreement, LearningSettings as Settings } from "@/types/api";

const ratingNames = ["", "Again", "Hard", "Good", "Easy"];
const percent = (value: number | null) => (value === null ? "—" : `${Math.round(value * 100)}%`);

export function LearningSettings() {
  const { toast } = useToast();
  const [settings, setSettings] = useState<Settings | null>(null);
  const [grading, setGrading] = useState<GradingAgreement | null>(null);
  const [usage, setUsage] = useState<AiUsage | null>(null);
  const [target, setTarget] = useState(90);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    Promise.all([getLearningSettings(), getGradingAgreement(), getAiUsage()])
      .then(([s, g, u]) => {
        setSettings(s);
        setTarget(Math.round(s.desired_retention * 100));
        setGrading(g);
        setUsage(u);
      })
      .catch((err) => setError(err instanceof Error ? err.message : "Couldn't load learning settings."));
  }, []);

  const update = async (action: () => Promise<Settings>, done: string) => {
    setBusy(true);
    try {
      const next = await action();
      setSettings(next);
      setTarget(Math.round(next.desired_retention * 100));
      toast({ title: done, variant: "success" });
    } catch (err) {
      toast({
        title: "Not changed",
        description: err instanceof Error ? err.message : undefined,
        variant: "destructive",
      });
    } finally {
      setBusy(false);
    }
  };

  if (error) {
    return (
      <Card>
        <CardContent className="pt-6 text-sm text-destructive">{error}</CardContent>
      </Card>
    );
  }
  if (!settings || !grading || !usage) return null;

  const saved = Math.round(settings.desired_retention * 100);
  const canTune = settings.reviews >= settings.reviews_needed;
  const calls = usage.by_purpose.reduce((sum, row) => sum + row.calls, 0);
  const failures = usage.by_purpose.reduce((sum, row) => sum + row.failures, 0);

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <Target className="h-5 w-5" />
          Learning
        </CardTitle>
        <CardDescription>How often questions come back, and how well the AI grades you</CardDescription>
      </CardHeader>
      <CardContent className="space-y-6">
        <div className="space-y-2">
          <Label htmlFor="retention">Remember {target}% of what I review</Label>
          <input
            id="retention"
            type="range"
            min={70}
            max={97}
            value={target}
            onChange={(e) => setTarget(Number(e.target.value))}
            className="w-full accent-primary"
          />
          <div className="flex items-center justify-between gap-3">
            <p className="text-xs text-muted-foreground">
              Higher means more reviews. 90% suits most people. It applies from each question&apos;s next review.
            </p>
            <Button
              size="sm"
              variant="outline"
              disabled={busy || target === saved}
              onClick={() => update(() => setTargetRetention(target / 100), `Target set to ${target}%`)}
            >
              Save
            </Button>
          </div>
        </div>

        <div className="space-y-2 border-t border-border pt-4">
          <p className="text-sm font-medium">Schedule fitted to you</p>
          <p className="text-sm text-muted-foreground">
            {settings.personalised
              ? `Fitted on ${settings.tuned_on_reviews} reviews.`
              : canTune
                ? "You have enough reviews to fit the schedule to your own memory."
                : `Uses the standard schedule until you have ${settings.reviews_needed} reviews. You have ${settings.reviews}.`}
          </p>
          <div className="flex gap-2">
            {canTune && (
              <Button size="sm" variant="outline" disabled={busy} onClick={() => update(tuneSchedule, "Schedule fitted to your reviews")}>
                {settings.personalised ? "Fit again" : "Fit to my reviews"}
              </Button>
            )}
            {settings.personalised && (
              <Button size="sm" variant="ghost" disabled={busy} onClick={() => update(resetTuning, "Back to the standard schedule")}>
                Use the standard schedule
              </Button>
            )}
          </div>
        </div>

        <div className="space-y-2 border-t border-border pt-4">
          <p className="text-sm font-medium">Does the AI grade like you do?</p>
          {grading.answers < grading.answers_needed ? (
            <p className="text-sm text-muted-foreground">
              {grading.answers} of {grading.answers_needed} rated answers collected. Rate honestly instead of
              accepting the suggestion, and this will show whether the grading can be trusted.
            </p>
          ) : (
            <p className="text-sm text-muted-foreground">
              It suggested your exact rating {percent(grading.exact_match)} of the time, and agreed on whether you
              remembered {percent(grading.pass_fail_match)} of the time. Too strict {grading.too_strict} times, too
              generous {grading.too_generous} times, over {grading.answers} answers.
            </p>
          )}
          {grading.disagreements.length > 0 && (
            <details className="text-sm">
              <summary className="cursor-pointer text-muted-foreground hover:text-foreground">
                Where you disagreed most
              </summary>
              <ul className="mt-2 space-y-2">
                {grading.disagreements.map((d, i) => (
                  <li key={i} className="rounded-lg border border-border p-3">
                    <Link href={`/questions?id=${d.id}`} className="hover:underline">{d.question_text}</Link>
                    <p className="text-xs text-muted-foreground">
                      You wrote: {d.user_answer || "nothing"}. AI said {ratingNames[d.suggested_rating]}, you said{" "}
                      {ratingNames[d.rating]}.
                    </p>
                  </li>
                ))}
              </ul>
            </details>
          )}
        </div>

        <details className="border-t border-border pt-4 text-sm">
          <summary className="cursor-pointer font-medium">
            AI use in the last {usage.days} days: {calls} {calls === 1 ? "call" : "calls"}
            {failures > 0 && `, ${failures} failed`}
          </summary>
          {calls > 0 && (
            <div className="mt-3 overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="text-muted-foreground">
                  <tr>
                    <th className="py-1 pr-3 font-medium">For</th>
                    <th className="py-1 pr-3 text-right font-medium">Calls</th>
                    <th className="py-1 pr-3 text-right font-medium">Failed</th>
                    <th className="py-1 pr-3 text-right font-medium">Tokens</th>
                    <th className="py-1 text-right font-medium">Average time</th>
                  </tr>
                </thead>
                <tbody className="tabular-nums">
                  {usage.by_purpose.map((row) => (
                    <tr key={`${row.purpose}-${row.model}`} className="border-t border-border">
                      <td className="py-1.5 pr-3" title={row.model}>{row.purpose.replace(/_/g, " ")}</td>
                      <td className="py-1.5 pr-3 text-right">{row.calls}</td>
                      <td className="py-1.5 pr-3 text-right">{row.failures}</td>
                      <td className="py-1.5 pr-3 text-right">{(row.input_tokens + row.output_tokens).toLocaleString()}</td>
                      <td className="py-1.5 text-right">{row.avg_ms === null ? "—" : `${(row.avg_ms / 1000).toFixed(1)}s`}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </details>
      </CardContent>
    </Card>
  );
}
