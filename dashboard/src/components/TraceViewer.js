'use client';

import { useState } from 'react';
import Feedback from '@/components/Feedback';
import { fetchTrace } from '@/lib/api';
import { layoutTrace } from '@/lib/tree';

function SpanDetail({ span }) {
  const [tab, setTab] = useState('prompt');
  const content = tab === 'prompt'
    ? span.prompt || '(No prompt captured)'
    : span.response || '(No response captured)';

  return (
    <div className="span-detail">
      <div className="span-detail-header">
        <span>
          <strong>{span.name || 'observed-fn'}</strong>{' '}
          <span className="span-muted">{span.model}</span>
        </span>
        <span className="span-detail-stats">
          <span>🏎️ {span.latency_ms}ms</span>
          {span.kind !== 'span' && (
            <>
              <span>🎟️ {span.tokens_in || 0} → {span.tokens_out || 0}</span>
              <span style={{ color: 'var(--emerald)' }}>💰 ${(span.cost_usd || 0).toFixed(5)}</span>
            </>
          )}
        </span>
      </div>
      <div style={{ padding: '16px' }}>
        {span.error && (
          <div className="span-error">
            <strong>Error:</strong> {span.error}
          </div>
        )}
        <div className="span-tabs">
          {[['prompt', 'Prompt Messages'], ['response', 'Response Output']].map(([key, label]) => (
            <button
              key={key}
              type="button"
              className={`span-tab ${tab === key ? 'active' : ''}`}
              onClick={() => setTab(key)}
            >
              {label}
            </button>
          ))}
        </div>
        <pre className="span-content">{content}</pre>
      </div>
    </div>
  );
}

export default function TraceViewer({ traceId, spans = [] }) {
  const [isOpen, setIsOpen] = useState(false);
  const [allSpans, setAllSpans] = useState(null);
  const [selectedId, setSelectedId] = useState(null);

  const shown = allSpans || spans;
  const { rows, duration, startedAt } = layoutTrace(shown);

  const totalCost = shown.reduce((acc, s) => acc + (s.cost_usd || 0), 0);
  const modelNames = Array.from(new Set(shown.map((s) => s.model))).filter(Boolean);
  const hasErrors = shown.some((s) => s.error);
  const selected =
    rows.find((row) => row.span.span_id === selectedId)?.span ||
    rows.find((row) => row.span.kind !== 'span')?.span ||
    rows[0]?.span;

  const toggleOpen = () => {
    setIsOpen(!isOpen);
    // A page of results may hold only part of a trace, so fetch all of it.
    if (!isOpen && !allSpans) {
      fetchTrace(traceId)
        .then((result) => result.length && setAllSpans(result))
        .catch(() => {});
    }
  };

  return (
    <div className={`trace-group-card ${hasErrors ? 'has-error' : ''}`} style={{ marginBottom: '16px', border: '1px solid var(--glass-border)', borderRadius: 'var(--radius-lg)', background: 'var(--glass-bg)', overflow: 'hidden' }}>
      <div
        role="button"
        tabIndex={0}
        aria-expanded={isOpen}
        onClick={toggleOpen}
        onKeyDown={(event) => (event.key === 'Enter' || event.key === ' ') && (event.preventDefault(), toggleOpen())}
        style={{ padding: '16px 20px', display: 'flex', alignItems: 'center', justifyContent: 'space-between', cursor: 'pointer', transition: 'background 150ms' }}
        className="trace-header-hover"
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: '16px' }}>
          <span style={{ fontSize: '18px', color: 'var(--text-tertiary)' }}>{isOpen ? '▼' : '▶'}</span>
          <div>
            <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
              <span style={{ fontWeight: '600', fontFamily: 'var(--font-mono)', fontSize: '13px', color: 'var(--cyan)' }}>
                {traceId.substring(0, 8)}...
              </span>
              {rows[0]?.span.name && (
                <span style={{ fontSize: '12px', padding: '2px 8px', borderRadius: 'var(--radius-sm)', background: 'var(--bg-elevated)', color: 'var(--text-secondary)' }}>
                  {rows[0].span.name}
                </span>
              )}
            </div>
            <div style={{ fontSize: '11px', color: 'var(--text-tertiary)', marginTop: '4px' }}>
              {startedAt ? new Date(startedAt).toLocaleString() : ''} · {shown.length} span{shown.length > 1 ? 's' : ''}
            </div>
          </div>
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: '24px', fontSize: '13px' }}>
          <div style={{ display: 'flex', gap: '6px', flexWrap: 'wrap' }}>
            {modelNames.map((m) => (
              <span key={m} style={{ fontSize: '11px', border: '1px solid var(--glass-border)', padding: '2px 6px', borderRadius: 'var(--radius-sm)', color: 'var(--text-secondary)' }}>
                {m}
              </span>
            ))}
          </div>

          <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'flex-end' }}>
            <span style={{ fontWeight: '600', color: 'var(--text-primary)' }}>{duration} ms</span>
            <span style={{ fontSize: '11px', color: 'var(--text-tertiary)' }}>duration</span>
          </div>

          <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'flex-end' }}>
            <span style={{ fontWeight: '600', color: 'var(--emerald)' }}>${totalCost.toFixed(5)}</span>
            <span style={{ fontSize: '11px', color: 'var(--text-tertiary)' }}>cost</span>
          </div>

          {hasErrors && (
            <span className="badge badge-error" style={{ fontSize: '10px' }}>Failed</span>
          )}
        </div>
      </div>

      {isOpen && (
        <div style={{ borderTop: '1px solid var(--glass-border)', background: 'rgba(0,0,0,0.15)', padding: '20px', display: 'flex', flexDirection: 'column', gap: '16px' }}>
          <div className="waterfall">
            {rows.map(({ span, depth, left, width }) => (
              <button
                key={span.id ?? span.span_id}
                type="button"
                className={`waterfall-row ${span === selected ? 'selected' : ''}`}
                onClick={() => setSelectedId(span.span_id)}
              >
                <span className="waterfall-name" style={{ paddingLeft: `${depth * 16}px` }}>
                  {depth > 0 && <span className="span-muted">└ </span>}
                  {span.name || 'observed-fn'}
                </span>
                <span className="waterfall-track">
                  <span
                    className={`waterfall-bar ${span.error ? 'failed' : span.kind === 'span' ? 'group' : ''}`}
                    style={{ left: `${Math.min(left, 99.5)}%`, width: `${Math.max(width, 0.5)}%` }}
                  />
                </span>
                <span className="waterfall-time">{span.latency_ms} ms</span>
              </button>
            ))}
          </div>

          {selected && <SpanDetail key={selected.id ?? selected.span_id} span={selected} />}
          <Feedback traceId={traceId} />
        </div>
      )}
    </div>
  );
}
