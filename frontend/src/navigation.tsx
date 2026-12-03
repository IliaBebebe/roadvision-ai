import type { ReactNode } from 'react';
import { tripSourceLabels } from './api';
import type { TripSource } from './api';

export type QueryChanges = Record<string, string | null>;
export type ChangeQuery = (changes: QueryChanges, replace?: boolean) => void;

const uuidPattern = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i;

export const isUuid = (value: string) => uuidPattern.test(value);

export function uuidFromQuery(query: URLSearchParams, key: string) {
  const value = query.get(key);
  return value && isUuid(value) ? value.toLowerCase() : null;
}

export function TripSourceSelect({ source, changeQuery }: { source: TripSource; changeQuery: ChangeQuery }) {
  return <label className="field">Выборка поездок
    <select value={source} onChange={event => changeQuery({
      source: event.target.value === 'field' ? null : event.target.value,
      page: null, trip: null, observation: null, history: null,
      queuePage: null, queueObservation: null, defect: null, defectPage: null, defectObservation: null,
    })}>
      {Object.entries(tripSourceLabels).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
    </select>
  </label>;
}

export function urlWithQuery(changes: QueryChanges) {
  const next = new URL(location.href);
  for (const [key, value] of Object.entries(changes)) {
    if (value === null || value === '') next.searchParams.delete(key);
    else next.searchParams.set(key, value);
  }
  return next;
}

export function QueryLink({ changes, changeQuery, children, current, className }: {
  changes: QueryChanges; changeQuery: ChangeQuery; children: ReactNode; current?: boolean; className?: string;
}) {
  return <a href={urlWithQuery(changes).href} className={className} aria-current={current ? 'page' : undefined}
    onClick={event => {
      if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      changeQuery(changes);
      requestAnimationFrame(() => document.getElementById('main')?.focus());
    }}>{children}</a>;
}
