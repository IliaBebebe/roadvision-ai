import { useEffect, useRef, useState } from 'react';
import {
  classes, dateText, durationText, errorText, hasPosition, numberText, request, reviewLabels, useResource,
} from './api';
import type { ClassCode, DefectPage, ObservationDetails, ReviewAction, ReviewDraft } from './api';
import { isUuid, QueryLink } from './navigation';
import type { ChangeQuery } from './navigation';

const actionLabel = {
  confirm: 'Подтверждение', reject: 'Отклонение', reclassify: 'Изменение класса',
  link: 'Связывание с дефектом', unlink: 'Отвязка от дефекта',
};
const methodLabel = { interpolated: 'Интерполяция GPS', nearest: 'Ближайшая точка GPS', missing: 'Нет геопривязки' };

function Photo({ token, path, caption }: { token: string; path: string; caption: string }) {
  const [url, setUrl] = useState('');
  const [error, setError] = useState('');
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    let objectUrl: string | undefined;
    request(token, path, { signal: controller.signal }).then(response => response.blob()).then(blob => {
      if (!controller.signal.aborted) {
        objectUrl = URL.createObjectURL(blob);
        setUrl(objectUrl);
      }
    }).catch(error => {
      if (!controller.signal.aborted) setError(errorText(error));
    });
    return () => {
      controller.abort();
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [token, path, retry]);

  return <figure>
    {url && !error ? <a href={url} target="_blank" rel="noopener noreferrer" aria-label={`${caption}: открыть в новом окне`}>
      <img src={url} alt={caption} width={640} height={400} onError={() => setError('Не удалось открыть снимок.')} />
    </a> : <div className="photo-space">
      {error ? <><p role="alert">{error}</p><button type="button" onClick={() => {
        setUrl('');
        setError('');
        setRetry(previous => previous + 1);
      }}>Повторить</button></> : <p>Загрузка снимка…</p>}
    </div>}
    <figcaption>{caption}</figcaption>
  </figure>;
}

function ReviewForm({ token, observation, onSaved, changeQuery }: {
  token: string; observation: ObservationDetails; onSaved: () => void; changeQuery: ChangeQuery;
}) {
  const [comment, setComment] = useState('');
  const [classCode, setClassCode] = useState<ClassCode | ''>('');
  const [linkOpen, setLinkOpen] = useState(false);
  const [target, setTarget] = useState('');
  const [pending, setPending] = useState(false);
  const [feedback, setFeedback] = useState({ message: '', error: '' });
  const lastAttempt = useRef<{ key: string; id: string } | null>(null);
  const inFlight = useRef(false);

  const candidates = useResource<DefectPage>(token, linkOpen && !observation.defect_id && observation.review_status === 'confirmed' ?
    `/api/v1/defects?source=${observation.synthetic ? 'test' : 'field'}&class=${observation.class_code}` : null);

  async function save(action: ReviewAction, defectId: string | null = null) {
    if (inFlight.current || (action === 'reclassify' && !classCode)) return;
    const draft: ReviewDraft = {
      action, class_code: action === 'reclassify' && classCode ? classCode : null, comment: comment.trim() || null, defect_id: defectId,
    };
    const key = JSON.stringify(draft);
    lastAttempt.current = lastAttempt.current?.key === key ? lastAttempt.current : { key, id: crypto.randomUUID() };
    inFlight.current = true;
    setPending(true);
    setFeedback({ message: '', error: '' });
    try {
      await request(token, `/api/v1/observations/${observation.id}/review`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ...draft, request_id: lastAttempt.current.id }),
      });
      lastAttempt.current = null;
      setComment('');
      setClassCode('');
      setTarget('');
      setLinkOpen(false);
      setFeedback({ message: 'Решение сохранено.', error: '' });
      onSaved();
    } catch (error) {
      setFeedback({ message: '', error: errorText(error) });
    } finally {
      inFlight.current = false;
      setPending(false);
    }
  }

  return <section className="review-form" aria-labelledby="review-title">
    <h3 id="review-title">Решение оператора</h3>
    <label className="field">Комментарий <span className="muted">(необязательно)</span>
      <textarea name="comment" rows={2} maxLength={1000} value={comment} disabled={pending} onChange={event => setComment(event.target.value)} />
    </label>
    <div className="actions">
      <button type="button" className="primary" disabled={pending} onClick={() => void save('confirm')}>Подтвердить</button>
      <button type="button" disabled={pending} onClick={() => void save('reject')}>Отклонить</button>
    </div>
    <label className="field">Новый класс
      <select value={classCode === observation.class_code ? '' : classCode} disabled={pending} onChange={event => setClassCode(event.target.value as ClassCode | '')}>
        <option value="">Выберите класс</option>
        {Object.entries(classes).filter(([code]) => code !== observation.class_code).map(([code, label]) =>
          <option key={code} value={code}>{code} {label}</option>)}
      </select>
    </label>
    <button type="button" disabled={pending || !classCode || classCode === observation.class_code} onClick={() => void save('reclassify')}>
      Изменить класс
    </button>
    {observation.review_status === 'confirmed' && <div className="defect-link-controls">
      <h4>Уникальный дефект</h4>
      {observation.defect_id ? <div className="actions">
        <QueryLink changeQuery={changeQuery} changes={{
          view: 'defects', defect: observation.defect_id, defectObservation: observation.id,
          source: observation.synthetic ? 'test' : null, defectClass: null, defectPage: null,
        }}>Открыть дефект</QueryLink>
        <button type="button" disabled={pending} onClick={() => void save('unlink')}>Отвязать</button>
      </div> : <>
        <div className="actions">
          <button type="button" disabled={pending} onClick={() => void save('link')}>Создать дефект</button>
          <button type="button" disabled={pending} aria-expanded={linkOpen} aria-controls="defect-link-target"
            onClick={() => setLinkOpen(open => !open)}>Связать с существующим</button>
        </div>
        <div id="defect-link-target" hidden={!linkOpen}>
          <label className="field">Идентификатор дефекта
            <input name="defect-id" autoComplete="off" spellCheck={false}
              list="defect-candidates" value={target} disabled={pending} onChange={event => setTarget(event.target.value)} />
          </label>
          <datalist id="defect-candidates">
            {candidates.data?.items.map(item => <option key={item.id} value={item.id}
              label={`${item.class_code} ${dateText(item.last_recorded_at)}`} />)}
          </datalist>
          {candidates.error && <p className="error" role="alert">{candidates.error}</p>}
          {candidates.data?.items.length === 0 && <p className="muted">Подходящих дефектов пока нет.</p>}
          <button type="button" disabled={pending || !isUuid(target.trim())} onClick={() => void save('link', target.trim())}>
            Связать наблюдение
          </button>
        </div>
      </>}
    </div>}
    <div className="feedback" role="status">{pending ? 'Сохраняем решение…' : feedback.message}</div>
    {feedback.error && <p className="error" role="alert">{feedback.error} Повторите действие.</p>}
  </section>;
}

export function ObservationPanel({ token, id, revision, onSaved, changeQuery, showTripLink = false }: {
  token: string; id: string | null; revision: number; onSaved: () => void; changeQuery: ChangeQuery; showTripLink?: boolean;
}) {
  const [retry, setRetry] = useState(0);
  const { data: item, error } = useResource<ObservationDetails>(token, id ? `/api/v1/observations/${id}` : null, `${revision}:${retry}`);

  return <aside className="pane inspector" aria-labelledby="inspection-title">
    <div className="pane-heading">
      <h2 id="inspection-title" tabIndex={-1}>Проверка наблюдения</h2>
      {item && showTripLink && <QueryLink className="inspection-trip-link" changeQuery={changeQuery}
        changes={{
          view: 'surveys', trip: item.trip_id, observation: item.id, class: null, review: null, page: null,
          source: item.synthetic ? 'test' : null, history: item.active ? null : '1',
        }}>
        Открыть поездку
      </QueryLink>}
    </div>
    {error && <div className="pane-body"><p className="error" role="alert">{error}</p>
      <button type="button" onClick={() => setRetry(previous => previous + 1)}>Повторить</button></div>}
    {!item && !error && <p className="pane-body muted" role="status">{id ? 'Загрузка наблюдения…' : 'Выберите наблюдение.'}</p>}
    {item && <div className="pane-body inspector-body">
      <div className="finding-title">
        <h3><span className="class-code">{item.class_code}</span> {classes[item.class_code]}</h3>
        <span className="tag">{reviewLabels[item.review_status] ?? item.review_status}</span>
        {!item.active && <span className="tag">Предыдущий прогон</span>}
      </div>
      <div className="photos">
        <Photo key={item.original_image_url} token={token} path={item.original_image_url} caption="Исходный кадр" />
        <Photo key={item.annotated_image_url} token={token} path={item.annotated_image_url} caption="Кадр с разметкой модели" />
      </div>
      <dl className="facts">
        <div><dt>Оценка уверенности модели</dt><dd>{numberText(item.confidence * 100)}%</dd></div>
        <div><dt>Класс модели</dt><dd>{item.detected_class_code}</dd></div>
        <div><dt>PTS кадра</dt><dd>{durationText(item.best_pts_us / 1000)} / {numberText(item.best_pts_us / 1000)} мс</dd></div>
        <div><dt>Кадров в треке</dt><dd>{item.hits}</dd></div>
        <div><dt>Координаты камеры</dt><dd>{hasPosition(item) ? `${item.lat.toFixed(6)}, ${item.lon.toFixed(6)}` : 'Нет геопривязки'}</dd></div>
        {hasPosition(item) && <div><dt>Способ привязки</dt><dd>{methodLabel[item.gps_method]}</dd></div>}
        {item.gps_accuracy_m !== null && <div><dt>Оценка точности GPS</dt><dd>±{numberText(item.gps_accuracy_m)} м</dd></div>}
        {item.gps_time_offset_ms !== null && <div><dt>Смещение до GPS</dt><dd>{numberText(item.gps_time_offset_ms)} мс</dd></div>}
        {item.sync_uncertainty_ms !== null && <div><dt>Погрешность синхронизации</dt><dd>±{numberText(item.sync_uncertainty_ms)} мс</dd></div>}
      </dl>
      <ReviewForm key={item.id} token={token} observation={item} onSaved={onSaved} changeQuery={changeQuery} />
      <section aria-labelledby="history-title">
        <h3 id="history-title">История решений</h3>
        {item.reviews.length === 0 ? <p className="muted">Решений пока нет.</p> : <ol className="review-history">
          {item.reviews.map(event => <li key={event.request_id}>
            <strong>{actionLabel[event.action]}</strong>
            <time dateTime={event.created_at}>{dateText(event.created_at)}</time>
            {event.action !== 'link' && event.action !== 'unlink' &&
              <p>{event.previous_class_code} → {event.class_code}, {reviewLabels[event.previous_status] ?? event.previous_status} → {reviewLabels[event.status]}</p>}
            {event.previous_defect_id !== event.defect_id && <p>
              Дефект <code>{event.previous_defect_id ?? '—'}</code> → <code>{event.defect_id ?? '—'}</code>
            </p>}
            {event.comment && <p className="review-comment">{event.comment}</p>}
          </li>)}
        </ol>}
      </section>
      <details className="identifiers">
        <summary>Идентификатор и версия модели</summary>
        <p>Наблюдение <code>{item.id}</code></p>
        <p>SHA-256 модели <code>{item.model_sha256}</code></p>
      </details>
    </div>}
  </aside>;
}
