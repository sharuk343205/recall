"use client";

import { useState } from "react";
import { FileUp, Loader2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { captureFile } from "@/lib/api";
import { toast } from "@/hooks/use-toast";
import type { CaptureResponse } from "@/types/api";
import { CaptureResult } from "./CaptureResult";

const MAX_BYTES = 20 * 1024 * 1024;

export function FileCaptureTab() {
  const [file, setFile] = useState<File | null>(null);
  const [whyItMatters, setWhyItMatters] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [result, setResult] = useState<CaptureResponse | null>(null);

  const tooBig = file !== null && file.size > MAX_BYTES;

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!file || tooBig || submitting) return;
    setSubmitting(true);
    try {
      setResult(await captureFile(file, whyItMatters || undefined));
      setFile(null);
      setWhyItMatters("");
    } catch (err) {
      toast({
        title: "Couldn't capture this file",
        description: err instanceof Error ? err.message : undefined,
        variant: "destructive",
      });
    } finally {
      setSubmitting(false);
    }
  };

  if (result) {
    return <CaptureResult result={result} onCaptureAnother={() => setResult(null)} />;
  }

  return (
    <form onSubmit={handleSubmit} className="space-y-4">
      <div className="space-y-2">
        <label htmlFor="file-input" className="text-sm font-medium">PDF or text file</label>
        <Input
          id="file-input"
          type="file"
          accept=".pdf,.txt,.md,application/pdf,text/plain,text/markdown"
          onChange={(e) => setFile(e.target.files?.[0] ?? null)}
          disabled={submitting}
        />
        <p className={`text-xs ${tooBig ? "text-destructive" : "text-muted-foreground"}`}>
          {tooBig ? "This file is over 20 MB." : "Up to 20 MB. Scanned PDFs without real text can't be read."}
        </p>
      </div>
      <div className="space-y-2">
        <label htmlFor="file-why" className="text-sm font-medium">
          Why does this matter? <span className="font-normal text-muted-foreground">(optional)</span>
        </label>
        <Input
          id="file-why"
          value={whyItMatters}
          onChange={(e) => setWhyItMatters(e.target.value)}
          maxLength={1000}
          disabled={submitting}
        />
      </div>
      <Button type="submit" className="w-full" size="lg" disabled={!file || tooBig || submitting}>
        {submitting ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <FileUp className="mr-2 h-4 w-4" />}
        {submitting ? "Reading the file..." : "Capture file"}
      </Button>
    </form>
  );
}
