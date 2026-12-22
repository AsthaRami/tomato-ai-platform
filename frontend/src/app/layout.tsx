import type { Metadata } from "next";
import { Inter } from "next/font/google";
import "./globals.css";

const inter = Inter({
  subsets: ["latin"],
  variable: "--font-inter",
});

export const metadata: Metadata = {
  title: "Tomato AI Platform — Internal LLM Gateway Control Plane",
  description:
    "OpenAI-compatible internal LLM Gateway with routing, circuit breaker, budgets, semantic cache, guardrails, async tracing, prompt evals, and refund agent.",
};

export default function RootLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <html lang="en" className="dark" suppressHydrationWarning>
      <body className={`${inter.variable} font-sans min-h-screen`}>{children}</body>
    </html>
  );
}
