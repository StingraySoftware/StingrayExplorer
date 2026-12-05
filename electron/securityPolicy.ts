/**
 * Process-wide security decisions for the Electron shell. Kept free of
 * Electron imports so the rules can be unit-tested directly.
 */

/** Schemes the operating system may be asked to open on the renderer's behalf. */
const EXTERNAL_SCHEMES = new Set(['https:', 'mailto:']);

/**
 * Return true only for URLs that are safe to hand to the operating system.
 *
 * shell.openExternal launches whatever application is registered for the
 * scheme, so file:, smb:, custom protocol handlers and even plain http: are
 * refused. Every link the application opens is an https documentation or
 * repository page.
 */
export function isAllowedExternalUrl(url: unknown): url is string {
  if (typeof url !== 'string' || url.length > 2048) return false;
  try {
    const parsed = new URL(url);
    if (!EXTERNAL_SCHEMES.has(parsed.protocol)) return false;
    if (parsed.protocol === 'https:') return parsed.hostname !== '' && parsed.username === '' && parsed.password === '';
    return true;
  } catch {
    return false;
  }
}

/** Environment variable that re-enables DevTools in a packaged build for support. */
export const DEVTOOLS_OVERRIDE_VARIABLE = 'STINGRAY_EXPLORER_DEVTOOLS';

/**
 * DevTools are available in development and, in a packaged build, only when
 * the user started the application with STINGRAY_EXPLORER_DEVTOOLS=1.
 */
export function devToolsAllowed(isPackaged: boolean, env: NodeJS.ProcessEnv = process.env): boolean {
  return !isPackaged || env[DEVTOOLS_OVERRIDE_VARIABLE] === '1';
}
