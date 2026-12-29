import type { Metadata } from "next";
import { Inter } from "next/font/google";
import { AccessGate } from "@/components/layout/AccessGate";
import { AppShell } from "@/components/layout/AppShell";
import { PWARegistration } from "@/components/layout/PWARegistration";
import { ThemeProvider } from "@/components/shared/ThemeProvider";
import "./globals.css";

const inter = Inter({ subsets: ["latin"] });

export const metadata: Metadata = {
  title: "ReCall",
  description: "Capture what you learn. Remember it forever.",
  manifest: "/manifest.json",
  themeColor: "#4f46e5",
};

export default function RootLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <html lang="en" suppressHydrationWarning>
      <head>
        <link rel="manifest" href="/manifest.json" />
        <meta name="theme-color" content="#4f46e5" />
        <meta name="apple-mobile-web-app-capable" content="yes" />
        <meta name="apple-mobile-web-app-status-bar-style" content="default" />
        <meta name="apple-mobile-web-app-title" content="ReCall" />
      </head>
      <body className={inter.className}>
        <ThemeProvider>
          <PWARegistration />
          <AccessGate>
            <AppShell>{children}</AppShell>
          </AccessGate>
        </ThemeProvider>
      </body>
    </html>
  );
}
