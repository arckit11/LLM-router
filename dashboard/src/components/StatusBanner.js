'use client';

import { useState, useSyncExternalStore } from 'react';
import { API_URL, setApiKey } from '@/lib/api';
import { getServerStatus, getStatus, subscribe } from '@/lib/status';

export default function StatusBanner() {
  const status = useSyncExternalStore(subscribe, getStatus, getServerStatus);
  const [key, setKey] = useState('');

  if (status.mode === 'live') return null;

  if (status.mode === 'unauthorized') {
    return (
      <form
        className="status-banner status-error"
        onSubmit={(event) => {
          event.preventDefault();
          setApiKey(key);
          window.location.reload();
        }}
      >
        <span>This server needs an API key.</span>
        <input
          type="password"
          className="search-input status-input"
          placeholder="API key"
          aria-label="API key"
          value={key}
          onChange={(event) => setKey(event.target.value)}
        />
        <button type="submit" className="btn btn-primary btn-sm">Connect</button>
      </form>
    );
  }

  const messages = {
    demo: `Demo data. No backend is reachable at ${API_URL}, so nothing on this page is real.`,
    unreachable: `Can't reach the backend at ${API_URL}. Figures shown may be missing or out of date.`,
    error: `The backend returned an error (${status.detail}). Some figures may be missing.`,
  };

  return (
    <div role="status" className={`status-banner ${status.mode === 'demo' ? 'status-demo' : 'status-error'}`}>
      {messages[status.mode]}
    </div>
  );
}
