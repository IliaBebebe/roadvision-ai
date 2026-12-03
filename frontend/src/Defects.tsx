import { useState } from 'react';
import { classes, dateText, durationText, useResource } from './api';
import type { DefectDetails, DefectPage, TripSource } from './api';
import { ObservationPanel } from './ObservationPanel';
import { TripSourceSelect, uuidFromQuery } from './navigation';
import type { ChangeQuery } from './navigation';

const pageSize = 20;

export function Defects({ token, source, query, changeQuery }: {
  token: string; source: TripSource; query: URLSearchParams; changeQuery: ChangeQuery;
}) {
  const [revision, setRevision] = useState(0);
  const id = uuidFromQuery(query, 'defect');
  const observation = uuidFromQuery(query, 'defectObservation');
  const requestedPage = Number(query.get('defectPage') ?? '1');
  const page = Number.isSafeInteger(requestedPage) && requestedPage >= 1 && requestedPage <= 1_000_000 ? requestedPage : 1;
  const requestedClass = query.get('defectClass') ?? '';
  const classFilter = Object.hasOwn(classes, requestedClass) ? requestedClass : '';
  const params = new URLSearchParams({ source, limit: String(pageSize), offset: String((page - 1) * pageSize) });
  if (classFilter) params.set('class', classFilter);
  const list = useResource<DefectPage>(token, `/api/v1/defects?${params}`, revision, true);
  const detail = useResource<DefectDetails>(token, id ? `/api/v1/defects/${id}` : null, revision, true);
  const selected = detail.data?.observations.find(item => item.id === observation)?.id
    ?? detail.data?.representative_observation_id ?? null;
  const reload = () => setRevision(previous => previous + 1);
  const selectPage = (value: number) => changeQuery({ defectPage: value === 1 ? null : String(value), defect: null, defectObservation: null });

  return <main className="workspace review-workspace" id="main" tabIndex={-1}>
    <div className="workspace-heading overview-heading">
      <h1>Уникальные дефекты</h1>
      <div className="overview-controls">
        <TripSourceSelect source={source} changeQuery={changeQuery} />
        <label className="field">Класс
          <select value={classFilter} onChange={event => changeQuery({
            defectClass: event.target.value, defect: null, defectPage: null, defectObservation: null,
          })}>
            <option value="">Все классы</option>
            {Object.entries(classes).map(([value, name]) => <option key={value} value={value}>{value} {name}</option>)}
          </select>
        </label>
        <button type="button" onClick={reload}>{list.error || detail.error ? 'Повторить' : 'Обновить'}</button>
      </div>
    </div>
    <div className="review-workspace-grid">
      <div className="defect-catalog">
        <section className="pane" aria-labelledby="defects-list-title">
          <div className="pane-heading"><h2 id="defects-list-title">Зарегистрированные дефекты</h2></div>
          {list.error && <p className="pane-body error" role="alert">{list.error}</p>}
          {!list.data && !list.error && <p className="pane-body muted">Загрузка списка…</p>}
          {list.data?.items.length === 0 && <p className="pane-body muted">В этой выборке нет дефектов.</p>}
          {list.data && list.data.items.length > 0 && <ul className="item-list queue-list">
            {list.data.items.map(item => <li key={item.id}>
              <button className="queue-row" type="button" aria-pressed={id === item.id} onClick={() => {
                changeQuery({ defect: item.id, defectObservation: null });
                document.getElementById('defect-title')?.focus();
              }}>
                <span className="queue-entry">
                  <strong><span className="class-code">{item.class_code}</span> {classes[item.class_code]}</strong>
                  <small><time dateTime={item.last_recorded_at}>{dateText(item.last_recorded_at)}</time></small>
                </span>
                <span className="muted">{item.observation_count} набл.</span>
              </button>
            </li>)}
          </ul>}
          {(page > 1 || list.data?.has_more) && <nav className="pager queue-pager" aria-label="Страницы дефектов">
            <button type="button" disabled={page <= 1} onClick={() => selectPage(page - 1)}>Назад</button>
            <span>Страница {page}</span>
            <button type="button" disabled={!list.data?.has_more} onClick={() => selectPage(page + 1)}>Далее</button>
          </nav>}
        </section>
        <section className="pane" aria-labelledby="defect-title">
          <div className="pane-heading"><h2 id="defect-title" tabIndex={-1}>История дефекта</h2></div>
          {detail.error && <p className="pane-body error" role="alert">{detail.error}</p>}
          {!detail.data && !detail.error && <p className="pane-body muted">{id ? 'Загрузка дефекта…' : 'Выберите дефект из списка.'}</p>}
          {detail.data && <>
            <dl className="facts pane-body">
              <div><dt>Идентификатор</dt><dd><code>{detail.data.id}</code></dd></div>
              <div><dt>Первое появление</dt><dd>{dateText(detail.data.first_recorded_at)}</dd></div>
              <div><dt>Последнее появление</dt><dd>{dateText(detail.data.last_recorded_at)}</dd></div>
              <div><dt>Координаты камеры</dt><dd>{detail.data.lat !== null && detail.data.lon !== null ?
                `${detail.data.lat.toFixed(6)}, ${detail.data.lon.toFixed(6)}` : 'Нет геопривязки'}</dd></div>
            </dl>
            <ul className="item-list">
              {detail.data.observations.map(item => <li key={item.id}>
                <button className="queue-row" type="button"
                  aria-pressed={selected === item.id}
                  onClick={() => {
                    changeQuery({ defectObservation: item.id });
                    document.getElementById('inspection-title')?.focus();
                  }}>
                  <time dateTime={item.recorded_at}>{dateText(item.recorded_at)}</time>
                  <span className="time-value">{durationText(item.best_pts_us / 1_000)}</span>
                </button>
              </li>)}
            </ul>
          </>}
        </section>
      </div>
      <ObservationPanel token={token} id={selected}
        revision={revision} changeQuery={changeQuery} onSaved={reload} showTripLink />
    </div>
  </main>;
}
