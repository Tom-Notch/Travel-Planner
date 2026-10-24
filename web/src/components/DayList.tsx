import { BookingsPanel } from "./BookingsPanel";
import { DayCard } from "./DayCard";
import { PdfExportButton } from "./PdfExportButton";
import { useI18n } from "@/lib/i18n";
import { lodgingForNight } from "@/lib/lodging";
import type { Trip } from "@/lib/types";

interface Props {
  trip: Trip;
}

export function DayList({ trip }: Props) {
  const { tCount, loc } = useI18n();
  return (
    <div className="flex flex-col gap-2 p-3">
      <header className="px-1 pb-2 border-b border-zinc-200 dark:border-zinc-800 mb-1">
        <div className="flex items-start justify-between gap-2">
          <h1 className="min-w-0 text-base font-semibold text-zinc-900 dark:text-zinc-100">
            {loc(trip.metadata.title, trip.metadata.title_en)}
          </h1>
          <PdfExportButton />
        </div>
        <p className="text-xs text-zinc-500 mt-0.5">
          {trip.metadata.start_date} → {trip.metadata.end_date} ·{" "}
          {tCount("traveler", trip.people.length)} ·{" "}
          {loc(
            trip.metadata.primary_destination,
            trip.metadata.primary_destination_en,
          )}
        </p>
      </header>
      <BookingsPanel reservations={trip.reservations} />
      {trip.days.map((day, i) => (
        <DayCard
          key={day.date}
          day={day}
          index={i}
          places={trip.places}
          lodging={lodgingForNight(trip, day.date)}
        />
      ))}
    </div>
  );
}
