import { useState } from 'react';
import { classes, dateText, durationText, reviewLabels, useResource } from './api';
import type { ReviewQueuePage, TripSource } from './api';
import { ObservationPanel } from './ObservationPanel';
import { TripSourceSelect, uuidFromQuery } from './navigation';
import type { ChangeQuery } from './navigation';

const pageSize = 20;

export function ReviewQueue({ token, source, query, changeQuery }: {
  token: string; source: TripSource; query: URLSearchParams; changeQuery: ChangeQuery;
}) {
  const [refresh, setRefresh] = useState(0);
  const [revision, setRevision] = useState(0);
  const selected = uuidFromQuery(query, 'queueObservation');
  const requestedPage = Number(query.get('queuePage') ?? '1');
  const page = Number.isSafeInteger(requestedPage) && requestedPage >= 1 && requestedPage <= 1_000_000 ? requestedPage : 1;
  const requestedClass = query.get('queueClass') ?? '';
  const classFilter = Object.hasOwn(classes, requestedClass) ? requestedClass : '';
  const params = new URLSearchParams({ source, limit: String(pageSize), offset: String((page - 1) * pageSize) });
  if (classFilter) params.set('class', classFilter);
  const { data, error } = useResource<ReviewQueuePage>(token, `/api/v1/review-queue?${params}`, `${refresh}:${revision}`, true);

  return <main className="workspace review-workspace" id="main" tabIndex={-1}>
    <div className="workspace-heading overview-heading">
      <h1>Очередь проверки</h1>
      <div className="overview-controls">
        <TripSourceSelect source={source} changeQuery={changeQuery} />
        <label className="field">Класс
          <select value={classFilter} onChange={event => changeQuery({
            queueClass: event.target.value, queuePage: null, queueObservation: null,
          })}>
            <option value="">Все классы</option>
            {Object.entries(classes).map(([code, label]) => <option key={code} value={code}>{code} {label}</option>)}
          </select>
        </label>
        <button type="button" onClick={() => setRefresh(previous => previous + 1)}>{error ? 'Повторить' : 'Обновить'}</button>
      </div>
    </div>
    <div className="review-workspace-grid">
      <section className="pane" aria-labelledby="review-queue-title">
        <div className="pane-heading"><h2 id="review-queue-title">Ожидают проверки</h2></div>
        {error && <p className="pane-body error" role="alert">Не удалось обновить очередь. {error}</p>}
        {!data && !error && <p className="pane-body muted" role="status">Загрузка очереди…</p>}
        {data?.items.length === 0 && <p className="pane-body muted" role="status">
          {page > 1 ? 'На этой странице нет наблюдений.' : 'В этой выборке нет наблюдений, ожидающих проверки.'}
        </p>}
        {data && data.items.length > 0 && <ul className="item-list queue-list">
          {data.items.map(item => <li key={item.id}>
            <button type="button" className="queue-row" aria-pressed={selected === item.id} onClick={() => {
              changeQuery({ queueObservation: item.id });
              document.getElementById('inspection-title')?.focus();
            }}>
              <span className="queue-entry">
                <strong><span className="class-code">{item.class_code}</span> {classes[item.class_code]}</strong>
                <small>{item.device_model} <time dateTime={item.recorded_at}>{dateText(item.recorded_at)}</time></small>
                <small>{reviewLabels[item.review_status]} {item.synthetic && <span className="tag test-tag">Тестовая</span>}</small>
              </span>
              <span className="muted time-value">{durationText(item.best_pts_us / 1000)}</span>
            </button>
          </li>)}
        </ul>}
        {(page > 1 || data?.has_more) && <nav className="pager queue-pager" aria-label="Страницы очереди">
          <button type="button" disabled={page <= 1} onClick={() => changeQuery({ queuePage: page === 2 ? null : String(page - 1), queueObservation: null })}>
            Назад
          </button>
          <span>Страница {page}</span>
          <button type="button" disabled={!data?.has_more} onClick={() => changeQuery({ queuePage: String(page + 1), queueObservation: null })}>
            Далее
          </button>
        </nav>}
      </section>
      <ObservationPanel token={token} id={selected} revision={revision} changeQuery={changeQuery} showTripLink
        onSaved={() => setRevision(previous => previous + 1)} />
    </div>
  </main>;
}
