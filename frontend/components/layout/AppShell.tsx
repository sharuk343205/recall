"use client";

import { useEffect, useState, useCallback } from "react";
import { DesktopSidebar } from "./DesktopSidebar";
import { MobileTabBar } from "./MobileTabBar";
import { Toaster } from "@/components/ui/toaster";
import { fetchDashboardStats } from "@/lib/api";

export function AppShell({ children }: { children: React.ReactNode }) {
  const [dueCount, setDueCount] = useState(0);

  const loadDueCount = useCallback(async () => {
    try {
      const stats = await fetchDashboardStats();
      setDueCount(stats.due_today);
    } catch {
      // Silently fail — badge just shows 0
    }
  }, []);

  useEffect(() => {
    loadDueCount();
    const interval = setInterval(loadDueCount, 60_000);
    return () => clearInterval(interval);
  }, [loadDueCount]);

  useEffect(() => {
    const onFocus = () => loadDueCount();
    window.addEventListener("focus", onFocus);
    return () => window.removeEventListener("focus", onFocus);
  }, [loadDueCount]);

  useEffect(() => {
    const onReviewCompleted = () => setDueCount((c) => Math.max(0, c - 1));
    window.addEventListener("review-completed", onReviewCompleted);
    return () => window.removeEventListener("review-completed", onReviewCompleted);
  }, []);

  return (
    <>
      <div className="flex min-h-screen">
        <DesktopSidebar dueCount={dueCount} />
        {/* min-w-0: a flex item defaults to min-width:auto, so wide content (stat
            grids, long headings) refuses to shrink and the whole page scrolls
            horizontally on phones. */}
        <main className="flex-1 min-w-0 pb-20 md:pb-0 md:ml-60">
          <div className="mx-auto max-w-4xl px-4 py-6 md:px-6 md:py-8">
            {children}
          </div>
        </main>
        <MobileTabBar dueCount={dueCount} />
      </div>
      <Toaster />
    </>
  );
}
