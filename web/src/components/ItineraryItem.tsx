import { BagLabel } from "./DayBrief";
import { useI18n, type MessageKey } from "@/lib/i18n";
import type { Item, Place } from "@/lib/types";
import { cn, formatCurrency, formatDuration, formatTime } from "@/lib/utils";
import { useUIStore } from "@/stores/ui";

interface Props {
  item: Item;
  place: Place | undefined;
  index: number;
  fromPlace?: Place;
  toPlace?: Place;
  seq?: number;
  dayColor?: string;
}

const TYPE_EMOJI: Record<string, string> = {
  flight: "✈️",
  meal: "🍽️",
  lodging_check: "🏨",
  activity: "◇",
  free_time: "⏸",
  note: "📝",
};

const MODE_EMOJI: Record<string, string> = {
  driving: "🚗",
  walking: "🚶",
  uber: "🚙",
  taxi: "🚕",
  bus: "🚌",
  subway: "🚇",
  train: "🚆",
  ferry: "⛴️",
  flight: "✈️",
  shuttle: "🚐",
};

const MODE_LABEL_KEY: Record<string, MessageKey> = {
  walking: "transit.walk",
  driving: "transit.drive",
  taxi: "transit.taxi",
  uber: "transit.uber",
  bus: "transit.bus",
  subway: "transit.subway",
  train: "transit.train",
  ferry: "transit.ferry",
  flight: "transit.flight",
  shuttle: "transit.shuttle",
};

export function ItineraryItem({
  item,
  place,
  index,
  fromPlace,
  toPlace,
  seq,
  dayColor,
}: Props) {
  const { hoveredItemId, selectedItemId, setHoveredItem, setSelectedItem } =
    useUIStore();
  const { t, loc } = useI18n();
  const isHover = hoveredItemId === item.id;
  const isSelected = selectedItemId === item.id;

  const isTransit = item.type === "transit" || item.type === "flight";

  if (isTransit) {
    return (
      <TransitItemRow
        item={item}
        from={fromPlace}
        to={toPlace}
        isHover={isHover}
        isSelected={isSelected}
        onHover={(b) => setHoveredItem(b ? item.id : null)}
        onClick={() => setSelectedItem(isSelected ? null : item.id)}
        index={index}
      />
    );
  }

  // Activity / meal / lodging / free_time
  const start = formatTime(item.time_window?.start ?? null);
  const end = formatTime(item.time_window?.end ?? null);
  const cost =
    item.cost_total != null
      ? formatCurrency(item.cost_total)
      : item.cost_estimate_per_person != null
        ? `${formatCurrency(item.cost_estimate_per_person)}${t("unit.perPerson")}`
        : "";
  const emoji = item.icon ?? TYPE_EMOJI[item.type] ?? "◇";

  return (
    <div
      onMouseEnter={() => setHoveredItem(item.id)}
      onMouseLeave={() => setHoveredItem(null)}
      onClick={() => setSelectedItem(isSelected ? null : item.id)}
      className={cn(
        "group flex items-start gap-3 rounded-md p-2 transition-colors cursor-pointer",
        isHover && "bg-zinc-100 dark:bg-zinc-800",
        isSelected && "ring-1 ring-blue-500 bg-blue-50 dark:bg-blue-950",
      )}
      style={{ animationDelay: `${index * 30}ms` }}
    >
      <div className="mt-0.5 w-12 shrink-0 text-xs text-zinc-500 tabular-nums">
        {start ? (
          <>
            <div className="font-medium text-zinc-700 dark:text-zinc-200">
              {start}
            </div>
            {end && <div className="text-zinc-400">{end}</div>}
          </>
        ) : (
          <span className="text-zinc-400">{emoji}</span>
        )}
      </div>
      <div className="flex-1 min-w-0">
        <div className="flex items-center gap-2">
          {seq != null && (
            <span
              className="inline-flex items-center justify-center shrink-0 w-5 h-5 rounded-full text-[10px] font-bold text-white tabular-nums ring-1 ring-white dark:ring-zinc-900"
              style={{ background: dayColor ?? "#737373" }}
              aria-label={t("a11y.stop", { n: seq })}
            >
              {seq}
            </span>
          )}
          <span className="text-base leading-none">{emoji}</span>
          <h4 className="font-medium text-sm text-zinc-900 dark:text-zinc-100 truncate">
            {loc(item.title, item.title_en)}
          </h4>
        </div>
        <BagLabel item={item} />
        {place && (
          <div className="text-xs text-zinc-500 truncate">
            {loc(place.name, place.name_en)}
            {place.rating != null && (
              <span className="ml-2 text-amber-600">
                ★ {place.rating.toFixed(1)}
              </span>
            )}
          </div>
        )}
        {item.notes && (
          <p className="text-xs text-zinc-500 mt-1 line-clamp-2">
            {loc(item.notes, item.notes_en)}
          </p>
        )}
        <div className="flex items-center gap-2 mt-1 flex-wrap">
          {cost && (
            <span className="text-xs text-zinc-600 dark:text-zinc-300 font-medium">
              {cost}
            </span>
          )}
          {item.tags.includes("must-book") && (
            <span className="text-xs px-1.5 py-0.5 rounded bg-orange-100 text-orange-800 dark:bg-orange-900 dark:text-orange-200">
              {t("tag.mustBook")}
            </span>
          )}
          {item.tags.includes("anchor") && (
            <span className="text-xs px-1.5 py-0.5 rounded bg-blue-100 text-blue-800 dark:bg-blue-900 dark:text-blue-200">
              {t("tag.anchor")}
            </span>
          )}
          {item.tags.includes("splurge") && (
            <span className="text-xs px-1.5 py-0.5 rounded bg-purple-100 text-purple-800 dark:bg-purple-900 dark:text-purple-200">
              {t("tag.splurge")}
            </span>
          )}
          {item.booking_url && (
            <a
              href={item.booking_url}
              target="_blank"
              rel="noopener noreferrer"
              className={cn(
                "text-xs hover:underline",
                item.tags.includes("must-book")
                  ? "px-1.5 py-0.5 rounded bg-orange-600 text-white hover:bg-orange-700 font-medium"
                  : "text-blue-600",
              )}
              onClick={(e) => e.stopPropagation()}
            >
              {item.tags.includes("must-book")
                ? t("action.bookNow")
                : t("action.book")}
            </a>
          )}
        </div>
      </div>
    </div>
  );
}

interface TransitItemRowProps {
  item: Item;
  from?: Place;
  to?: Place;
  isHover: boolean;
  isSelected: boolean;
  onHover: (h: boolean) => void;
  onClick: () => void;
  index: number;
}

function TransitItemRow({
  item,
  from,
  to,
  isHover,
  isSelected,
  onHover,
  onClick,
  index,
}: TransitItemRowProps) {
  const { t, loc } = useI18n();
  const start = formatTime(item.time_window?.start ?? null);
  const arrival = formatTime(item.time_window?.end ?? null);
  const dateSuffix =
    item.scheduled_start &&
    item.scheduled_end &&
    item.scheduled_end.slice(0, 10) !== item.scheduled_start.slice(0, 10)
      ? " (" + item.scheduled_end.slice(5, 10) + ")"
      : "";
  const isFlight = item.type === "flight";
  const emoji =
    MODE_EMOJI[item.mode ?? (isFlight ? "flight" : "driving")] ?? "🚗";

  if (isFlight) {
    const depTz =
      item.dep_timezone?.split("/").pop() ??
      from?.timezone?.split("/").pop() ??
      "";
    const arrTz =
      item.arr_timezone?.split("/").pop() ??
      to?.timezone?.split("/").pop() ??
      "";
    const dep = formatTime(item.time_window?.start ?? null);
    const arr = formatTime(item.time_window?.end ?? null);
    const via = item.tags
      .filter((t) => t.startsWith("via:"))
      .map((t) => t.split(":")[1]);
    const fromIata = (from?.id ?? "").replace("-airport", "").toUpperCase();
    const toIata = (to?.id ?? "").replace("-airport", "").toUpperCase();
    const route = [fromIata, ...via, toIata].filter(Boolean).join(" → ");
    return (
      <div
        onMouseEnter={() => onHover(true)}
        onMouseLeave={() => onHover(false)}
        onClick={onClick}
        className={cn(
          "flex items-start gap-3 rounded-md p-2 cursor-pointer border border-dashed transition-colors",
          "border-sky-300 dark:border-sky-700 bg-sky-50/50 dark:bg-sky-950/30",
          isHover && "bg-sky-100/60 dark:bg-sky-900/40",
          isSelected && "ring-1 ring-sky-500",
        )}
        style={{ animationDelay: `${index * 30}ms` }}
      >
        <div className="mt-0.5 w-12 shrink-0 text-xs text-zinc-500 tabular-nums">
          {dep}
        </div>
        <div className="flex-1 min-w-0">
          <div className="flex items-baseline gap-2">
            <span className="text-base">{emoji}</span>
            <h4 className="font-medium text-sm text-zinc-900 dark:text-zinc-100 truncate">
              {route}
            </h4>
          </div>
          <div className="text-xs text-zinc-600 dark:text-zinc-300 mt-0.5 flex items-center flex-wrap gap-x-1.5">
            {item.vehicle_id && (
              <span
                className="inline-flex items-center px-1.5 py-0.5 rounded bg-sky-100 dark:bg-sky-900/50 text-sky-800 dark:text-sky-200 font-mono text-[10px] font-semibold tracking-wider"
                title={t("flight.number")}
              >
                {item.vehicle_id}
              </span>
            )}
            {item.carrier && <span>{item.carrier}</span>}
            <span className="text-zinc-400">·</span>
            <span>{formatDuration(item.duration_seconds ?? null)}</span>
            {arr && (
              <>
                <span className="text-zinc-400">·</span>
                <span className="text-zinc-500">{t("flight.depart")}</span>
                <span className="font-medium">
                  {dep} {depTz}
                </span>
                <span className="text-zinc-500">→ {t("flight.arrive")}</span>
                <span className="font-medium">
                  {arr}
                  {dateSuffix} {arrTz}
                </span>
              </>
            )}
          </div>
          <BagLabel item={item} />
          {item.notes && (
            <p className="text-xs text-zinc-500 mt-1 line-clamp-2">
              {loc(item.notes, item.notes_en)}
            </p>
          )}
          {item.cost_total != null && (
            <span className="text-xs text-zinc-600 dark:text-zinc-300 font-medium mt-1 inline-block">
              {formatCurrency(item.cost_total)}
            </span>
          )}
        </div>
      </div>
    );
  }

  return (
    <div
      onMouseEnter={() => onHover(true)}
      onMouseLeave={() => onHover(false)}
      onClick={onClick}
      className={cn(
        "flex items-center gap-3 px-2 py-1 ml-12 text-xs text-zinc-600 dark:text-zinc-400 cursor-pointer",
        "border-l border-dashed border-zinc-300 dark:border-zinc-700",
        isHover && "text-zinc-900 dark:text-zinc-100",
        isSelected && "text-blue-600 dark:text-blue-400",
      )}
      style={{ animationDelay: `${index * 30}ms` }}
    >
      <span className="text-sm">{emoji}</span>
      <span className="flex-1 min-w-0 break-words">
        <span className="font-medium tabular-nums">
          {start && start + (arrival ? "–" + arrival + dateSuffix : "") + " · "}
          {item.vehicle_id && item.vehicle_id + " · "}
        </span>
        {item.mode
          ? MODE_LABEL_KEY[item.mode]
            ? t(MODE_LABEL_KEY[item.mode])
            : item.mode
          : t("transit.transit")}{" "}
        {loc(from?.name, from?.name_en).split(" (")[0]} →{" "}
        {loc(to?.name, to?.name_en).split(" (")[0]}
        <BagLabel item={item} />
      </span>
      {item.duration_seconds != null && (
        <span className="font-medium tabular-nums">
          {formatDuration(item.duration_seconds)}
        </span>
      )}
    </div>
  );
}
