import { timeForRow, rowTitle } from "@/lib/item-time";
import { useI18n } from "@/lib/i18n";
import type { Day, Place, Item } from "@/lib/types";

export function BagLabel({ item }: { item: Item }) {
  const { loc } = useI18n();
  const b = item.luggage;
  if (!b) return null;
  const state = b.stored_at
    ? loc("已寄存", "Stored") + " · " + b.stored_at
    : b.pieces
      ? loc("随身行李", "Carrying")
      : loc("轻装", "Hands free");
  return (
    <span className="block text-[11px] text-teal-800 dark:text-teal-300">
      {state}
      {b.pieces > 0 ? " × " + b.pieces : ""}
    </span>
  );
}

export function DayBrief({
  day,
  places,
}: {
  day: Day;
  places: Record<string, Place>;
}) {
  const { loc, locale } = useI18n();
  const reached = day.items.findIndex((i) => i.id === day.completed_through);
  const nextIndex =
    reached >= 0 ? day.items.findIndex((i, n) => n > reached && !i.done) : -1;
  const next = day.items[nextIndex];
  const clock = next && timeForRow(day, nextIndex, places);
  const dest = next?.to_place_id ? places[next.to_place_id] : null;
  const changes =
    (locale === "en" && day.changes_en?.length
      ? day.changes_en
      : day.changes) ?? [];
  const list = day.forecasts ?? [];
  const gaps = day.weather_missing ?? [];
  if (!list.length && !changes.length && !next && !gaps.length) return null;
  return (
    <section
      data-testid="day-brief"
      className="my-1 rounded-md bg-teal-50 p-2 text-xs leading-5 text-teal-950 dark:bg-teal-950 dark:text-teal-50 break-words"
    >
      {next && (
        <div className="mb-1">
          <strong>
            {loc("下一步", "Next")}
            {clock.start && " · " + clock.start}{" "}
          </strong>
          {dest
            ? "→ " + loc(dest.name, dest.name_en)
            : rowTitle(loc(next.title, next.title_en), clock)}
          <BagLabel item={next} />
        </div>
      )}
      {(list.length > 0 || gaps.length > 0) && (
        <details>
          <summary className="cursor-pointer font-medium">
            {loc("天气与穿衣", "Weather & clothing")} ·{" "}
            {list.length
              ? Math.round(Math.min(...list.map((x) => x.low_c))) +
                "–" +
                Math.round(Math.max(...list.map((x) => x.high_c))) +
                " °C"
              : loc("待查", "Pending")}
            {gaps.length > 0 && list.length > 0
              ? " · " + loc("部分待查", "Partial")
              : ""}
          </summary>
          {list.map((f) => {
            const p = places[f.place_id];
            const stale = Date.now() - Date.parse(f.checked_at) > 86400000;
            return (
              <div
                key={f.place_id + f.local_date}
                className="mt-1 border-t border-teal-600/20 pt-1"
              >
                <strong>
                  {loc(p?.name, p?.name_en) || f.place_id} · {f.low_c}–
                  {f.high_c} °C
                </strong>
                <div>
                  {loc("降水", "Precip.")} {f.rain_pct}% · {f.wind_kmh} km/h
                </div>
                <div>{loc(f.wear, f.wear_en)}</div>
                <div className="text-[10px] opacity-75">
                  {f.local_date} · {f.source} ·{" "}
                  {new Date(f.checked_at)
                    .toISOString()
                    .slice(0, 16)
                    .replace("T", " ")}{" "}
                  UTC {stale && loc("需更新", "Refresh needed")}
                </div>
              </div>
            );
          })}
          {gaps.length > 0 && (
            <div>
              {loc("待查", "Pending")}:{" "}
              {gaps
                .map((id) => loc(places[id]?.name, places[id]?.name_en) || id)
                .join(" · ")}
            </div>
          )}
        </details>
      )}
      {changes.length > 0 && (
        <details>
          <summary className="cursor-pointer font-medium">
            {loc("本次调整", "What changed")} · {changes[changes.length - 1]}
          </summary>
          {changes.slice(0, -1).map((c, i) => (
            <div key={i}>{c}</div>
          ))}
        </details>
      )}
    </section>
  );
}
