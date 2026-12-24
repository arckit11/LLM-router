'use client';

import { useEffect, useState } from 'react';
import { fetchScores, postScore } from '@/lib/api';

export default function Feedback({ traceId }) {
  const [scores, setScores] = useState([]);
  const [comment, setComment] = useState('');
  const [saving, setSaving] = useState(false);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let active = true;
    fetchScores(traceId)
      .then((result) => active && setScores(result))
      .catch(() => active && setFailed(true));
    return () => { active = false; };
  }, [traceId]);

  const rate = async (value) => {
    setSaving(true);
    setFailed(false);
    try {
      const saved = await postScore(traceId, {
        name: 'user-feedback',
        value,
        comment: comment.trim() || null,
      });
      setScores((previous) => [...previous, saved]);
      setComment('');
    } catch {
      setFailed(true);
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="feedback">
      <span className="feedback-title">Feedback</span>
      {scores.map((score) => (
        <span key={score.id} className="feedback-score" title={score.comment || undefined}>
          {score.name}: <strong>{score.value}</strong>
          {score.comment ? ` — ${score.comment}` : ''}
        </span>
      ))}
      <input
        type="text"
        className="search-input feedback-comment"
        placeholder="Comment (optional)"
        aria-label="Feedback comment"
        maxLength={2000}
        value={comment}
        onChange={(event) => setComment(event.target.value)}
      />
      <button type="button" className="btn btn-secondary btn-sm" disabled={saving} onClick={() => rate(1)} aria-label="Good response">👍</button>
      <button type="button" className="btn btn-secondary btn-sm" disabled={saving} onClick={() => rate(0)} aria-label="Bad response">👎</button>
      {failed && <span style={{ color: 'var(--rose)' }}>Could not reach feedback storage.</span>}
    </div>
  );
}
