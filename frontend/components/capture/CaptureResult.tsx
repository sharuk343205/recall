"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { CheckCircle, AlertTriangle, Loader2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { retryCapture } from "@/lib/api";
import type { CaptureResponse } from "@/types/api";

interface CaptureResultProps {
  result: CaptureResponse;
  onCaptureAnother: () => void;
}

const headings: Record<CaptureResponse["status"], string> = {
  complete: "Captured",
  no_facts: "Saved, but nothing to review in it",
  extraction_failed: "Your text is saved, but not processed yet",
  questions_failed: "Facts saved, but no questions yet",
};

const plural = (n: number, noun: string) => `${n} ${noun}${n === 1 ? "" : "s"}`;

export function CaptureResult({ result: initial, onCaptureAnother }: CaptureResultProps) {
  const cardRef = useRef<HTMLDivElement>(null);
  const [result, setResult] = useState(initial);
  const [retrying, setRetrying] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    cardRef.current?.focus();
  }, []);

  const handleRetry = async () => {
    setRetrying(true);
    setError(null);
    try {
      setResult(await retryCapture(result.capture_id));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Couldn't try again.");
    } finally {
      setRetrying(false);
    }
  };

  const isSuccess = result.status === "complete";
  const canRetry = result.status === "extraction_failed" || result.status === "questions_failed";
  const nothingNew = isSuccess && result.facts_count === 0;

  return (
    <Card
      ref={cardRef}
      tabIndex={-1}
      className={`outline-none animate-in fade-in slide-in-from-top-2 duration-200 ${isSuccess ? "border-green-200 dark:border-green-800" : "border-yellow-200 dark:border-yellow-800"}`}
    >
      <CardContent className="pt-6 space-y-4">
        <div className="flex items-center gap-3" role="status">
          {isSuccess ? (
            <CheckCircle className="h-6 w-6 shrink-0 text-green-600" />
          ) : (
            <AlertTriangle className="h-6 w-6 shrink-0 text-yellow-600" />
          )}
          <p className="text-lg font-semibold">
            {nothingNew ? "You already knew all of this" : headings[result.status]}
          </p>
        </div>

        <div className="space-y-1 text-sm">
          {result.facts_count > 0 && (
            <p>
              {plural(result.facts_count, "new fact")}, {plural(result.questions_count, "question")}
            </p>
          )}
          {result.duplicates_count > 0 && (
            <p>{plural(result.duplicates_count, "fact")} you already had, not added again</p>
          )}
          {result.replaced_count > 0 && (
            <p>
              {plural(result.replaced_count, "older fact")} replaced by this correction.{" "}
              <Link href="/memory" className="text-primary hover:underline">See or undo</Link>
            </p>
          )}
          {result.conflicts_count > 0 && (
            <p>
              {plural(result.conflicts_count, "fact")} may disagree with something you saved before.{" "}
              <Link href="/memory" className="text-primary hover:underline">Decide which to keep</Link>
            </p>
          )}
          {result.status === "no_facts" && (
            <p className="text-muted-foreground">Try being more specific or adding more detail.</p>
          )}
          {result.message && <p className="text-muted-foreground">{result.message}</p>}
          {error && <p className="text-destructive" role="alert">{error}</p>}
        </div>

        <div className="flex flex-col gap-3 pt-2 sm:flex-row">
          <Button variant="outline" onClick={onCaptureAnother} className="flex-1" disabled={retrying}>
            Capture another
          </Button>
          {canRetry ? (
            <Button onClick={handleRetry} disabled={retrying} className="flex-1">
              {retrying && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}
              {retrying ? "Trying again..." : "Try again now"}
            </Button>
          ) : (
            <Button asChild className="flex-1">
              <Link href={`/history/${result.capture_id}`}>See what was saved</Link>
            </Button>
          )}
        </div>
      </CardContent>
    </Card>
  );
}
