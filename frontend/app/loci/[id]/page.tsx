"use client";

import { useState, useEffect } from "react";
import { useParams, useRouter } from "next/navigation";
import { Button } from "@/components/ui/button";
import { toast } from "@/hooks/use-toast";
import { addLociToReviews, deleteLociSession, getLociSession, submitLociRecall } from "@/lib/api";
import { PageHeader } from "@/components/shared/PageHeader";
import { WalkthroughPlayer } from "@/components/loci/WalkthroughPlayer";
import { RecallTest } from "@/components/loci/RecallTest";
import { SkeletonCard } from "@/components/shared/SkeletonCard";
import { ErrorState } from "@/components/shared/ErrorState";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import type { LociCreateResponse, LociRecallResponse } from "@/types/loci";

export default function LociSessionPage() {
  const params = useParams();
  const sessionId = params.id as string;
  const [session, setSession] = useState<LociCreateResponse | null>(null);
  const [recallResult, setRecallResult] = useState<LociRecallResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [adding, setAdding] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const router = useRouter();
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    fetchSession();
  }, [sessionId]);

  const fetchSession = async () => {
    setLoading(true);
    setError(null);
    try {
      setSession(await getLociSession(sessionId));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load session");
    } finally {
      setLoading(false);
    }
  };

  const showError = (title: string, err: unknown) =>
    toast({ title, description: err instanceof Error ? err.message : undefined, variant: "destructive" });

  const handleAddToReviews = async () => {
    setAdding(true);
    try {
      const { capture_id } = await addLociToReviews(sessionId);
      setSession((s) => s && { ...s, capture_id });
      toast({ title: "Added to your reviews", variant: "success" });
    } catch (err) {
      showError("Couldn't add it to reviews", err);
    } finally {
      setAdding(false);
    }
  };

  const handleDelete = async () => {
    try {
      await deleteLociSession(sessionId);
      router.push("/loci");
    } catch (err) {
      setConfirmDelete(false);
      showError("Couldn't delete this palace", err);
    }
  };

  const handleRecallSubmit = async (items: string[]) => {
    setSubmitting(true);
    try {
      setRecallResult(await submitLociRecall(sessionId, { recalled_items: items }));
    } catch (err) {
      showError("Couldn't check your answers", err);
    } finally {
      setSubmitting(false);
    }
  };

  if (loading) {
    return (
      <div className="space-y-6">
        <PageHeader title="Memory Palace" />
        <SkeletonCard lines={5} />
      </div>
    );
  }

  if (error || !session) {
    return (
      <div className="space-y-6">
        <PageHeader title="Memory Palace" />
        <ErrorState message={error || "Session not found"} onRetry={fetchSession} />
      </div>
    );
  }

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <PageHeader title={session.title} />
        <div className="flex gap-2">
          {session.capture_id ? (
            <span className="self-center text-sm text-muted-foreground">In your reviews</span>
          ) : (
            <Button size="sm" onClick={handleAddToReviews} disabled={adding}>
              {adding ? "Adding..." : "Add to reviews"}
            </Button>
          )}
          <Button size="sm" variant="ghost" onClick={() => setConfirmDelete(true)}>Delete</Button>
        </div>
      </div>

      {confirmDelete && (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-destructive/30 bg-destructive/5 p-4">
          <p className="text-sm">Delete this palace and its review questions? This can&apos;t be undone.</p>
          <div className="flex gap-2">
            <Button size="sm" variant="destructive" onClick={handleDelete}>Delete</Button>
            <Button size="sm" variant="outline" onClick={() => setConfirmDelete(false)}>Cancel</Button>
          </div>
        </div>
      )}

      <Tabs defaultValue="walkthrough" className="w-full">
        <TabsList className="grid w-full grid-cols-2">
          <TabsTrigger value="walkthrough">Walkthrough</TabsTrigger>
          <TabsTrigger value="recall">Test Recall</TabsTrigger>
        </TabsList>
        <TabsContent value="walkthrough" className="space-y-4">
          <WalkthroughPlayer
            walkthrough={session.walkthrough}
            fullNarration={session.full_narration}
          />
        </TabsContent>
        <TabsContent value="recall" className="space-y-4">
          <RecallTest
            totalItems={session.total_locations}
            onSubmit={handleRecallSubmit}
            result={recallResult || undefined}
            disabled={submitting}
            onRetry={() => setRecallResult(null)}
          />
        </TabsContent>
      </Tabs>
    </div>
  );
}
