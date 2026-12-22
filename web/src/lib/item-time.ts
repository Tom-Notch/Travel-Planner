import type { Day, Item, Place } from "./types";
import { formatTime } from "./utils";

interface Stamp {
  clock: string;
  date: string;
}

export interface RowTime {
  start: string;
  end: string;
  endDate: string;
}

const formatters = new Map<string, Intl.DateTimeFormat>();

/** Use the stop's wall clock, not the timezone of the viewer's phone. */
function localStamp(value?: string | null, zone?: string | null): Stamp {
  const iso = value?.match(/^(\d{4}-\d{2}-\d{2})T(\d\d:\d\d)/);
  if (!iso || !value) return { clock: "", date: "" };
  const original = { clock: iso[2], date: iso[1] };
  if (!zone || !/(?:Z|[+-]\d{2}:\d{2})$/i.test(value)) return original;
  const date = new Date(value);
  if (!Number.isFinite(date.getTime())) return original;
  try {
    let f = formatters.get(zone);
    if (!f) {
      f = new Intl.DateTimeFormat("sv-SE", {
        timeZone: zone,
        year: "numeric",
        month: "2-digit",
        day: "2-digit",
        hour: "2-digit",
        minute: "2-digit",
        hourCycle: "h23",
      });
      formatters.set(zone, f);
    }
    const { year, month, day, hour, minute } = Object.fromEntries(
      f.formatToParts(date).map((p) => [p.type, p.value]),
    );
    return { date: year + "-" + month + "-" + day, clock: hour + ":" + minute };
  } catch {
    return original;
  }
}

// Deliberately anchored. Opening hours and alternative times inside a title are prose.
const prefix =
  /^\s*([01]?\d|2[0-3])[:：]([0-5]\d)(?:\s*[-–—~～至]\s*([01]?\d|2[0-3])[:：]([0-5]\d))?(?:\s+|[|｜]\s*)(?=\S)/u;

function leading(title?: string | null) {
  const match = title?.match(prefix);
  if (!match || !title) return null;
  const rest = title.slice(match[0].length);
  // A 12-hour clock or an incomplete range needs more context; don't split it.
  if (/^(?:a\.?m\.?\b|p\.?m\.?\b|[-–—~～至]\s*\d)/i.test(rest)) return null;
  return {
    start: match[1].padStart(2, "0") + ":" + match[2],
    end: match[3] ? match[3].padStart(2, "0") + ":" + match[4] : "",
    rest,
  };
}

/** Remove only a matching clock prefix, preserving conflicting or secondary times. */
export function rowTitle(title: string, time: RowTime): string {
  const p = leading(title);
  return p && p.start === time.start && (!p.end || p.end === time.end)
    ? p.rest
    : title;
}

/** Build a display-only time rail; never promote title text into a ticket or booking. */
export function rowTime(
  item: Item,
  dayZone?: string,
  fromZone?: string | null,
  toZone?: string | null,
): RowTime {
  const a = localStamp(
    item.scheduled_start,
    item.dep_timezone || fromZone || dayZone,
  );
  const b = localStamp(
    item.scheduled_end,
    item.arr_timezone || toZone || dayZone,
  );
  let start = formatTime(item.time_window?.start) || a.clock;
  let end = formatTime(item.time_window?.end) || b.clock;
  if (!start && !end) {
    const zh = leading(item.title);
    const en = leading(item.title_en);
    const old = zh || en;
    if (old && (!zh || !en || (zh.start === en.start && zh.end === en.end))) {
      start = old.start;
      end = old.end;
    }
  }
  const endDate = a.date && b.date && a.date !== b.date ? b.date.slice(5) : "";
  return { start, end, endDate };
}

/**
 * Some archived plans have a separate map leg and a timed ticket card. Only share
 * a time for the same explicitly identified service, not an adjacent hotel or meal.
 */
export function timeForRow(
  day: Day,
  index: number,
  places: Record<string, Place>,
): RowTime {
  const item = day.items[index];
  const travel = item.type === "flight" || item.type === "transit";
  const from =
    places[(travel ? item.from_place_id : item.place_id) ?? ""]?.timezone;
  const to =
    places[(travel ? item.to_place_id : item.place_id) ?? ""]?.timezone;
  const own = rowTime(item, day.primary_timezone, from, to);
  if (
    !travel ||
    own.start ||
    own.end ||
    !item.reservation_id ||
    !item.vehicle_id
  )
    return own;
  const ticket = day.items[index + 1];
  if (
    ticket?.type !== "activity" ||
    ticket.reservation_id !== item.reservation_id ||
    ticket.vehicle_id !== item.vehicle_id ||
    !item.to_place_id ||
    ticket.place_id !== item.to_place_id ||
    !ticket.scheduled_start ||
    !ticket.scheduled_end
  )
    return own;
  return rowTime(ticket, day.primary_timezone, from, to);
}
