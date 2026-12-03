import { useState } from 'react';
import { classes, numberText, tripLabels, useResource } from './api';
import type { ClassCode, Dashboard, TripSource } from './api';
import { QueryLink, TripSourceSelect } from './navigation';
import type { ChangeQuery } from './navigation';

function distanceText(meters: number) {
  return meters < 1_000 ? `${numberText(meters)} м` : `${numberText(meters / 1_000)} км`;
}

function OverviewData({ data, changeQuery }: { data: Dashboard; changeQuery: ChangeQuery }) {
  const routeDistance = data.route_distance_m;
  const empty = data.source === 'field' ? 'Полевых поездок пока нет.' : 'В этой выборке пока нет поездок.';
  return <>
    {data.trips_count === 0 && <p className="overview-empty" role="status">{empty}</p>}
    <dl className="overview-metrics" aria-label="Показатели обследований">
      <div className="pane overview-metric">
        <dt>Поездки</dt><dd>{numberText(data.trips_count)}</dd>
      </div>
      <div className="pane overview-metric">
        <dt>Протяжённость по GPS</dt>
        <dd className={routeDistance === null ? 'metric-unavailable' : undefined}>
          {routeDistance === null ? 'Нет GPS-маршрутов' : distanceText(routeDistance)}
        </dd>
        {routeDistance !== null && <dd className="metric-note">{numberText(data.trips_with_routes)} с GPS-маршрутом</dd>}
      </div>
      <div className="pane overview-metric">
        <dt>Наблюдения</dt><dd>{numberText(data.observations_count)}</dd>
      </div>
      <div className="pane overview-metric overview-review">
        <dt><QueryLink changeQuery={changeQuery}
          changes={{ view: 'queue', queueClass: null, queuePage: null, queueObservation: null }}>На проверке</QueryLink></dt>
        <dd>{numberText(data.pending_review_count)}</dd>
      </div>
    </dl>
    <div className="overview-details">
      <section className="pane" aria-labelledby="overview-status-title">
        <div className="pane-heading"><h2 id="overview-status-title">Состояние поездок</h2></div>
        <dl className="overview-status pane-body">
          {(Object.keys(tripLabels) as (keyof typeof tripLabels)[]).map(status => <div key={status}>
            <dt>{tripLabels[status]}</dt><dd>{numberText(data.trips_by_status[status])}</dd>
          </div>)}
        </dl>
      </section>
      <section className="pane" aria-labelledby="overview-classes-title">
        <div className="pane-heading"><h2 id="overview-classes-title">Наблюдения по классам</h2></div>
        <dl className="overview-classes pane-body">
          {(Object.keys(classes) as ClassCode[]).map(code => <div key={code}>
            <dt><span className="class-code">{code}</span> {classes[code]}</dt>
            <dd className="class-total">{numberText(data.observations_by_class[code])}</dd>
            <dd className="class-distribution" aria-hidden="true">
              <meter min={0} max={Math.max(1, data.observations_count)} value={data.observations_by_class[code]} />
            </dd>
          </div>)}
        </dl>
      </section>
    </div>
    <dl className="pane overview-distinct">
      <dt><QueryLink changeQuery={changeQuery} changes={{ view: 'defects', defect: null, defectPage: null,
        defectClass: null, defectObservation: null }}>Уникальные дефекты</QueryLink></dt>
      <dd>{numberText(data.unique_defects_count)}</dd>
    </dl>
  </>;
}

export function Overview({ token, source, changeQuery }: {
  token: string; source: TripSource; changeQuery: ChangeQuery;
}) {
  const [refresh, setRefresh] = useState(0);
  const { data, error } = useResource<Dashboard>(token, `/api/v1/dashboard?source=${source}`, refresh, true);
  const reload = () => setRefresh(previous => previous + 1);

  return <main className="workspace overview" id="main" tabIndex={-1}>
    <div className="workspace-heading overview-heading">
      <h1>Обзор обследований</h1>
      <div className="overview-controls">
        <TripSourceSelect source={source} changeQuery={changeQuery} />
        <button type="button" onClick={reload}>{error ? 'Повторить' : 'Обновить'}</button>
      </div>
    </div>
    {error && <p className="pane pane-body error" role="alert">Не удалось обновить сводку. {error}</p>}
    {!data && !error && <p className="pane pane-body muted" role="status">Загрузка сводки…</p>}
    {data && <OverviewData data={data} changeQuery={changeQuery} />}
  </main>;
}
