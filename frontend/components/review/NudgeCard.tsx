import { Lightbulb } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";

interface NudgeCardProps {
  question: string;
  answer: string;
  nudge: string;
  isPartial: boolean;
  onTryAgain: () => void;
  onShowAnswer: () => void;
}

/** After a first miss: a clue and a second try, before the answer is shown. */
export function NudgeCard({ question, answer, nudge, isPartial, onTryAgain, onShowAnswer }: NudgeCardProps) {
  return (
    <Card>
      <CardContent className="space-y-4 pt-6">
        <p className="text-base font-medium leading-relaxed">{question}</p>
        <p className="border-l-2 border-border pl-3 text-sm text-muted-foreground">{answer}</p>
        <div className="flex gap-3 rounded-lg border border-primary/20 bg-primary/5 p-3" role="status">
          <Lightbulb className="mt-0.5 h-4 w-4 shrink-0 text-primary" aria-hidden />
          <div className="space-y-1 text-sm">
            <p className="font-medium">{isPartial ? "Partly right. Can you add to it?" : "Not quite. Here's a clue."}</p>
            <p>{nudge}</p>
          </div>
        </div>
        <div className="flex gap-3">
          <Button onClick={onTryAgain} className="flex-1">Try again</Button>
          <Button onClick={onShowAnswer} variant="outline" className="flex-1">Show answer</Button>
        </div>
      </CardContent>
    </Card>
  );
}
