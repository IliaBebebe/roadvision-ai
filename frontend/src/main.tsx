import { useCallback, useEffect, useMemo, useState } from 'react';
import { createRoot } from 'react-dom/client';
import {
  classes, dateText, durationText, errorText, hasPosition, request, reviewLabels, tripLabels, useResource,
} from './api';
import type { Observation, Track, Trip, TripSource } from './api';
import { QueryLink, TripSourceSelect, urlWithQuery, uuidFromQuery } from './navigation';
import type { ChangeQuery, QueryChanges } from './navigation';
import { Defects } from './Defects';
import { ObservationPanel } from './ObservationPanel';
import { Overview } from './Overview';
import { ReviewQueue } from './ReviewQueue';
import { TripAnalysis } from './TripAnalysis';
import { TripMap } from './TripMap';
import './styles.css';

const API = '/api/v1';
const rexId = import.meta.env.VITE_ROADVISION_REX_ID === '1';
const pageSize = 20;
const noObservations: Observation[] = [];
const pages = { overview: 'Обзор', surveys: 'Обследования', queue: 'Проверка', defects: 'Дефекты' };
const stages: Record<string, string> = {
  extracting: 'Распаковка архива', ready_for_detection: 'Ожидает детектора', detecting: 'Анализ видео',
};
const processingErrors: Record<string, string> = {
  archive_extraction_failed: 'Не удалось извлечь файлы поездки.',
  detection_failed: 'Не удалось обработать видео.',
};

function Login({ onLogin }: { onLogin: (token: string) => void }) {
  const [token, setToken] = useState('');
  const [error, setError] = useState('');
  const [pending, setPending] = useState(false);

  return <main id="main" className="entry" tabIndex={-1}>
    <section className="pane login" aria-labelledby="login-title">
      <h1 id="login-title">Обследования дорог</h1>
      <p className="muted">Введите токен локального сервера, чтобы открыть поездки и проверку наблюдений.</p>
      <form onSubmit={async event => {
        event.preventDefault();
        if (!token.trim() || pending) return;
        setPending(true);
        setError('');
        try {
          await request(token.trim(), `${API}/trips?limit=1`);
          onLogin(token.trim());
        } catch (error) {
          setError(errorText(error));
          setPending(false);
        }
      }}>
        <label className="field" htmlFor="server-token">Токен сервера</label>
        <input id="server-token" type="password" autoComplete="off" required value={token} onChange={event => setToken(event.target.value)} />
        {error && <p className="error" role="alert">{error}</p>}
        <button className="primary" type="submit" disabled={pending || !token.trim()}>{pending ? 'Подключаемся…' : 'Открыть обследования'}</button>
      </form>
    </section>
  </main>;
}

function TripStatus({ trip }: { trip: Trip }) {
  return <section className="trip-status" aria-label="Статус поездки">
    <div className="facts-inline">
      <span className="tag" role="status">{tripLabels[trip.status]}</span>
      {trip.synthetic && <span className="tag test-tag">Тестовая поездка</span>}
      <span>{trip.device_model}</span>
      <span>{durationText(trip.duration_ms)}</span>
      <span>Точки GPS: {trip.gps_points_count}</span>
    </div>
    {(trip.status === 'QUEUED' || trip.status === 'PROCESSING') && <div className="progress-row">
      <span>{stages[trip.stage] ?? 'Обработка поездки'}</span>
      {trip.status === 'PROCESSING' && <>
        <progress aria-label="Прогресс обработки поездки" max={100} value={trip.progress} /><span>{trip.progress}%</span>
      </>}
    </div>}
    {trip.error_code && <p className="error" role="status">{processingErrors[trip.error_code] ?? 'Ошибка обработки.'} Код {trip.error_code}.</p>}
  </section>;
}

function ObservationList({ title, items, selected, onSelect }: {
  title: string; items: Observation[]; selected: string | null; onSelect: (id: string) => void;
}) {
  if (items.length === 0) return null;
  return <section className="finding-group" aria-label={title}>
    <h3>{title} ({items.length})</h3>
    <ul className="item-list">
      {items.map(item => <li key={item.id}>
        <button type="button" className="finding-row" aria-pressed={selected === item.id} onClick={() => onSelect(item.id)}>
          <span className="class-code">{item.class_code}</span>
          <span><strong>{classes[item.class_code]}</strong><small>{reviewLabels[item.review_status] ?? item.review_status}</small>
            {!item.active && <small>Предыдущий прогон</small>}</span>
          <span className="muted time-value">{durationText(item.best_pts_us / 1000)}</span>
        </button>
      </li>)}
    </ul>
  </section>;
}

function Workspace({ token, source, query, changeQuery }: {
  token: string; source: TripSource; query: URLSearchParams; changeQuery: ChangeQuery;
}) {
  const [refresh, setRefresh] = useState(0);
  const [reviewRevision, setReviewRevision] = useState(0);
  const [deletion, setDeletion] = useState<{ tripId: string; message: string } | null>(null);
  const requestedPage = Number(query.get('page') ?? '1');
  const page = Number.isSafeInteger(requestedPage) && requestedPage >= 1 && requestedPage <= 1_000_000 ? requestedPage : 1;
  const offset = (page - 1) * pageSize;
  const list = useResource<Trip[]>(token, `${API}/trips?source=${source}&limit=${pageSize + 1}&offset=${offset}`, refresh, true);
  const availableTrips = list.data?.filter(item => item.trip_id !== deletion?.tripId);
  const tripId = uuidFromQuery(query, 'trip') ?? availableTrips?.[0]?.trip_id;
  const selected = uuidFromQuery(query, 'observation');
  const requestedClass = query.get('class') ?? '';
  const requestedStatus = query.get('review') ?? '';
  const classFilter = Object.hasOwn(classes, requestedClass) ? requestedClass : '';
  const statusFilter = Object.hasOwn(reviewLabels, requestedStatus) ? requestedStatus : '';
  const includeHistory = query.get('history') === '1';
  const tripPath = tripId ? `${API}/trips/${tripId}` : null;
  const trip = useResource<Trip>(token, tripPath, refresh, true);
  const dataPath = trip.data && tripPath;
  const track = useResource<Track>(token, dataPath ? `${dataPath}/track` : null, refresh);
  const observations = useResource<Observation[]>(token, dataPath ? `${dataPath}/observations?include_history=${includeHistory}` : null,
    `${refresh}:${reviewRevision}:${trip.data?.status ?? ''}:${trip.data?.active_run_id ?? ''}`);

  useEffect(() => {
    if (tripId && !uuidFromQuery(query, 'trip')) changeQuery({ trip: tripId, observation: null }, true);
  }, [tripId, query, changeQuery]);

  const all = observations.data ?? noObservations;
  const visible = useMemo(() => all.filter(item =>
    (!classFilter || item.class_code === classFilter) && (!statusFilter || item.review_status === statusFilter),
  ), [all, classFilter, statusFilter]);
  const activeObservation = all.some(item => item.id === selected) ? selected : null;
  const outsideSource = trip.data && source !== 'all' && trip.data.synthetic !== (source === 'test');
  const select = useCallback((id: string) => {
    changeQuery({ observation: id });
    document.getElementById('inspection-title')?.focus();
  }, [changeQuery]);
  const refreshWorkspace = () => setRefresh(previous => previous + 1);
  const selectPage = (value: number) => changeQuery({
    page: value > 1 ? String(value) : null, trip: null, observation: null, history: null,
  });

  return <main className="workspace" id="main" tabIndex={-1}>
    <div className="workspace-heading survey-heading">
      <h1>Обследования дорог</h1>
      <div className="overview-controls">
        <TripSourceSelect source={source} changeQuery={changeQuery} />
        <button type="button" onClick={refreshWorkspace}>Обновить</button>
      </div>
    </div>
    {deletion && <p className="pane pane-body" role="status">{deletion.message}</p>}
    <div className="workspace-grid">
      <aside className="pane trips" aria-labelledby="trip-list-title">
        <div className="pane-heading"><h2 id="trip-list-title">Поездки</h2></div>
        {list.error && <div className="pane-body"><p role="alert" className="error">{list.error}</p>
          <button type="button" onClick={refreshWorkspace}>Повторить</button></div>}
        {!list.data && !list.error && <p className="pane-body muted" role="status">Загрузка поездок…</p>}
        {availableTrips?.length === 0 && <p className="pane-body muted" role="status">
          {offset ? 'На этой странице поездок нет.' : source === 'field' ? 'Полевых поездок пока нет.' : 'В этой выборке пока нет поездок.'}
        </p>}
        {Boolean(availableTrips?.length) && <ul className="item-list trip-list">
          {availableTrips?.slice(0, pageSize).map(item => <li key={item.trip_id}>
            <button type="button" aria-pressed={item.trip_id === tripId} onClick={() => {
              if (item.trip_id !== tripId) changeQuery({ trip: item.trip_id, observation: null, history: null });
            }}>
              <time dateTime={item.recorded_at}>{dateText(item.recorded_at)}</time>
              <small>{item.device_model}</small>
              <span className="trip-list-status"><small>{tripLabels[item.status]}</small>{item.synthetic && <small className="test-tag">Тестовая</small>}</span>
            </button>
          </li>)}
        </ul>}
        {(page > 1 || (list.data?.length ?? 0) > pageSize) && <nav className="pager queue-pager" aria-label="Страницы поездок">
          <button type="button" disabled={page <= 1} onClick={() => selectPage(page - 1)}>Назад</button>
          <span>Страница {page}</span>
          <button type="button" disabled={(list.data?.length ?? 0) <= pageSize} onClick={() => selectPage(page + 1)}>Далее</button>
        </nav>}
      </aside>
      <div className="pane survey">
        <section aria-labelledby="map-title">
          <div className="pane-heading">
            <h2 id="map-title">Карта поездки</h2>
            {trip.data && <time dateTime={trip.data.recorded_at}>{dateText(trip.data.recorded_at)}</time>}
          </div>
          {outsideSource && <p className="note">Поездка открыта по ссылке и относится к другой выборке.</p>}
          {trip.data && <TripStatus trip={trip.data} />}
          {trip.error && <p className="pane-body error" role="alert">{trip.error}</p>}
          {trip.error && !trip.data && <div className="pane-body actions">
            <button type="button" onClick={refreshWorkspace}>Повторить</button>
            <button type="button" onClick={() => changeQuery({ trip: null, observation: null, history: null })}>Вернуться к списку</button>
          </div>}
          {trip.data && <TripMap key={`map:${tripId}`} track={track.data} trackError={track.error}
            loadingObservations={!observations.data && !observations.error} observations={all}
            visible={visible} selected={activeObservation} onSelect={select} onRetry={refreshWorkspace} />}
          {tripId && !trip.data && !trip.error && <p className="pane-body muted" role="status">Загрузка поездки…</p>}
          {!tripId && <p className="pane-body muted">
            {list.data && list.data.length === 0 ? 'Здесь появится маршрут выбранной поездки.' : 'Выберите поездку.'}
          </p>}
          {trip.data && <TripAnalysis key={`analysis:${trip.data.trip_id}`} token={token} trip={trip.data} onQueued={refreshWorkspace}
            onDeleted={status => {
              if (!tripId) return;
              setDeletion({ tripId, message: status === 'DELETED' ? 'Поездка удалена.' : 'Очистка файлов поставлена в очередь.' });
              if (new URLSearchParams(location.search).get('trip') === tripId) {
                changeQuery({ trip: null, observation: null, history: null });
              }
              refreshWorkspace();
            }} />}
        </section>
        {trip.data && <section className="observations" aria-labelledby="observation-list-title">
          <div className="pane-heading">
            <h2 id="observation-list-title">Наблюдения</h2>
            {observations.data && <span>{visible.length} из {all.length}</span>}
          </div>
          <div className="pane-body observation-body">
            {trip.data?.active_run_id && <label className="check">
              <input type="checkbox" checked={includeHistory} onChange={event => changeQuery({
                history: event.target.checked ? '1' : null,
                ...(!event.target.checked && all.some(item => item.id === selected && !item.active) ? { observation: null } : {}),
              })} />
              Показать предыдущие прогоны
            </label>}
            {observations.error && <p className="error" role="alert">{observations.error}</p>}
            {!observations.data && !observations.error && <p className="muted" role="status">Загрузка наблюдений…</p>}
            {selected && observations.data && !activeObservation && <div className="actions">
              <p className="muted" role="status">Наблюдение из ссылки отсутствует в текущем списке.</p>
              {!includeHistory && trip.data.active_run_id &&
                <button type="button" onClick={() => changeQuery({ history: '1' })}>Проверить предыдущие прогоны</button>}
              <button type="button" onClick={() => changeQuery({ observation: null })}>Снять выбор</button>
            </div>}
            {observations.data && all.length === 0 && <p className="muted">{trip.data?.status === 'QUEUED' || trip.data?.status === 'PROCESSING' ?
              'Наблюдения появятся по завершении анализа видео.' : 'В этой поездке нет наблюдений.'}</p>}
            {all.length > 0 && <div className="filters">
              <label className="field">Класс
                <select value={classFilter} onChange={event => changeQuery({ class: event.target.value })}>
                  <option value="">Все классы</option>
                  {Object.entries(classes).map(([code, label]) => <option key={code} value={code}>{code} {label}</option>)}
                </select>
              </label>
              <label className="field">Статус проверки
                <select value={statusFilter} onChange={event => changeQuery({ review: event.target.value })}>
                  <option value="">Все статусы</option>
                  {Object.entries(reviewLabels).map(([code, label]) => <option key={code} value={code}>{label}</option>)}
                </select>
              </label>
            </div>}
            {all.length > 0 && visible.length === 0 && <div className="actions">
              <p className="muted" role="status">По выбранным фильтрам наблюдений нет.</p>
              <button type="button" onClick={() => changeQuery({ class: null, review: null })}>Сбросить фильтры</button>
            </div>}
            <ObservationList title="На карте" items={visible.filter(hasPosition)} selected={activeObservation} onSelect={select} />
            <ObservationList title="Без геопривязки" items={visible.filter(item => !hasPosition(item))} selected={activeObservation} onSelect={select} />
          </div>
        </section>}
      </div>
      <ObservationPanel token={token} id={activeObservation} revision={reviewRevision} changeQuery={changeQuery}
        onSaved={() => setReviewRevision(previous => previous + 1)} />
    </div>
  </main>;
}

function App() {
  const [token, setToken] = useState<string | null>(rexId ? '' : null);
  const [query, setQuery] = useState(() => new URLSearchParams(location.search));
  const changeQuery = useCallback((changes: QueryChanges, replace = false) => {
    const next = urlWithQuery(changes);
    if (next.href !== location.href) {
      if (replace) history.replaceState(null, '', next);
      else history.pushState(null, '', next);
      setQuery(next.searchParams);
    }
  }, []);

  useEffect(() => {
    const restore = () => setQuery(new URLSearchParams(location.search));
    window.addEventListener('popstate', restore);
    return () => window.removeEventListener('popstate', restore);
  }, []);

  const view = query.get('view');
  const hasSurveyQuery = ['trip', 'observation', 'class', 'review', 'page'].some(key => query.has(key));
  const page = view && Object.hasOwn(pages, view) ? view : hasSurveyQuery ? 'surveys' : 'overview';
  const requestedSource = query.get('source');
  const source = requestedSource === 'test' || requestedSource === 'all' ? requestedSource : 'field';
  return <>
    <a className="skip" href="#main">К основному содержимому</a>
    <header className="topbar"><div className="topbar-inner">
      <span className="wordmark">RoadVision AI</span>
      {token !== null && <nav className="workspace-nav" aria-label="Разделы RoadVision AI">
        {Object.entries(pages).map(([view, title]) => <QueryLink key={view} changes={{ view }}
          changeQuery={changeQuery} current={view === page}>{title}</QueryLink>)}
      </nav>}
      {token !== null && <button type="button" className="logout" onClick={() => {
        if (rexId) location.assign('https://admin.rexcorp.space/rexid/logout');
        else setToken(null);
      }}>Выйти</button>}
    </div></header>
    {token === null && <Login onLogin={setToken} />}
    {token !== null && page === 'overview' && <Overview token={token} source={source} changeQuery={changeQuery} />}
    {token !== null && page === 'surveys' && <Workspace token={token} source={source} query={query} changeQuery={changeQuery} />}
    {token !== null && page === 'queue' && <ReviewQueue token={token} source={source} query={query} changeQuery={changeQuery} />}
    {token !== null && page === 'defects' && <Defects token={token} source={source} query={query} changeQuery={changeQuery} />}
  </>;
}

createRoot(document.getElementById('root')!).render(<App />);
