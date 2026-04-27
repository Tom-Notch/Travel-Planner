import type { Item, Place } from '@/lib/types';
import { cn, formatCurrency, formatTime } from '@/lib/utils';
import { useUIStore } from '@/stores/ui';

interface Props {
  item: Item;
  place: Place | undefined;
  index: number;
}

const TYPE_EMOJI: Record<string, string> = {
  flight: '✈️',
  transit: '🚗',
  meal: '🍽️',
  lodging_check: '🏨',
  activity: '◇',
  free_time: '⏸',
  note: '📝',
};

export function ItineraryItem({ item, place, index }: Props): JSX.Element {
  const { hoveredItemId, selectedItemId, setHoveredItem, setSelectedItem } = useUIStore();
  const isHover = hoveredItemId === item.id;
  const isSelected = selectedItemId === item.id;

  const start = formatTime(item.time_window?.start ?? null);
  const end = formatTime(item.time_window?.end ?? null);
  const cost =
    item.cost_total != null
      ? formatCurrency(item.cost_total)
      : item.cost_estimate_per_person != null
        ? `${formatCurrency(item.cost_estimate_per_person)}/pp`
        : '';
  const emoji = TYPE_EMOJI[item.type] ?? '◇';

  return (
    <div
      onMouseEnter={() => setHoveredItem(item.id)}
      onMouseLeave={() => setHoveredItem(null)}
      onClick={() => setSelectedItem(isSelected ? null : item.id)}
      className={cn(
        'group flex items-start gap-3 rounded-md p-2 transition-colors cursor-pointer',
        isHover && 'bg-zinc-100 dark:bg-zinc-800',
        isSelected && 'ring-1 ring-blue-500 bg-blue-50 dark:bg-blue-950'
      )}
      style={{ animationDelay: `${index * 30}ms` }}
    >
      <div className="mt-0.5 w-12 shrink-0 text-xs text-zinc-500 tabular-nums">
        {start ? (
          <>
            <div className="font-medium text-zinc-700 dark:text-zinc-200">{start}</div>
            {end && <div className="text-zinc-400">{end}</div>}
          </>
        ) : (
          <span className="text-zinc-400">{emoji}</span>
        )}
      </div>
      <div className="flex-1 min-w-0">
        <div className="flex items-baseline gap-2">
          <span className="text-base">{emoji}</span>
          <h4 className="font-medium text-sm text-zinc-900 dark:text-zinc-100 truncate">
            {item.title}
          </h4>
        </div>
        {place && (
          <div className="text-xs text-zinc-500 truncate">
            {place.name}
            {place.rating != null && (
              <span className="ml-2 text-amber-600">★ {place.rating.toFixed(1)}</span>
            )}
          </div>
        )}
        {item.notes && (
          <p className="text-xs text-zinc-500 mt-1 line-clamp-2">{item.notes}</p>
        )}
        <div className="flex items-center gap-2 mt-1">
          {cost && (
            <span className="text-xs text-zinc-600 dark:text-zinc-300 font-medium">
              {cost}
            </span>
          )}
          {item.tags.includes('must-book') && (
            <span className="text-xs px-1.5 py-0.5 rounded bg-orange-100 text-orange-800 dark:bg-orange-900 dark:text-orange-200">
              must-book
            </span>
          )}
          {item.tags.includes('anchor') && (
            <span className="text-xs px-1.5 py-0.5 rounded bg-blue-100 text-blue-800 dark:bg-blue-900 dark:text-blue-200">
              anchor
            </span>
          )}
          {item.tags.includes('splurge') && (
            <span className="text-xs px-1.5 py-0.5 rounded bg-purple-100 text-purple-800 dark:bg-purple-900 dark:text-purple-200">
              splurge
            </span>
          )}
          {item.booking_url && (
            <a
              href={item.booking_url}
              target="_blank"
              rel="noopener noreferrer"
              className="text-xs text-blue-600 hover:underline"
              onClick={(e) => e.stopPropagation()}
            >
              book →
            </a>
          )}
        </div>
      </div>
    </div>
  );
}
