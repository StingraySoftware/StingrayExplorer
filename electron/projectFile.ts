import path from 'node:path';

/** File associations may suggest a local project to the native picker, never grant access. */
export function projectFileHint(value: unknown): string | undefined {
  if (typeof value !== 'string' || Array.from(value).some((char) => char.charCodeAt(0) < 32) || !path.isAbsolute(value) ||
      /^[\\/]{2}/.test(value) || path.extname(value).toLowerCase() !== '.srproj') return;
  return value;
}

export function projectArgument(argv: string[]): string | undefined {
  return argv.slice(1).find((arg) => projectFileHint(arg) !== undefined);
}
