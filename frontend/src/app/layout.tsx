import type { Metadata } from "next";
import Link from "next/link";
import "./globals.css";

export const metadata: Metadata = {
  title: "Incident Autopsy — SRE Copilot",
  description: "Local SRE copilot for simulated production web services",
};

export default function RootLayout({
  children,
}: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en" className="dark">
      <body className="min-h-screen bg-slate-950 text-slate-100 antialiased">
        <header className="border-b border-slate-800 bg-slate-900/80 px-6 py-3 flex items-center justify-between">
          <Link href="/" className="text-lg font-bold tracking-tight text-emerald-400">
            Incident Autopsy
          </Link>
          <nav className="flex gap-6 text-sm text-slate-300">
            <Link href="/" className="hover:text-white">
              Live Ops
            </Link>
            <Link href="/eval" className="hover:text-white">
              Eval
            </Link>
          </nav>
        </header>
        <main className="mx-auto max-w-7xl p-6">{children}</main>
      </body>
    </html>
  );
}
