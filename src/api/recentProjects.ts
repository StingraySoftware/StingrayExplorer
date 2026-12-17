const key = 'stingray:recent-projects:v1';
const limit = 10;

/** Paths are picker hints only. Grants must never be persisted or reconstructed. */
export function recentProjects(): string[] {
  try {
    const paths: unknown = JSON.parse(localStorage.getItem(key) ?? '[]');
    if (!Array.isArray(paths)) return [];
    return [...new Set(paths.filter((value): value is string =>
      typeof value === 'string' && !value.includes('\0') && /\.srproj$/i.test(value)
    ))].slice(0, limit);
  } catch {
    return [];
  }
}

export function rememberProject(path: string): void {
  if (!/\.srproj$/i.test(path)) return;
  const paths = [path, ...recentProjects().filter((entry) => entry !== path)].slice(0, limit);
  try { localStorage.setItem(key, JSON.stringify(paths)); }
  catch { /* An unavailable history must not fail the project operation. */ }
}

export function clearRecentProjects(): boolean {
  try { localStorage.removeItem(key); return true; }
  catch { return false; }
}
