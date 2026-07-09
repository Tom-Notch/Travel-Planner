import { clsx, type ClassValue } from "clsx";
import { twMerge } from "tailwind-merge";

import { bcp47, getCurrentLocale, type Locale } from "@/lib/i18n/locale";

export function cn(...inputs: ClassValue[]): string {
  return twMerge(clsx(inputs));
}

const DAY_COLORS = [
  "#ef4444", // red-500
  "#f97316", // orange-500
  "#eab308", // yellow-500
  "#22c55e", // green-500
  "#06b6d4", // cyan-500
  "#3b82f6", // blue-500
  "#8b5cf6", // violet-500
  "#ec4899", // pink-500
  "#14b8a6", // teal-500
  "#a855f7", // purple-500
  "#f59e0b", // amber-500
  "#10b981", // emerald-500
];

export function colorForDay(index: number): string {
  return DAY_COLORS[index % DAY_COLORS.length] ?? "#3b82f6";
}

export function formatTime(t: string | null | undefined): string {
  if (!t) return "";
  // "HH:MM:SS" → "HH:MM"
  return t.slice(0, 5);
}

export function formatDuration(
  seconds: number | null | undefined,
  locale: Locale = getCurrentLocale(),
): string {
  if (!seconds || seconds < 0) return "";
  const m = Math.round(seconds / 60);
  if (locale === "zh") {
    if (m < 60) return `${m}分钟`;
    const h = Math.floor(m / 60);
    const rest = m % 60;
    return rest === 0 ? `${h}小时` : `${h}小时${rest}分`;
  }
  if (m < 60) return `${m} min`;
  const h = Math.floor(m / 60);
  const rest = m % 60;
  return rest === 0 ? `${h}h` : `${h}h ${rest}m`;
}

export function formatDate(
  iso: string,
  locale: Locale = getCurrentLocale(),
): { weekday: string; monthDay: string } {
  const d = new Date(iso + "T12:00:00");
  const tag = bcp47(locale);
  return {
    weekday: d.toLocaleDateString(tag, { weekday: "short" }),
    monthDay: d.toLocaleDateString(tag, { month: "short", day: "numeric" }),
  };
}

export function formatCurrency(
  amount: number | null | undefined,
  ccy = "USD",
  locale: Locale = getCurrentLocale(),
): string {
  if (amount == null) return "";
  return new Intl.NumberFormat(bcp47(locale), {
    style: "currency",
    currency: ccy,
    maximumFractionDigits: 0,
  }).format(amount);
}
