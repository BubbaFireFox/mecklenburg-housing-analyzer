"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

const TABS = [
  { href: "/map", label: "Map" },
  { href: "/tables", label: "Tables" },
  { href: "/charts", label: "Charts" },
] as const;

export default function Tabs() {
  const pathname = usePathname();
  return (
    <nav className="flex gap-1 border-b border-[var(--line)]">
      {TABS.map((tab) => {
        const active = pathname === tab.href;
        return (
          <Link
            key={tab.href}
            href={tab.href}
            aria-current={active ? "page" : undefined}
            className={`border-b-2 px-4 py-2 text-sm transition-colors ${
              active
                ? "border-[var(--accent)] text-[var(--fg)]"
                : "border-transparent text-[var(--dim)] hover:text-[var(--fg)]"
            }`}
          >
            {tab.label}
          </Link>
        );
      })}
    </nav>
  );
}
