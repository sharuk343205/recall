"use client";

import { Component, type ReactNode } from "react";
import { ErrorState } from "@/components/shared/ErrorState";

/**
 * Sigma.js requires WebGL. If the browser or GPU cannot provide a WebGL context,
 * it throws during render — and with no boundary the whole page unmounts and the
 * user sees a blank white screen. This keeps the failure local to the canvas.
 */
export class GraphBoundary extends Component<
  { children: ReactNode },
  { failed: boolean }
> {
  state = { failed: false };

  static getDerivedStateFromError() {
    return { failed: true };
  }

  render() {
    if (this.state.failed) {
      return (
        <ErrorState
          message={
            "This graph needs WebGL, which your browser could not start. " +
            "Try enabling hardware acceleration or use a different browser — " +
            "the rest of ReCall works normally."
          }
          onRetry={() => this.setState({ failed: false })}
        />
      );
    }
    return this.props.children;
  }
}

/** True when the browser can actually create a WebGL context. */
export function hasWebGL(): boolean {
  if (typeof document === "undefined") return true; // don't block SSR/pre-render
  try {
    const canvas = document.createElement("canvas");
    return Boolean(
      canvas.getContext("webgl2") ||
        canvas.getContext("webgl") ||
        canvas.getContext("experimental-webgl")
    );
  } catch {
    return false;
  }
}
