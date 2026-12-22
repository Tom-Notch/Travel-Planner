import { AnimatePresence, motion } from "framer-motion";
import { ChevronDown, ChevronUp, X } from "lucide-react";
import { useEffect, useRef, useState, type CSSProperties } from "react";

import { timeForRow } from "@/lib/item-time";
import { DayBrief } from "./DayBrief";
import { ItineraryItem } from "./ItineraryItem";
import { useI18n } from "@/lib/i18n";
import { lodgingForNight } from "@/lib/lodging";
import type { Trip } from "@/lib/types";
import { cn, colorForDay, formatDate } from "@/lib/utils";
import { useUIStore } from "@/stores/ui";

interface Props {
  trip: Trip;
  className?: string;
}

/**
 * Narrow-screen itinerary dock.
 *
 * Desktop shows the itinerary in a fixed left column; on phones that column
 * doesn't fit, so the days move to a bottom dock: a horizontally-swipeable
 * strip of day chips. Tapping a chip focuses the map on that day (via the
 * shared `expandedDayDate`) and expands its stops in a horizontal scroller
 * above the strip.
 */
export function MobileDayDock({ trip, className }: Props) {
  const { expandedDayDate, setExpandedDay } = useUIStore();
  const { loc, t, tCount } = useI18n();
  const stripRef = useRef<HTMLDivElement>(null);
  const chipRefs = useRef<Record<string, HTMLButtonElement | null>>({});

  const expandedIndex = trip.days.findIndex((d) => d.date === expandedDayDate);
  const expandedDay = expandedIndex >= 0 ? trip.days[expandedIndex] : null;
  const expandedColor =
    expandedIndex >= 0 ? colorForDay(expandedIndex) : "#b509ac";

  // Keep the selected chip in view when it changes (e.g. driven from the map).
  useEffect(() => {
    if (!expandedDayDate) return;
    chipRefs.current[expandedDayDate]?.scrollIntoView({
      behavior: "smooth",
      inline: "center",
      block: "nearest",
    });
  }, [expandedDayDate]);

  // Minimize the dock to give full map view.
  const [minimized, setMinimized] = useState(false);

  return (
    <div
      className={cn(
        "pointer-events-none absolute inset-x-0 bottom-0 z-30 flex flex-col justify-end",
        className,
      )}
      style={{ paddingBottom: "max(env(safe-area-inset-bottom), 0.25rem)" }}
    >
      {/* Expanded day → horizontal stop scroller */}
      <AnimatePresence initial={false}>
        {expandedDay && !minimized && (
          <motion.div
            key={expandedDay.date}
            initial={{ opacity: 0, y: 24 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: 24 }}
            transition={{ duration: 0.22, ease: [0.16, 1, 0.3, 1] }}
            className="pointer-events-auto mx-2 mb-1.5"
          >
            {/* Day header bar */}
            <div
              className="flex items-center justify-between rounded-t-lg border border-b-0 bg-white/95 px-3 py-2 shadow-sm backdrop-blur-md dark:bg-zinc-950/95"
              style={{
                borderColor: expandedColor + "40",
              }}
            >
              <div className="flex items-center gap-2 min-w-0">
                <span
                  className="h-6 w-1 rounded-full shrink-0"
                  style={{ backgroundColor: expandedColor }}
                />
                <div className="min-w-0">
                  <div className="text-[10px] uppercase text-zinc-500">
                    {formatDate(expandedDay.date).weekday} ·{" "}
                    {formatDate(expandedDay.date).monthDay}
                    {expandedDay.base
                      ? ` · ${loc(expandedDay.base, expandedDay.base_en)}`
                      : ""}
                  </div>
                  <div className="text-sm font-semibold text-zinc-900 dark:text-zinc-100 truncate">
                    {loc(expandedDay.title, expandedDay.title_en) ||
                      formatDate(expandedDay.date).monthDay}
                  </div>
                  {(() => {
                    const tonight = lodgingForNight(trip, expandedDay.date);
                    return tonight ? (
                      <div className="truncate text-[11px] text-zinc-600 dark:text-zinc-400">
                        🛏 {t("lodging.tonight")}：
                        {loc(tonight.name, tonight.name_en)}
                      </div>
                    ) : null;
                  })()}
                </div>
              </div>
              <div className="flex items-center gap-1 shrink-0">
                <button
                  type="button"
                  onClick={() => setMinimized(true)}
                  aria-label="最小化"
                  className="inline-flex h-7 w-7 items-center justify-center rounded-md text-zinc-500 hover:bg-zinc-100 dark:hover:bg-zinc-800"
                >
                  <ChevronDown aria-hidden size={15} strokeWidth={2} />
                </button>
                <button
                  type="button"
                  onClick={() => setExpandedDay(null)}
                  aria-label="关闭"
                  className="inline-flex h-7 w-7 items-center justify-center rounded-md text-zinc-500 hover:bg-zinc-100 dark:hover:bg-zinc-800"
                >
                  <X aria-hidden size={15} strokeWidth={2} />
                </button>
              </div>
            </div>
            <div className="max-h-[27dvh] overflow-y-auto bg-white dark:bg-zinc-900">
              <DayBrief day={expandedDay} places={trip.places} />
            </div>
            {/* Horizontal item scroller */}
            <div
              className="mobile-scrollbar-none flex snap-x snap-mandatory gap-2 overflow-x-auto overscroll-x-contain rounded-b-lg border bg-white/95 p-2 shadow-lg backdrop-blur dark:border-zinc-800 dark:bg-zinc-900/95"
              style={{
                WebkitOverflowScrolling: "touch",
                borderTopColor: expandedColor + "40",
              }}
            >
              {expandedDay.items.length === 0 ? (
                <div className="w-full px-3 py-6 text-center text-xs italic text-zinc-400">
                  今天还没有安排
                </div>
              ) : (
                (() => {
                  let stopSeq = 0;
                  return expandedDay.items.map((item, i) => {
                    const isStop =
                      item.type !== "transit" && item.type !== "flight";
                    if (isStop) stopSeq += 1;
                    return (
                      <div
                        key={item.id}
                        className="w-[88vw] max-w-[380px] shrink-0 snap-start"
                      >
                        <ItineraryItem
                          item={item}
                          time={timeForRow(expandedDay, i, trip.places)}
                          place={
                            item.place_id
                              ? trip.places[item.place_id]
                              : undefined
                          }
                          fromPlace={
                            item.from_place_id
                              ? trip.places[item.from_place_id]
                              : undefined
                          }
                          toPlace={
                            item.to_place_id
                              ? trip.places[item.to_place_id]
                              : undefined
                          }
                          index={i}
                          seq={isStop ? stopSeq : undefined}
                          dayColor={expandedColor}
                        />
                      </div>
                    );
                  });
                })()
              )}
            </div>
          </motion.div>
        )}
      </AnimatePresence>

      {/* Minimized bar — tiny pill to restore */}
      <AnimatePresence>
        {minimized && expandedDay && (
          <motion.div
            initial={{ opacity: 0, scale: 0.9 }}
            animate={{ opacity: 1, scale: 1 }}
            exit={{ opacity: 0, scale: 0.9 }}
            className="pointer-events-auto mx-auto mb-1.5"
          >
            <button
              type="button"
              onClick={() => setMinimized(false)}
              className="flex items-center gap-1.5 rounded-full border border-zinc-200 bg-white/95 px-3 py-1.5 text-xs font-medium text-zinc-700 shadow-md backdrop-blur dark:border-zinc-700 dark:bg-zinc-900/95 dark:text-zinc-300"
            >
              <span
                className="h-3 w-3 rounded-full"
                style={{ backgroundColor: expandedColor }}
              />
              {formatDate(expandedDay.date).monthDay}
              <ChevronUp aria-hidden size={13} className="text-zinc-400" />
            </button>
          </motion.div>
        )}
      </AnimatePresence>

      {/* Always-visible day strip */}
      <div className="pointer-events-auto border-t border-zinc-200 bg-white/95 backdrop-blur-md dark:border-zinc-800 dark:bg-zinc-950/95">
        <div
          ref={stripRef}
          className="mobile-scrollbar-none flex snap-x snap-mandatory gap-1.5 overflow-x-auto overscroll-x-contain px-2 py-2"
          style={{ WebkitOverflowScrolling: "touch" }}
        >
          {trip.days.map((day, i) => {
            const isActive = day.date === expandedDayDate;
            const { weekday, monthDay } = formatDate(day.date);
            const color = colorForDay(i);
            return (
              <button
                key={day.date}
                ref={(el) => {
                  chipRefs.current[day.date] = el;
                }}
                type="button"
                onClick={() => {
                  if (isActive) {
                    setMinimized(false);
                    setExpandedDay(null);
                  } else {
                    setMinimized(false);
                    setExpandedDay(day.date);
                  }
                }}
                aria-pressed={isActive}
                className={cn(
                  "relative flex h-14 w-[4.75rem] shrink-0 snap-start flex-col justify-center rounded-md border bg-white px-2 text-left transition-all dark:bg-zinc-900",
                  isActive
                    ? "border-transparent shadow-md ring-2"
                    : "border-zinc-200 shadow-sm dark:border-zinc-800",
                )}
                style={
                  isActive
                    ? ({
                        ["--tw-ring-color" as string]: color,
                      } as CSSProperties)
                    : undefined
                }
              >
                <span
                  className="absolute left-0 top-1.5 bottom-1.5 w-0.5 rounded-full"
                  style={{ backgroundColor: color }}
                />
                <span className="ml-1 text-[9px] uppercase leading-none text-zinc-500">
                  {weekday}
                </span>
                <span className="ml-1 text-xs font-semibold leading-tight text-zinc-900 dark:text-zinc-100">
                  {monthDay}
                </span>
                <span className="ml-1 mt-0.5 text-[9px] leading-none text-zinc-400">
                  {day.base
                    ? loc(day.base, day.base_en)
                    : tCount("item", day.items.length)}
                </span>
              </button>
            );
          })}
        </div>
      </div>
    </div>
  );
}
