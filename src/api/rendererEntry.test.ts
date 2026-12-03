import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';
import { rendererEntry } from '../../electron/rendererEntry';

describe('packaged renderer entry', () => {
  it('ignores a development renderer URL for the shipped application', () => {
    const application = path.resolve('test-applications', 'Stingray Explorer.app', 'Contents', 'Resources', 'app.asar');
    const entry = rendererEntry(true, path.join(application, 'dist-electron'), 'http://127.0.0.1:1/foreign-renderer');
    expect(entry.kind).toBe('packaged');
    expect(new URL(entry.url).protocol).toBe('file:');
    expect(fileURLToPath(entry.url)).toBe(path.join(application, 'dist', 'index.html'));
    expect(entry).toHaveProperty('filePath', path.join(application, 'dist', 'index.html'));
  });

  it('encodes spaces and URL delimiters in the shipped entry rather than changing its authority', () => {
    const directory = path.resolve('/tmp', 'Stingray #beta.app', 'dist-electron');
    const entry = rendererEntry(true, directory, 'https://foreign.invalid/');
    const url = new URL(entry.url);
    expect(url.protocol).toBe('file:');
    expect(url.host).toBe('');
    expect(url.hash).toBe('');
    expect(url.pathname).toContain('%23beta.app');
  });

  it('keeps a configured development server available only for a source checkout', () => {
    expect(rendererEntry(false, '/checkout/dist-electron', 'http://localhost:5174')).toEqual({
      kind: 'development', url: 'http://localhost:5174',
    });
  });

  it('uses the existing default server when a source checkout has no configured URL', () => {
    expect(rendererEntry(false, '/checkout/dist-electron')).toEqual({
      kind: 'development', url: 'http://localhost:5173',
    });
  });
});
