import React, { useCallback, useEffect, useRef, useState } from 'react';
import './Toast.css';

export const DEFAULT_TOAST_DURATION_MS = 3500;

/**
 * Shared temporary-notification state for the whole frontend.
 *
 * Future features should use this hook instead of creating page-local toast
 * state/timers. The visual component is ToastHost below.
 */
export function useToast(defaultDuration = DEFAULT_TOAST_DURATION_MS) {
  const [toasts, setToasts] = useState([]);
  const nextIdRef = useRef(0);
  const timersRef = useRef(new Map());

  const dismissToast = useCallback((id) => {
    const timer = timersRef.current.get(id);
    if (timer) {
      window.clearTimeout(timer);
      timersRef.current.delete(id);
    }
    setToasts(prev => prev.filter(toast => toast.id !== id));
  }, []);

  const showToast = useCallback((message, type = 'success', duration = defaultDuration) => {
    const id = `${Date.now()}-${nextIdRef.current++}`;
    const toast = {
      id,
      message: String(message ?? ''),
      type: type === 'error' ? 'error' : 'success',
    };

    setToasts(prev => [...prev, toast]);

    const timer = window.setTimeout(() => {
      timersRef.current.delete(id);
      setToasts(prev => prev.filter(item => item.id !== id));
    }, Math.max(0, Number(duration) || defaultDuration));

    timersRef.current.set(id, timer);
    return id;
  }, [defaultDuration]);

  useEffect(() => () => {
    timersRef.current.forEach(timer => window.clearTimeout(timer));
    timersRef.current.clear();
  }, []);

  return { toasts, showToast, dismissToast };
}

/**
 * One shared toast renderer for HR + Interviewer portals.
 *
 * Rules:
 * - fixed below the navbar, never on top of navigation/logout
 * - small × dismiss button on the left
 * - success/error status indicator
 * - auto-dismiss handled by useToast()
 */
export function ToastHost({ toasts = [], onDismiss }) {
  if (!toasts.length) return null;

  return (
    <div
      className="app-toast-container"
      aria-live="polite"
      aria-relevant="additions"
    >
      {toasts.map(toast => (
        <div
          key={toast.id}
          className={`app-toast app-toast--${toast.type === 'error' ? 'error' : 'success'}`}
          role={toast.type === 'error' ? 'alert' : 'status'}
        >
          <button
            type="button"
            className="app-toast-dismiss"
            onClick={() => onDismiss?.(toast.id)}
            aria-label="Dismiss notification"
            title="Dismiss"
          >
            ×
          </button>

          <span className="app-toast-status-icon" aria-hidden="true">
            {toast.type === 'error' ? '!' : '✓'}
          </span>

          <span className="app-toast-message">
            {toast.message ?? toast.msg ?? ''}
          </span>
        </div>
      ))}
    </div>
  );
}

export default ToastHost;
