import Link from "next/link";
import { ChevronRight } from "lucide-react";
import type { DashboardStats } from "@/types/api";

/** Things that need a decision. Renders nothing when there are none. */
export function AttentionCard({ stats }: { stats: DashboardStats }) {
  const items = [
    stats.failed_captures > 0 && {
      href: "/history?unfinished=1",
      text: `${stats.failed_captures} ${stats.failed_captures === 1 ? "capture isn't" : "captures aren't"} processed yet`,
    },
    stats.open_suggestions > 0 && {
      href: "/memory",
      text: `${stats.open_suggestions} ${stats.open_suggestions === 1 ? "pair of facts" : "pairs of facts"} to tidy up`,
    },
  ].filter((item) => item !== false);

  if (items.length === 0) return null;

  return (
    <div className="divide-y divide-border rounded-xl border border-yellow-200 bg-yellow-50/50 dark:border-yellow-800 dark:bg-yellow-950/20">
      {items.map((item) => (
        <Link key={item.href} href={item.href} className="flex items-center justify-between px-4 py-3 text-sm hover:underline">
          {item.text}
          <ChevronRight className="h-4 w-4 shrink-0 text-muted-foreground" />
        </Link>
      ))}
    </div>
  );
}
