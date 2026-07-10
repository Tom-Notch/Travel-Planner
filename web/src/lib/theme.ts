/**
 * Light / dark / system theme. `system` follows the OS via
 * `prefers-color-scheme`; light/dark are explicit overrides. The effective
 * theme is applied by toggling `.dark` on <html> (see globals.css). An inline
 * script in index.astro applies it before first paint to avoid a flash.
 */

export type Theme = "system" | "light" | "dark";

export const THEMES: readonly Theme[] = ["light", "system", "dark"] as const;

const STORAGE_KEY = "tp.theme";

export function isTheme(value: unknown): value is Theme {
  return value === "system" || value === "light" || value === "dark";
}

export function detectTheme(): Theme {
  if (typeof window !== "undefined") {
    try {
      const saved = window.localStorage.getItem(STORAGE_KEY);
      if (isTheme(saved)) return saved;
    } catch {
      // ignore — fall back to system
    }
  }
  return "system";
}

function systemPrefersDark(): boolean {
  return (
    typeof window !== "undefined" &&
    typeof window.matchMedia === "function" &&
    window.matchMedia("(prefers-color-scheme: dark)").matches
  );
}

/** Whether the given theme resolves to dark right now. */
export function resolveDark(theme: Theme): boolean {
  return theme === "dark" || (theme === "system" && systemPrefersDark());
}

/** Toggle the `.dark` class on <html> for the given theme. */
export function applyThemeClass(theme: Theme): void {
  if (typeof document === "undefined") return;
  document.documentElement.classList.toggle("dark", resolveDark(theme));
}

export function persistTheme(theme: Theme): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(STORAGE_KEY, theme);
  } catch {
    // best-effort
  }
}

/**
 * Keep the applied theme in sync with the OS while `getTheme()` is "system".
 * Returns an unsubscribe function.
 */
export function watchSystemTheme(getTheme: () => Theme): () => void {
  if (
    typeof window === "undefined" ||
    typeof window.matchMedia !== "function"
  ) {
    return () => {};
  }
  const mql = window.matchMedia("(prefers-color-scheme: dark)");
  const onChange = () => {
    if (getTheme() === "system") applyThemeClass("system");
  };
  mql.addEventListener("change", onChange);
  return () => mql.removeEventListener("change", onChange);
}
