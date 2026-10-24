import { ExternalLink } from "lucide-react";

import { bookingState, bookingTotals, sortReservations } from "@/lib/bookings";
import { useI18n } from "@/lib/i18n";
import { optionTable } from "@/lib/options";
import type { Reservation } from "@/lib/types";
import { cn } from "@/lib/utils";

import { OptionsTable } from "./OptionsTable";

interface Props {
  reservations: Reservation[];
}

/** Text shown under a reservation: its notes, then any recorded terms. */
function details(reservation: Reservation): string[] {
  const lines: string[] = [];
  if (reservation.notes) lines.push(reservation.notes);
  const terms = reservation.metadata?.terms;
  if (typeof terms === "string" && terms) lines.push(terms);
  const pricedAt = reservation.metadata?.priced_at;
  if (typeof pricedAt === "string" && pricedAt) lines.push(`⏱ ${pricedAt}`);
  return lines;
}

/**
 * Collapsible list of everything to book (and already booked): price, state,
 * booking link and the alternatives/terms the planner recorded, so decisions
 * can be made from the app instead of side documents.
 */
export function BookingsPanel({ reservations }: Props) {
  const { t, fmtCurrency } = useI18n();
  if (reservations.length === 0) return null;
  const sorted = sortReservations(reservations);
  const totals = bookingTotals(reservations);
  const toBook = sorted.filter((r) => bookingState(r) === "unbooked").length;
  const unknownCosts = reservations.filter(
    (r) => r.cost_total == null || !Number.isFinite(r.cost_total),
  ).length;
  const totalLabel =
    unknownCosts === reservations.length
      ? t("bookings.unknownTotal")
      : unknownCosts > 0
        ? t("bookings.partialTotal", {
            amount: fmtCurrency(totals.total),
            n: unknownCosts,
          })
        : t("bookings.estimated", { amount: fmtCurrency(totals.total) });

  return (
    <details
      open
      className="group rounded-lg border border-zinc-200 bg-white/80 dark:border-zinc-800 dark:bg-zinc-900/60"
    >
      <summary className="flex cursor-pointer list-none items-baseline justify-between gap-2 px-3 py-2 text-sm font-semibold text-zinc-900 select-none dark:text-zinc-100">
        <span>{t("bookings.title")}</span>
        <span className="text-xs font-normal text-zinc-500">
          {t("bookings.toBook", { n: toBook })} · {totalLabel}
        </span>
      </summary>
      <ul className="divide-y divide-zinc-100 border-t border-zinc-100 dark:divide-zinc-800 dark:border-zinc-800">
        {sorted.map((reservation) => {
          const booked = bookingState(reservation) === "booked";
          const lines = details(reservation);
          return (
            <li key={reservation.id} className="px-3 py-2">
              <div className="flex items-start justify-between gap-2">
                <div className="min-w-0 text-xs font-medium text-zinc-800 dark:text-zinc-200">
                  {reservation.title}
                </div>
                <div className="flex shrink-0 items-center gap-1.5">
                  {reservation.cost_total != null && (
                    <span className="text-xs font-semibold tabular-nums text-zinc-900 dark:text-zinc-100">
                      {fmtCurrency(reservation.cost_total)}
                    </span>
                  )}
                  <span
                    className={cn(
                      "rounded px-1.5 py-0.5 text-[10px] font-medium",
                      booked
                        ? "bg-emerald-100 text-emerald-800 dark:bg-emerald-900/50 dark:text-emerald-200"
                        : "bg-amber-100 text-amber-800 dark:bg-amber-900/50 dark:text-amber-200",
                    )}
                  >
                    {booked ? t("bookings.booked") : t("bookings.unbooked")}
                  </span>
                </div>
              </div>
              {lines.map((line, i) => (
                <p
                  key={i}
                  className="mt-1 text-[11px] leading-4 whitespace-pre-line text-zinc-600 dark:text-zinc-400"
                >
                  {line}
                </p>
              ))}
              {(() => {
                const table = optionTable(reservation);
                return table ? (
                  <OptionsTable table={table} title={reservation.title} />
                ) : null;
              })()}
              {reservation.booking_url && !booked && (
                <a
                  href={reservation.booking_url}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="mt-1 inline-flex items-center gap-1 text-[11px] font-medium text-blue-700 hover:underline dark:text-blue-300"
                >
                  {t("bookings.book")}
                  <ExternalLink className="size-3" aria-hidden="true" />
                </a>
              )}
            </li>
          );
        })}
      </ul>
      <p className="border-t border-zinc-100 px-3 py-1.5 text-[10px] text-zinc-500 dark:border-zinc-800">
        {t("bookings.note")}
      </p>
    </details>
  );
}
