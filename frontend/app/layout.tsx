import type { Metadata } from "next";
import { Inter } from "next/font/google";
import "./globals.css";
import Header from "@/components/Header";

const inter = Inter({ subsets: ["latin"], variable: "--font-inter" });

export const metadata: Metadata = {
  title: "NexusAI — Document Intelligence Platform",
  description:
    "AI-powered document Q&A platform with RAG architecture. Upload documents and ask questions with citation-backed answers.",
  keywords: [
    "AI",
    "RAG",
    "Document Intelligence",
    "Ollama",
    "Semantic Search",
    "NLP",
  ],
  authors: [{ name: "Amna Khan" }],
  icons: {
    icon: [
      { url: "/favicon.ico", sizes: "any" },
      { url: "/nexusai-logo.svg", type: "image/svg+xml" },
    ],
    apple: "/nexusai-logo.svg",
  },
  metadataBase: new URL("https://nexusai-seven-peach.vercel.app"),
  openGraph: {
    title: "NexusAI — Document Intelligence Platform",
    description: "AI-powered document Q&A with RAG and citation-backed answers.",
    url: "https://nexusai-seven-peach.vercel.app",
    siteName: "NexusAI",
    type: "website",
    images: [{ url: "/og.png", width: 1200, height: 630, alt: "NexusAI preview" }],
  },
  twitter: {
    card: "summary_large_image",
    title: "NexusAI — Document Intelligence Platform",
    description: "AI-powered document Q&A with RAG and citation-backed answers.",
    images: ["/og.png"],
  },
};

export default function RootLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <html lang="en" className="dark">
      <body
        className={`${inter.variable} font-sans bg-surface-950 text-gray-100 antialiased`}
      >
        <div className="flex min-h-screen flex-col">
          <Header />
          <main className="flex-1">{children}</main>
        </div>
      </body>
    </html>
  );
}
