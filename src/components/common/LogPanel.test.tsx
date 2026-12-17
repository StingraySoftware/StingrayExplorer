import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import LogPanel from './LogPanel';
import { useLogStore } from '@/store/logStore';
import { useUIStore } from '@/store/uiStore';
import { captureWorkspaceRevision, getWorkspaceChanges, markWorkspaceSaved } from '@/api/workspaceChanges';
import { useWorkspaceState, workspaceSession } from '@/api/workspaceSession';

function AnalysisDraft() {
  const [segmentSize, setSegmentSize] = useWorkspaceState('LogPanelRegression:segmentSize', '16');
  return <input aria-label="Analysis segment size" value={segmentSize} onChange={(event) => setSegmentSize(event.target.value)} />;
}

describe('LogPanel', () => {
  const originalScrollIntoView = Element.prototype.scrollIntoView;

  beforeEach(() => {
    // jsdom does not implement scrolling; the panel auto-scrolls to new logs
    Element.prototype.scrollIntoView = vi.fn();
  });

  afterEach(() => {
    cleanup();
    vi.useRealTimers();
    Element.prototype.scrollIntoView = originalScrollIntoView;
    act(() => {
      useLogStore.getState().clearLogs();
      useLogStore.getState().setSearchFilter('');
      useLogStore.getState().setOpen(false);
    });
  });

  it('renders filtered logs from a selector that builds a new array', () => {
    act(() => {
      useLogStore.getState().setOpen(true);
      useLogStore.getState().addLog({ level: 'info', source: 'python', message: 'Backend ready' });
      useLogStore.getState().addLog({ level: 'error', source: 'frontend', message: 'Plot failed' });
    });

    render(<LogPanel />);
    expect(screen.getByText('Backend ready')).toBeInTheDocument();
    expect(screen.getByText('Plot failed')).toBeInTheDocument();

    act(() => {
      useLogStore.getState().setSearchFilter('plot');
    });
    expect(screen.queryByText('Backend ready')).not.toBeInTheDocument();
    expect(screen.getByText('Plot failed')).toBeInTheDocument();
  });

  function logScroller(container: HTMLElement) {
    const scroller = Array.from(container.querySelectorAll<HTMLElement>('div'))
      .find((element) => getComputedStyle(element).overflow === 'auto');
    expect(scroller).toBeDefined();
    Object.defineProperties(scroller!, {
      scrollHeight: { configurable: true, value: 1200 },
      clientHeight: { configurable: true, value: 200 },
      scrollTop: { configurable: true, writable: true, value: 400 },
    });
    return scroller!;
  }

  function passiveSmoothScroll(container: HTMLElement) {
    const scroller = logScroller(container);
    // Browsers dispatch scroll events during smooth scrolling as well as at
    // its destination. Neither event represents a wheel, pointer or key edit.
    fireEvent.scroll(scroller);
    scroller.scrollTop = 1000;
    fireEvent.scroll(scroller);
  }

  it('keeps a saved workspace clean through intermediate and final passive log scroll events', () => {
    act(() => {
      useLogStore.getState().setOpen(true);
      useLogStore.getState().addLog({ level: 'info', source: 'python', message: 'Backend ready' });
    });
    const { container } = render(<LogPanel />);
    expect(markWorkspaceSaved(captureWorkspaceRevision())).toBe(true);
    const savedWorkspace = workspaceSession();
    passiveSmoothScroll(container);
    // Following can move away from and back to the bottom without changing
    // the saved form/plot state. Those passive transitions are not new work.
    expect(workspaceSession()).toEqual(savedWorkspace);
    expect(getWorkspaceChanges()).toMatchObject({ dirty: false, pending: false });
  });

  it('buffers new logs while collapsed and keeps the captured save valid through reopening and scrolling', () => {
    act(() => {
      useLogStore.getState().setOpen(false);
      useLogStore.getState().addLog({ level: 'info', source: 'python', message: 'Backend ready' });
    });
    const { container } = render(<LogPanel />);
    expect(markWorkspaceSaved(captureWorkspaceRevision())).toBe(true);
    const capturedSave = captureWorkspaceRevision();
    const previousScrollCalls = vi.mocked(Element.prototype.scrollIntoView).mock.calls.length;
    act(() => useLogStore.getState().addLog({
      level: 'info', source: 'python', message: 'Project snapshot written',
    }));
    expect(screen.queryByText('Project snapshot written')).toBeNull();
    expect(screen.getByText('2')).toBeInTheDocument();
    expect(vi.mocked(Element.prototype.scrollIntoView).mock.calls.length).toBe(previousScrollCalls);
    expect(useLogStore.getState().logs.at(-1)?.message).toBe('Project snapshot written');
    act(() => useUIStore.getState().setLogPanelOpen(true));
    expect(screen.getByText('Project snapshot written')).toBeInTheDocument();
    expect(screen.getByRole('region', { name: 'Console entries' })).toHaveAttribute('tabindex', '0');
    passiveSmoothScroll(container);
    fireEvent.click(screen.getByRole('button', { name: 'Toggle console' }));
    expect(useUIStore.getState().logPanelOpen).toBe(false);
    expect(markWorkspaceSaved(capturedSave)).toBe(true);
    expect(getWorkspaceChanges()).toMatchObject({ dirty: false, pending: false });
  });

  it('keeps a captured save valid when an open panel follows a new log through passive scroll events', () => {
    act(() => {
      useLogStore.getState().setOpen(true);
      useLogStore.getState().addLog({ level: 'info', source: 'python', message: 'Backend ready' });
    });
    const { container } = render(<LogPanel />);
    expect(markWorkspaceSaved(captureWorkspaceRevision())).toBe(true);
    const capturedSave = captureWorkspaceRevision();
    const previousScrollCalls = vi.mocked(Element.prototype.scrollIntoView).mock.calls.length;
    act(() => useLogStore.getState().addLog({
      level: 'info', source: 'python', message: 'Project snapshot written',
    }));
    expect(vi.mocked(Element.prototype.scrollIntoView).mock.calls.length).toBeGreaterThan(previousScrollCalls);
    passiveSmoothScroll(container);
    expect(markWorkspaceSaved(capturedSave)).toBe(true);
    expect(getWorkspaceChanges()).toMatchObject({ dirty: false, pending: false });
  });

  it.each(['wheel', 'keyboard', 'pointer'] as const)('preserves a deliberate %s log-scroll preference as an unsaved presentation edit', (intent) => {
    act(() => {
      useLogStore.getState().setOpen(true);
      useLogStore.getState().addLog({ level: 'info', source: 'python', message: 'Backend ready' });
    });
    const { container } = render(<LogPanel />);
    expect(markWorkspaceSaved(captureWorkspaceRevision())).toBe(true);
    const capturedSave = captureWorkspaceRevision();
    const scroller = logScroller(container);
    if (intent === 'wheel') fireEvent.wheel(scroller, { deltaY: -100 });
    else if (intent === 'keyboard') fireEvent.keyDown(scroller, { key: 'PageUp' });
    else fireEvent.pointerDown(scroller, { pointerType: 'mouse' });
    fireEvent.scroll(scroller);
    expect(workspaceSession().fields.$logAutoScroll).toBe(false);
    expect(markWorkspaceSaved(capturedSave)).toBe(false);
    expect(getWorkspaceChanges()).toMatchObject({ dirty: true, pending: false });
  });

  it('expires boundary wheel and keyboard gestures before a later passive scroll can invalidate a save', () => {
    vi.useFakeTimers();
    act(() => {
      useLogStore.getState().setOpen(true);
      useLogStore.getState().addLog({ level: 'info', source: 'python', message: 'Backend ready' });
    });
    const { container } = render(<LogPanel />);
    expect(markWorkspaceSaved(captureWorkspaceRevision())).toBe(true);
    for (const intent of ['wheel', 'keyboard']) {
      const capturedSave = captureWorkspaceRevision();
      const scroller = logScroller(container);
      scroller.scrollTop = 0;
      if (intent === 'wheel') fireEvent.wheel(scroller, { deltaY: -100 });
      else fireEvent.keyDown(scroller, { key: 'Home' });
      // A gesture at the boundary can emit neither scroll nor scrollend.
      // A later layout/following scroll must not inherit that old intent.
      act(() => vi.advanceTimersByTime(300));
      passiveSmoothScroll(container);
      expect(markWorkspaceSaved(capturedSave)).toBe(true);
      expect(getWorkspaceChanges()).toMatchObject({ dirty: false, pending: false });
    }
  });

  it('keeps an actual analysis-input edit unsaved while passive log following occurs during the same save', () => {
    act(() => {
      useLogStore.getState().setOpen(true);
      useLogStore.getState().addLog({ level: 'info', source: 'python', message: 'Backend ready' });
    });
    const { container } = render(<><LogPanel /><AnalysisDraft /></>);
    expect(markWorkspaceSaved(captureWorkspaceRevision())).toBe(true);
    const capturedSave = captureWorkspaceRevision();
    act(() => useLogStore.getState().addLog({
      level: 'info', source: 'python', message: 'Project snapshot written',
    }));
    fireEvent.change(screen.getByRole('textbox', { name: 'Analysis segment size' }), { target: { value: '24' } });
    passiveSmoothScroll(container);
    expect(workspaceSession().fields['LogPanelRegression:segmentSize']).toBe('24');
    expect(markWorkspaceSaved(capturedSave)).toBe(false);
    expect(getWorkspaceChanges()).toMatchObject({ dirty: true, pending: false });
  });
});
