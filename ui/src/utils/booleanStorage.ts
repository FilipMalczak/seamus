export function readBooleanStorage(key: string, fallback: boolean): boolean {
  try {
    if (typeof window === "undefined" || !window.localStorage) return fallback;
    const raw = window.localStorage.getItem(key);
    if (raw === null) return fallback;
    return raw !== "false";
  } catch {
    return fallback;
  }
}

export function writeBooleanStorage(key: string, value: boolean): void {
  try {
    if (typeof window !== "undefined" && window.localStorage) {
      window.localStorage.setItem(key, String(value));
    }
  } catch {
    // Ignore storage errors in restricted environments
  }
}
