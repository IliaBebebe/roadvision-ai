import { useRef, useState } from 'react';
import { dateText, errorText, request, tripLabels, useResource } from './api';
import type { AnalysisRun, Trip } from './api';

export function TripAnalysis({ token, trip, onQueued, onDeleted }: {
  token: string; trip: Trip; onQueued: () => void; onDeleted: (status: 'DELETED' | 'PENDING') => void;
}) {
  const [open, setOpen] = useState(false);
  const [model, setModel] = useState('');
  const [pending, setPending] = useState(false);
  const [message, setMessage] = useState('');
  const [error, setError] = useState('');
  const attempt = useRef<{ model: string; id: string } | null>(null);
  const deleteDialog = useRef<HTMLDialogElement>(null);
  const api = `/api/v1/trips/${trip.trip_id}`;
  const runs = useResource<AnalysisRun[]>(token, open ? `${api}/runs` : null, `${trip.status}:${trip.active_run_id}`);
  const busy = pending || trip.status === 'QUEUED' || trip.status === 'PROCESSING';

  async function reprocess() {
    if (busy) return;
    const digest = model.trim().toLowerCase();
    if (attempt.current?.model !== digest) attempt.current = { model: digest, id: crypto.randomUUID() };
    setPending(true);
    setError('');
    setMessage('');
    try {
      await request(token, `${api}/reprocess`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ request_id: attempt.current.id, model_sha256: digest || null }),
      });
      attempt.current = null;
      setMessage('Поездка поставлена в очередь.');
      onQueued();
    } catch (error) {
      setError(errorText(error));
    } finally {
      setPending(false);
    }
  }

  async function download(format: 'csv' | 'geojson') {
    setError('');
    try {
      const response = await request(token, `${api}/export?format=${format}`);
      const url = URL.createObjectURL(await response.blob());
      const link = document.createElement('a');
      link.href = url;
      link.download = `trip_${trip.trip_id}.${format}`;
      document.body.append(link);
      link.click();
      link.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (error) {
      setError(errorText(error));
    }
  }

  async function remove() {
    if (pending || trip.status === 'PROCESSING') return;
    setPending(true);
    setError('');
    setMessage('Удаляем поездку…');
    try {
      const response = await request(token, api, { method: 'DELETE' });
      onDeleted((await response.json()).status);
    } catch (error) {
      setError(errorText(error));
      setMessage('');
    } finally {
      setPending(false);
    }
  }

  return <details className="pane-body analysis-tools" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>Прогоны и экспорт</summary>
    <div className="analysis-tools-body">
      <form onSubmit={event => { event.preventDefault(); void reprocess(); }}>
        <label className="field" htmlFor="reprocess-model">SHA-256 модели <span className="muted">(необязательно)</span></label>
        <input id="reprocess-model" name="model-sha256" autoComplete="off" spellCheck={false}
          value={model} onChange={event => setModel(event.target.value)}
          pattern="[A-Fa-f0-9]{64}" aria-describedby="reprocess-help" />
        <p className="muted" id="reprocess-help">Пустое поле использует модель запущенного worker.</p>
        <button type="submit" disabled={busy}>Обработать заново</button>
      </form>
      <div className="actions">
        <button type="button" onClick={() => void download('csv')}>Скачать CSV</button>
        <button type="button" onClick={() => void download('geojson')}>Скачать GeoJSON</button>
      </div>
      {runs.data && runs.data.length > 0 && <ul className="run-list">
        {runs.data.map(run => <li key={run.id}>
          <time dateTime={run.created_at}>{dateText(run.created_at)}</time> {tripLabels[run.status]}
          {run.model_sha256 && <code title={run.model_sha256}>{run.model_sha256.slice(0, 12)}</code>}
          {!run.model_sha256 && run.status === 'QUEUED' && run.requested_model_sha256 &&
            <span>Ожидает модель <code title={run.requested_model_sha256}>{run.requested_model_sha256.slice(0, 12)}</code></span>}
        </li>)}
      </ul>}
      <button type="button" disabled={pending || trip.status === 'PROCESSING'}
        onClick={() => deleteDialog.current?.showModal()}>Удалить поездку</button>
      <dialog ref={deleteDialog} className="delete-dialog" aria-labelledby="delete-title" aria-describedby="delete-description"
        onClose={event => {
          const dialog = event.currentTarget;
          const confirmed = dialog.returnValue === 'delete';
          dialog.returnValue = '';
          if (confirmed) void remove();
        }}>
        <h3 id="delete-title">Удалить поездку?</h3>
        <p id="delete-description">Будут удалены ZIP, маршрут, наблюдения, снимки и решения по всем прогонам поездки.</p>
        <form method="dialog" className="actions">
          <button value="cancel" autoFocus>Отмена</button>
          <button value="delete" className="danger" disabled={trip.status === 'PROCESSING'}>Подтвердить удаление</button>
        </form>
      </dialog>
      <div className="feedback" role="status">{message}</div>
      {(error || runs.error) && <p className="error" role="alert">{error || runs.error}</p>}
    </div>
  </details>;
}
