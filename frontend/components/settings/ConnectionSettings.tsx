"use client";

import { useEffect, useState } from "react";
import { KeyRound } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { useToast } from "@/hooks/use-toast";
import { fetchDashboardStats } from "@/lib/api";
import { API_BASE, getApiKey, setApiKey } from "@/lib/http";

export function ConnectionSettings() {
  const { toast } = useToast();
  const [key, setKey] = useState("");

  useEffect(() => setKey(getApiKey()), []);

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    setApiKey(key);
    try {
      await fetchDashboardStats();
      toast({ title: "Connected", variant: "success" });
    } catch (err) {
      toast({
        title: "Saved, but the server refused it",
        description: err instanceof Error ? err.message : undefined,
        variant: "destructive",
      });
    }
  };

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <KeyRound className="h-5 w-5" />
          Server access
        </CardTitle>
        <CardDescription>
          Connected to <span suppressHydrationWarning>{API_BASE}</span>. A key is only needed if the server has API_KEY set. It stays in this browser.
        </CardDescription>
      </CardHeader>
      <CardContent>
        <form onSubmit={handleSave} className="space-y-2">
          <Label htmlFor="api-key">API key</Label>
          <div className="flex gap-2">
            <Input
              id="api-key"
              type="password"
              autoComplete="off"
              value={key}
              onChange={(e) => setKey(e.target.value)}
              placeholder="Leave empty if the server has none"
            />
            <Button type="submit" variant="outline">Save</Button>
          </div>
        </form>
      </CardContent>
    </Card>
  );
}
