import { useI18n } from "@/lib/i18n";
import type { Item } from "@/lib/types";
import type { RowTime } from "@/lib/item-time";

/** All itinerary variants reserve the same first column, even without a fixed start. */
export function ItemTime({ item, time }: { item: Item; time: RowTime }) {
  const { loc, fmtDuration } = useI18n();
  const { start, end, endDate } = time;
  const duration =
    item.duration_seconds ?? (item.time_window?.duration_minutes ?? 0) * 60;
  const travel = item.type === "transit" || item.type === "flight";
  return (
    <div
      data-testid="item-time"
      className="w-14 shrink-0 pt-0.5 text-left text-xs leading-[1.125rem] tabular-nums text-zinc-600 dark:text-zinc-300"
    >
      {start || end ? (
        <>
          {start && (
            <time
              className="block text-[13px] font-semibold text-zinc-900 dark:text-zinc-100"
              aria-label={loc("开始", "Start") + " " + start}
              dateTime={start}
            >
              {start}
            </time>
          )}
          {end && (
            <div>
              {!start && (
                <span className="block text-[10px]">
                  {loc("截至", "Until")}
                </span>
              )}
              <time
                className="block"
                aria-label={loc("结束", "End") + " " + end}
                dateTime={end}
              >
                {end}
              </time>
              {endDate && <span className="block text-[10px]">{endDate}</span>}
            </div>
          )}
        </>
      ) : duration > 0 ? (
        <span
          className="block text-[11px] leading-4"
          title={loc(
            "仅有耗时，未定出发时间",
            "Duration only; departure not fixed",
          )}
        >
          {fmtDuration(duration)}
        </span>
      ) : (
        <span className="text-[11px] text-zinc-500 dark:text-zinc-400">
          {travel ? loc("路线", "Route") : loc("机动", "Flexible")}
        </span>
      )}
    </div>
  );
}
