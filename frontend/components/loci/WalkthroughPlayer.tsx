"use client";

import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Volume2, VolumeX, Loader2, Eye, Sparkles } from "lucide-react";
import type { LociWalkthrough } from "@/types/loci";

type LociLocation = LociWalkthrough["locations"][number];

/**
 * One location, with generation-effect scaffolding: the learner is prompted to
 * form their OWN vivid image first; the AI's suggested image is hidden until they
 * reveal it. Self-generated cues are remembered far better than provided ones
 * (the "generation effect"), so we make the user generate before we show ours.
 */
function LocationCard({ location }: { location: LociLocation }) {
  const [revealed, setRevealed] = useState(false);
  const [myImage, setMyImage] = useState("");

  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-base">
          {location.position}. {location.location_name}
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-3">
        <div className="flex items-start gap-2">
          <span className="font-semibold text-sm text-primary">Item:</span>
          <span className="text-sm">{location.item}</span>
        </div>

        {!revealed ? (
          <div className="space-y-2">
            <p className="text-sm text-muted-foreground">
              Picture your <span className="font-medium text-foreground">own</span> vivid, exaggerated
              scene linking <span className="font-medium text-foreground">{location.item}</span> to{" "}
              <span className="font-medium text-foreground">{location.location_name}</span>. Making it
              yourself is what makes it stick.
            </p>
            <Textarea
              value={myImage}
              onChange={(e) => setMyImage(e.target.value)}
              placeholder="Describe your mental image (optional)…"
              rows={2}
            />
            <Button variant="outline" size="sm" onClick={() => setRevealed(true)} className="gap-1.5">
              <Eye className="h-4 w-4" />
              Reveal suggested image
            </Button>
          </div>
        ) : (
          <div className="space-y-3">
            {myImage.trim() && (
              <div className="rounded-md border-l-2 border-primary/40 pl-3">
                <p className="text-xs font-semibold text-primary/80">Your image</p>
                <p className="text-sm text-muted-foreground">{myImage}</p>
              </div>
            )}
            <div className="prose prose-sm max-w-none">
              <p className="flex items-center gap-1.5 text-xs font-semibold text-muted-foreground">
                <Sparkles className="h-3.5 w-3.5" /> Suggested image
              </p>
              <p className="text-muted-foreground">{location.vivid_image}</p>
              <p className="italic">{location.narration}</p>
            </div>
          </div>
        )}
      </CardContent>
    </Card>
  );
}

interface WalkthroughPlayerProps {
  walkthrough: LociWalkthrough;
  fullNarration: string;
}

export function WalkthroughPlayer({ walkthrough, fullNarration }: WalkthroughPlayerProps) {
  const [isPlaying, setIsPlaying] = useState(false);
  const [currentAudio, setCurrentAudio] = useState<HTMLAudioElement | null>(null);
  const [loading, setLoading] = useState(false);

  const handlePlayAudio = async () => {
    if (currentAudio) {
      currentAudio.pause();
      setCurrentAudio(null);
      setIsPlaying(false);
      return;
    }

    setLoading(true);
    try {
      const apiUrl = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";
      const response = await fetch(`${apiUrl}/api/voice/tts`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text: fullNarration }),
      });

      if (!response.ok) throw new Error("TTS request failed");

      const blob = await response.blob();
      const audioUrl = URL.createObjectURL(blob);
      const audio = new Audio(audioUrl);

      audio.onended = () => {
        setIsPlaying(false);
        setCurrentAudio(null);
        URL.revokeObjectURL(audioUrl);
      };

      audio.onerror = () => {
        setIsPlaying(false);
        setCurrentAudio(null);
        URL.revokeObjectURL(audioUrl);
      };

      setCurrentAudio(audio);
      await audio.play();
      setIsPlaying(true);
    } catch (error) {
      console.error("Audio playback error:", error);
      alert("Failed to play audio. Please try again.");
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="space-y-4">
      <Card>
        <CardHeader className="flex flex-row items-center justify-between">
          <CardTitle>{walkthrough.palace_theme}</CardTitle>
          <Button onClick={handlePlayAudio} disabled={loading} variant="outline">
            {loading ? (
              <Loader2 className="h-4 w-4 animate-spin mr-2" />
            ) : isPlaying ? (
              <VolumeX className="h-4 w-4 mr-2" />
            ) : (
              <Volume2 className="h-4 w-4 mr-2" />
            )}
            {isPlaying ? "Stop Audio" : "Play Walkthrough"}
          </Button>
        </CardHeader>
        <CardContent className="space-y-4">
          <div className="prose prose-sm max-w-none">
            <p className="text-muted-foreground italic">{walkthrough.introduction}</p>
          </div>
        </CardContent>
      </Card>

      <div className="space-y-3">
        {walkthrough.locations.map((location) => (
          <LocationCard key={location.position} location={location} />
        ))}
      </div>

      <Card>
        <CardContent className="pt-6">
          <p className="text-muted-foreground italic">{walkthrough.conclusion}</p>
        </CardContent>
      </Card>
    </div>
  );
}
