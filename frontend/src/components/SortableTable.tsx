"use client";

import { useMemo, useState, type ReactNode } from "react";

// Generic sortable table. Accessible: real <table> semantics, column headers are buttons with
// aria-sort, sortable columns announce direction. Pagination is intentionally NOT infinite scroll
// — a finite table respects the user's agency to reach the end (mission).

export interface Column<Row> {
  key: string;
  header: string;
  /** Cell renderer. */
  cell: (row: Row) => ReactNode;
  /** Value used for sorting; omit to make the column unsortable (e.g. an action column). */
  sortValue?: (row: Row) => number | string;
  align?: "left" | "right";
}

type SortState = { key: string; dir: "asc" | "desc" } | null;

export default function SortableTable<Row>({
  columns,
  rows,
  rowKey,
  caption,
  initialSort,
}: {
  columns: Column<Row>[];
  rows: Row[];
  rowKey: (row: Row) => string;
  caption: string;
  initialSort?: { key: string; dir: "asc" | "desc" };
}) {
  const [sort, setSort] = useState<SortState>(initialSort ?? null);

  const sorted = useMemo(() => {
    if (!sort) return rows;
    const col = columns.find((c) => c.key === sort.key);
    if (!col?.sortValue) return rows;
    const factor = sort.dir === "asc" ? 1 : -1;
    return [...rows].sort((a, b) => {
      const av = col.sortValue!(a);
      const bv = col.sortValue!(b);
      if (typeof av === "number" && typeof bv === "number") return (av - bv) * factor;
      return String(av).localeCompare(String(bv)) * factor;
    });
  }, [rows, sort, columns]);

  function toggleSort(key: string) {
    setSort((prev) => {
      if (prev?.key !== key) return { key, dir: "asc" };
      if (prev.dir === "asc") return { key, dir: "desc" };
      return null; // third click clears sort — reversible
    });
  }

  return (
    <div className="overflow-x-auto">
      <table className="w-full border-collapse text-sm">
        <caption className="sr-only">{caption}</caption>
        <thead>
          <tr className="border-b border-[var(--line)] text-left text-[var(--dim)]">
            {columns.map((col) => {
              const sortable = Boolean(col.sortValue);
              const active = sort?.key === col.key;
              const ariaSort = !sortable
                ? undefined
                : active
                  ? sort!.dir === "asc"
                    ? "ascending"
                    : "descending"
                  : "none";
              return (
                <th
                  key={col.key}
                  scope="col"
                  aria-sort={ariaSort}
                  className={`py-2 pr-4 font-medium ${col.align === "right" ? "text-right" : "text-left"}`}
                >
                  {sortable ? (
                    <button
                      type="button"
                      onClick={() => toggleSort(col.key)}
                      className="inline-flex items-center gap-1 hover:text-[var(--fg)]"
                    >
                      {col.header}
                      <span aria-hidden="true" className="text-xs">
                        {active ? (sort!.dir === "asc" ? "▲" : "▼") : "↕"}
                      </span>
                    </button>
                  ) : (
                    col.header
                  )}
                </th>
              );
            })}
          </tr>
        </thead>
        <tbody>
          {sorted.map((row) => (
            <tr key={rowKey(row)} className="border-b border-[var(--line)] last:border-0">
              {columns.map((col) => (
                <td
                  key={col.key}
                  className={`py-2 pr-4 align-top ${col.align === "right" ? "text-right tabular-nums" : "text-left"}`}
                >
                  {col.cell(row)}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
