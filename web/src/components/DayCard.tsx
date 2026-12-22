import { motion, AnimatePresence } from "framer-motion";

import { DayBrief } from "./DayBrief";
import { ItineraryItem } from "./ItineraryItem";
import { useI18n } from "@/lib/i18n";
import type { Base, Day, Item, Place } from "@/lib/types";
import { cn, colorForDay, formatDate, formatDuration } from "@/lib/utils";
import { useUIStore } from "@/stores/ui";

interface Props {
  day: Day;
  index: number;
  places: Record<string, Place>;
  /** Where the night starting this day is spent; null on the last day. */
  lodging?: Base | null;
}

function itemDurationMinutes(item: Item): number {
  if (item.duration_seconds && item.duration_seconds > 0) {
    return item.duration_seconds / 60;
  }
  return item.time_window?.duration_minutes ?? 0;
}

interface TransitTotals {
  drivingMin: number;
  ferryMin: number;
  flightMin: number;
  walkingMin: number;
  otherTransitMin: number;
}

function computeTransitTotals(items: Item[]): TransitTotals {
  let drivingMin = 0;
  let ferryMin = 0;
  let walkingMin = 0;
  let otherTransitMin = 0;
  // Flights on the same day are usually parallel (different family members
  // splitting to different destinations). Summing would double-count. Take the
  // longest flight (= time until last family member lands).
  let flightMin = 0;
  for (const it of items) {
    const mins = itemDurationMinutes(it);
    if (mins <= 0) continue;
    if (it.type === "flight") {
      if (mins > flightMin) flightMin = mins;
    } else if (it.type === "transit") {
      const mode = it.mode;
      if (mode === "driving" || mode === "uber" || mode === "taxi") {
        drivingMin += mins;
      } else if (mode === "walking") {
        walkingMin += mins;
      } else if (mode === "ferry") {
        ferryMin += mins;
      } else if (mode === "flight") {
        if (mins > flightMin) flightMin = mins;
      } else {
        otherTransitMin += mins;
      }
    }
  }
  return { drivingMin, ferryMin, flightMin, walkingMin, otherTransitMin };
}

export function DayCard({ day, index, places, lodging = null }: Props) {
  const { expandedDayDate, setExpandedDay } = useUIStore();
  const { t, tCount, loc } = useI18n();
  const isExpanded = expandedDayDate === day.date;
  const { weekday, monthDay } = formatDate(day.date);
  const color = colorForDay(index);
  const totals = computeTransitTotals(day.items);
  const totalTransitMin =
    totals.drivingMin +
    totals.ferryMin +
    totals.flightMin +
    totals.walkingMin +
    totals.otherTransitMin;

  return (
    <div
      className={cn(
        "border-l-4 bg-white dark:bg-zinc-900 rounded-r-md shadow-sm",
        isExpanded && "shadow-md",
      )}
      style={{ borderLeftColor: color }}
    >
      <button
        onClick={() => setExpandedDay(isExpanded ? null : day.date)}
        className="w-full flex items-center justify-between px-3 py-2.5 text-left hover:bg-zinc-50 dark:hover:bg-zinc-800/50"
      >
        <div className="flex items-baseline gap-3 min-w-0">
          <div className="shrink-0">
            <div className="text-xs text-zinc-500 uppercase tracking-wide">
              {weekday}
            </div>
            <div className="text-sm font-semibold text-zinc-900 dark:text-zinc-100">
              {monthDay}
            </div>
          </div>
          <div className="min-w-0">
            {day.title && (
              <div className="text-sm font-medium text-zinc-800 dark:text-zinc-200 truncate">
                {loc(day.title, day.title_en)}
              </div>
            )}
            {lodging && (
              <div
                className="truncate text-xs text-zinc-600 dark:text-zinc-400"
                title={t("lodging.tonight")}
              >
                🛏 {t("lodging.tonight")}：{loc(lodging.name, lodging.name_en)}
              </div>
            )}
            <div className="text-xs text-zinc-500 flex items-center flex-wrap gap-x-1.5">
              <span>{tCount("item", day.items.length)}</span>
              {day.base && (
                <span className="text-zinc-400">
                  • {loc(day.base, day.base_en)}
                </span>
              )}
              {totalTransitMin > 0 && (
                <span className="text-zinc-400">
                  •
                  {totals.drivingMin > 0 && (
                    <span className="ml-1 tabular-nums" title={t("tt.driving")}>
                      🚗 {formatDuration(totals.drivingMin * 60)}
                    </span>
                  )}
                  {totals.ferryMin > 0 && (
                    <span className="ml-1 tabular-nums" title={t("tt.ferry")}>
                      ⛴ {formatDuration(totals.ferryMin * 60)}
                    </span>
                  )}
                  {totals.walkingMin > 0 && (
                    <span className="ml-1 tabular-nums" title={t("tt.walking")}>
                      🚶 {formatDuration(totals.walkingMin * 60)}
                    </span>
                  )}
                  {totals.otherTransitMin > 0 && (
                    <span
                      className="ml-1 tabular-nums"
                      title={t("tt.otherTransit")}
                    >
                      🚆 {formatDuration(totals.otherTransitMin * 60)}
                    </span>
                  )}
                  {totals.flightMin > 0 && (
                    <span
                      className="ml-1 tabular-nums"
                      title={t("tt.flightLongest")}
                    >
                      ✈ {formatDuration(totals.flightMin * 60)}
                    </span>
                  )}
                </span>
              )}
            </div>
          </div>
        </div>
        <div className="text-zinc-400 text-xs">{isExpanded ? "▾" : "▸"}</div>
      </button>

      <AnimatePresence initial={false}>
        {isExpanded && (
          <motion.div
            initial={{ height: 0, opacity: 0 }}
            animate={{ height: "auto", opacity: 1 }}
            exit={{ height: 0, opacity: 0 }}
            transition={{ duration: 0.18 }}
            className="overflow-hidden"
          >
            <div className="px-2 pb-2 space-y-0.5">
              <DayBrief day={day} places={places} />
              {day.items.length === 0 ? (
                <div className="text-xs text-zinc-400 px-2 py-3 italic">
                  {t("day.noItems")}
                </div>
              ) : (
                (() => {
                  // Stop sequence numbers — match the map's per-day numbering
                  // (transit/flight items don't get a number on the map).
                  let stopSeq = 0;
                  return day.items.map((item, i) => {
                    const isStop =
                      item.type !== "transit" && item.type !== "flight";
                    if (isStop) stopSeq += 1;
                    const seq = isStop ? stopSeq : undefined;
                    return (
                      <motion.div
                        key={item.id}
                        initial={{ opacity: 0, x: -8 }}
                        animate={{ opacity: 1, x: 0 }}
                        transition={{ delay: i * 0.04, duration: 0.18 }}
                      >
                        <ItineraryItem
                          item={item}
                          place={
                            item.place_id ? places[item.place_id] : undefined
                          }
                          fromPlace={
                            item.from_place_id
                              ? places[item.from_place_id]
                              : undefined
                          }
                          toPlace={
                            item.to_place_id
                              ? places[item.to_place_id]
                              : undefined
                          }
                          index={i}
                          seq={seq}
                          dayColor={color}
                        />
                      </motion.div>
                    );
                  });
                })()
              )}
              {day.notes && (
                <div className="px-2 pt-2 text-xs text-zinc-500 border-t border-zinc-100 dark:border-zinc-800 mt-2">
                  {loc(day.notes, day.notes_en)}
                </div>
              )}
            </div>
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
}
