import path from 'node:path';
import { pathToFileURL } from 'node:url';

type RendererEntry =
  | { kind: 'packaged'; filePath: string; url: string }
  | { kind: 'development'; url: string };

/** A shipped app always loads its own renderer, regardless of inherited dev settings. */
export function rendererEntry(
  isPackaged: boolean,
  mainDirectory: string,
  developmentUrl?: string
): RendererEntry {
  if (isPackaged) {
    const filePath = path.resolve(mainDirectory, '../dist/index.html');
    return { kind: 'packaged', filePath, url: pathToFileURL(filePath).toString() };
  }
  return { kind: 'development', url: developmentUrl || 'http://localhost:5173' };
}
