"use client";

import { useState } from "react";
import { PageHeader } from "@/components/shared/PageHeader";
import { LociForm } from "@/components/loci/LociForm";
import { useRouter } from "next/navigation";
import { useToast } from "@/hooks/use-toast";
import { createLociSession } from "@/lib/api";
import type { LociCreateRequest } from "@/types/loci";

export default function CreateLociPage() {
  const [loading, setLoading] = useState(false);
  const router = useRouter();
  const { toast } = useToast();

  const handleSubmit = async (data: LociCreateRequest) => {
    setLoading(true);
    try {
      const result = await createLociSession(data);
      toast({
        title: "Memory palace created!",
        description: `${result.total_locations} items placed in ${result.palace_theme}`,
      });
      router.push(`/loci/${result.session_id}`);
    } catch (error) {
      toast({
        title: "Error",
        description: error instanceof Error ? error.message : "Failed to create memory palace",
        variant: "destructive",
      });
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="space-y-6 max-w-2xl mx-auto">
      <PageHeader title="Create Memory Palace" />
      <LociForm onSubmit={handleSubmit} disabled={loading} />
    </div>
  );
}
