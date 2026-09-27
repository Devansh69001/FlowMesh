"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useState } from "react";

import { api } from "@/lib/api";

const LINKS = [
  { href: "/", label: "Dashboard" },
  { href: "/workflows", label: "Workflows" },
  { href: "/executions", label: "Executions" },
];

export function NavBar() {
  const pathname = usePathname();
  const [health, setHealth] = useState<"checking" | "ok" | "down">("checking");
  const [version, setVersion] = useState<string>("");

  useEffect(() => {
    let cancelled = false;
    const check = async () => {
      try {
        const result = await api.health();
        if (!cancelled) {
          setHealth(result.status === "ok" ? "ok" : "down");
          setVersion(result.version);
        }
      } catch {
        if (!cancelled) setHealth("down");
      }
    };
    check();
    const timer = setInterval(check, 30_000);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, []);

  return (
    <header className="flex items-center justify-between border-b border-edge bg-surface/80 px-5 py-3 backdrop-blur">
      <div className="flex items-center gap-8">
        <Link href="/" className="flex items-center gap-2.5">
          <LogoMark />
          <span className="text-base font-semibold tracking-tight">FlowMesh</span>
        </Link>
        <nav className="flex items-center gap-1">
          {LINKS.map((link) => {
            const active =
              link.href === "/"
                ? pathname === "/"
                : pathname.startsWith(link.href);
            return (
              <Link
                key={link.href}
                href={link.href}
                className={`rounded-lg px-3 py-1.5 text-sm transition ${
                  active
                    ? "bg-accent/15 text-ink"
                    : "text-muted hover:bg-surfaceAlt hover:text-ink"
                }`}
              >
                {link.label}
              </Link>
            );
          })}
        </nav>
      </div>

      <div className="flex items-center gap-3 text-xs text-muted">
        {version ? <span className="font-mono">v{version}</span> : null}
        <span className="flex items-center gap-1.5" title="Backend health">
          <span
            className={`h-2 w-2 rounded-full ${
              health === "ok"
                ? "bg-state-completed"
                : health === "down"
                  ? "bg-state-failed"
                  : "bg-state-queued"
            }`}
          />
          {health === "ok" ? "API online" : health === "down" ? "API offline" : "…"}
        </span>
      </div>
    </header>
  );
}

function LogoMark() {
  return (
    <svg width="22" height="22" viewBox="0 0 24 24" aria-hidden="true">
      <circle cx="5" cy="12" r="2.6" fill="#38bdf8" />
      <circle cx="12" cy="5.5" r="2.6" fill="#a78bfa" />
      <circle cx="12" cy="18.5" r="2.6" fill="#f472b6" />
      <circle cx="19" cy="12" r="2.6" fill="#34d399" />
      <g stroke="#5b8cff" strokeWidth="1.3" opacity="0.8" fill="none">
        <path d="M7.2 11 9.9 6.8" />
        <path d="M7.2 13 9.9 17.2" />
        <path d="M14.1 6.8 16.8 11" />
        <path d="M14.1 17.2 16.8 13" />
      </g>
    </svg>
  );
}
