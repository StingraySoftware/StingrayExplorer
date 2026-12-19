/**
 * API client for communicating with the Python backend
 */
import { captureBackendEpoch, isBackendEpochCurrent } from './backendEpoch';
import { beginWorkspaceRequest, markWorkspaceChanged } from './workspaceChanges';

/** Identity of a result stored under an output name (services/stored_results.py). */
export interface StoredResultIdentity {
  name: string;
  /** Registered result kind (GET /api/results/kinds). */
  kind: string;
  /** Written when the record is stored; null for records stored before it existed. */
  result_id: string | null;
  backend_session_id: string | null;
  created_at: string | null;
}

export interface ApiResponse<T = unknown> {
  success: boolean;
  data: T | null;
  message: string;
  error: string | null;
  /** Non-fatal scientific advisories, including warnings returned with failures. */
  warnings?: string[];
  /** The record an analysis stored under its output name, beside the unchanged data. */
  stored_result?: StoredResultIdentity;
}

interface HttpErrorFields {
  detail?: unknown;
  message?: string;
  error?: string;
  warnings?: unknown;
}

/** Preserve actionable validation details and scientific advisories on HTTP failures. */
export function apiHttpFailure<T>(status: number, statusText: string, errorData: HttpErrorFields): ApiResponse<T> {
  const validationMessage = Array.isArray(errorData.detail)
    ? errorData.detail
        .map((issue: { loc?: Array<string | number>; msg?: string }) => {
          const field = issue.loc?.slice(1).join('.') || 'request';
          return `${field}: ${issue.msg || 'invalid value'}`;
        })
        .join('; ')
    : typeof errorData.detail === 'string'
      ? errorData.detail
      : null;
  return {
    success: false,
    data: null,
    message: errorData.message || validationMessage || `HTTP error: ${status}`,
    error: errorData.error || validationMessage || statusText,
    warnings: Array.isArray(errorData.warnings)
      ? errorData.warnings.filter(
          (warning: unknown): warning is string => typeof warning === 'string'
        )
      : undefined,
  };
}

class ApiClient {
  private baseUrl: string = 'http://127.0.0.1:8765';
  private port: number = 8765;

  async setPort(port: number): Promise<void> {
    this.port = port;
    this.baseUrl = `http://127.0.0.1:${port}`;
  }

  async getPort(): Promise<number> {
    // Try to get port from Electron IPC
    if (window.electronAPI?.getBackendPort) {
      try {
        const port = await window.electronAPI.getBackendPort();
        if (port && port !== this.port) {
          if (import.meta.env.DEV) console.log(`[ApiClient] Port updated: ${this.port} -> ${port}`);
          await this.setPort(port);
        }
      } catch (error) {
        console.warn('[ApiClient] Failed to get backend port from Electron:', error);
      }
    }
    return this.port;
  }

  async request<T>(
    endpoint: string,
    options: RequestInit = {}
  ): Promise<ApiResponse<T>> {
    const epoch = captureBackendEpoch();
    const obsoleteResponse = (): ApiResponse<T> => ({
      success: false,
      data: null,
      message: epoch.isReady
        ? 'The backend changed while this request was running. Refresh the inputs and try again.'
        : 'The backend is not ready. Wait for it to reconnect before trying again.',
      error: epoch.isReady ? 'backend_session_changed' : 'backend_unavailable',
    });
    if (!isBackendEpochCurrent(epoch)) return obsoleteResponse();
    // Always sync port before request
    await this.getPort();
    if (!isBackendEpochCurrent(epoch)) return obsoleteResponse();
    const url = `${this.baseUrl}${endpoint}`;

    if (import.meta.env.DEV) console.log(`[ApiClient] ${options.method || 'GET'} ${endpoint.split('?')[0]}`);

    const defaultHeaders: Record<string, string> = {
      'Content-Type': 'application/json',
    };

    const config: RequestInit = {
      ...options,
      headers: {
        ...defaultHeaders,
        ...options.headers,
      },
    };

    const method = (options.method || 'GET').toUpperCase();
    const isNameValidation = method === 'POST' && endpoint.split('?')[0] === '/api/jobs/check-name';
    // Clearing the in-memory job list does not change saved project data.
    const isHistoryClear = method === 'DELETE' && endpoint.split('?')[0] === '/api/jobs/completed';
    const isWorkspaceRequest = !isHistoryClear && !['GET', 'HEAD', 'OPTIONS'].includes(method) &&
      !endpoint.startsWith('/api/projects/') && !endpoint.includes('selection-preview') && !isNameValidation;
    const finishRequest = isWorkspaceRequest ? beginWorkspaceRequest(epoch.version) : () => undefined;
    try {
      const response = await fetch(url, config);
      if (!isBackendEpochCurrent(epoch)) return obsoleteResponse();

      if (!response.ok) {
        const errorData = await response.json().catch(() => ({}));
        if (!isBackendEpochCurrent(epoch)) return obsoleteResponse();
        console.error(`[ApiClient] HTTP ${response.status}`);
        return apiHttpFailure<T>(response.status, response.statusText, errorData);
      }

      const data = await response.json();
      if (!isBackendEpochCurrent(epoch)) return obsoleteResponse();
      // Background submissions and loads can publish data after the initiating
      // page unmounts. Protect that intent immediately, before status polling.
      // Observing jobs is not an edit: periodic GETs must not invalidate a save
      // captured while those same completed jobs are still listed.
      if (data.success && isWorkspaceRequest && (method === 'DELETE' || /^\/api\/(jobs\/|data\/(load|derived\/))/.test(endpoint))) {
        markWorkspaceChanged('Data workspace changed');
      }
      if (import.meta.env.DEV) console.log(`[ApiClient] Response:`, data.success ? 'success' : 'failed');
      return data;
    } catch (error) {
      if (!isBackendEpochCurrent(epoch)) return obsoleteResponse();
      if (options.signal?.aborted) {
        return { success: false, data: null, error: 'cancelled', message: 'Request cancelled' };
      }
      const errorMessage = error instanceof Error ? error.message : 'Unknown error';
      console.error(`[ApiClient] Fetch error:`, error);
      return {
        success: false,
        data: null,
        message: `Request failed: ${errorMessage}`,
        error: errorMessage,
      };
    } finally {
      finishRequest();
    }
  }

  async get<T>(endpoint: string): Promise<ApiResponse<T>> {
    return this.request<T>(endpoint, { method: 'GET' });
  }

  async post<T>(endpoint: string, data?: unknown, signal?: AbortSignal): Promise<ApiResponse<T>> {
    return this.request<T>(endpoint, {
      method: 'POST',
      ...(signal && { signal }),
      body: data ? JSON.stringify(data) : undefined,
    });
  }

  async delete<T>(endpoint: string): Promise<ApiResponse<T>> {
    return this.request<T>(endpoint, { method: 'DELETE' });
  }

  /** Stream JSON SSE events through Electron's authenticated network session. */
  async *stream<T>(endpoint: string, signal?: AbortSignal): AsyncGenerator<T, void, unknown> {
    const epoch = captureBackendEpoch();
    if (!isBackendEpochCurrent(epoch)) throw new Error('The backend is not ready for streaming.');
    await this.getPort();
    if (!isBackendEpochCurrent(epoch)) return;
    const response = await fetch(`${this.baseUrl}${endpoint}`, {
      method: 'GET',
      headers: { Accept: 'text/event-stream' },
      signal,
    });
    if (!isBackendEpochCurrent(epoch)) {
      await response.body?.cancel();
      return;
    }
    if (!response.ok) {
      throw new Error(`HTTP ${response.status}: ${response.statusText}`);
    }

    const reader = response.body?.getReader();
    if (!reader) throw new Error('No response body available for streaming');

    const decoder = new TextDecoder();
    let buffer = '';
    try {
      while (true) {
        const { done, value } = await reader.read();
        if (!isBackendEpochCurrent(epoch)) return;
        buffer += decoder.decode(value, { stream: !done });
        const events = buffer.split(/\r?\n\r?\n/);
        buffer = events.pop() ?? '';
        for (const event of events) {
          const data = event
            .split(/\r?\n/)
            .filter((line) => line.startsWith('data:'))
            .map((line) => line.slice(5).trimStart())
            .join('\n');
          if (data && isBackendEpochCurrent(epoch)) yield JSON.parse(data) as T;
        }
        if (done) break;
      }

      const finalData = buffer
        .split(/\r?\n/)
        .filter((line) => line.startsWith('data:'))
        .map((line) => line.slice(5).trimStart())
        .join('\n');
      if (finalData && isBackendEpochCurrent(epoch)) yield JSON.parse(finalData) as T;
    } finally {
      if (!isBackendEpochCurrent(epoch)) {
        await reader.cancel().catch(() => undefined);
      }
      reader.releaseLock();
    }
  }

  async healthCheck(): Promise<boolean> {
    try {
      const response = await this.get<{ status: string }>('/health');
      return response.success && response.data?.status === 'healthy';
    } catch {
      return false;
    }
  }
}

// Export singleton instance
export const apiClient = new ApiClient();

export default apiClient;
