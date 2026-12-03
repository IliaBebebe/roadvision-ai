import { useEffect, useState } from 'react';

export const classes = {
  D00: 'Продольная трещина',
  D10: 'Поперечная трещина',
  D20: 'Сетчатая трещина',
  D40: 'Выбоина',
};
export type ClassCode = keyof typeof classes;
export const reviewLabels: Record<string, string> = {
  needs_review: 'На проверке', auto_detected: 'Распознано', confirmed: 'Подтверждено', rejected: 'Отклонено',
};
export const tripLabels = {
  QUEUED: 'В очереди', PROCESSING: 'Обрабатывается', COMPLETED: 'Обработано', FAILED: 'Ошибка',
};

export type TripSource = 'field' | 'test' | 'all';
export const tripSourceLabels: Record<TripSource, string> = {
  field: 'Полевые поездки', test: 'Тестовые поездки', all: 'Все, включая тестовые',
};

export interface Dashboard {
  source: TripSource;
  trips_count: number;
  trips_by_status: Record<keyof typeof tripLabels, number>;
  trips_with_routes: number;
  route_distance_m: number | null;
  observations_count: number;
  pending_review_count: number;
  observations_by_class: Record<ClassCode, number>;
  unique_defects_count: number;
}

export interface Trip {
  trip_id: string;
  recorded_at: string;
  device_model: string;
  duration_ms: number;
  gps_points_count: number;
  synthetic: boolean;
  status: keyof typeof tripLabels;
  stage: string;
  progress: number;
  error_code: string | null;
  active_run_id: string | null;
}

export interface Track {
  type: 'MultiLineString';
  coordinates: [number, number][][];
  reason: 'no_gps' | 'insufficient_contiguous_points' | null;
}

export interface Observation {
  id: string;
  trip_id: string;
  defect_id: string | null;
  synthetic: boolean;
  run_id: string | null;
  active: boolean;
  class_code: ClassCode;
  detected_class_code: ClassCode;
  confidence: number;
  best_pts_us: number;
  hits: number;
  model_sha256: string;
  review_status: string;
  lat: number | null;
  lon: number | null;
  gps_method: 'interpolated' | 'nearest' | 'missing';
  gps_accuracy_m: number | null;
  gps_time_offset_ms: number | null;
  sync_uncertainty_ms: number | null;
  original_image_url: string;
  annotated_image_url: string;
}

export interface ReviewQueueItem {
  id: string;
  trip_id: string;
  best_pts_us: number;
  recorded_at: string;
  device_model: string;
  synthetic: boolean;
  class_code: ClassCode;
  review_status: 'needs_review' | 'auto_detected';
}

export interface ReviewQueuePage {
  items: ReviewQueueItem[];
  has_more: boolean;
}

export type ReviewAction = 'confirm' | 'reject' | 'reclassify' | 'link' | 'unlink';
export interface ReviewDraft {
  action: ReviewAction;
  class_code: ClassCode | null;
  comment: string | null;
  defect_id: string | null;
}
export interface ReviewEvent extends ReviewDraft {
  request_id: string;
  previous_class_code: ClassCode;
  class_code: ClassCode;
  previous_status: string;
  previous_defect_id: string | null;
  status: 'confirmed' | 'rejected';
  created_at: string;
}
export interface ObservationDetails extends Observation {
  reviews: ReviewEvent[];
}

export interface DefectSummary {
  id: string;
  class_code: ClassCode;
  synthetic: boolean;
  status: 'confirmed';
  observation_count: number;
  first_recorded_at: string;
  last_recorded_at: string;
  representative_observation_id: string;
  lat: number | null;
  lon: number | null;
}

export interface DefectDetails extends DefectSummary {
  observations: Array<Observation & { recorded_at: string }>;
}

export interface DefectPage {
  items: DefectSummary[];
  has_more: boolean;
}

export interface AnalysisRun {
  id: string;
  status: keyof typeof tripLabels;
  created_at: string;
  requested_model_sha256: string | null;
  model_sha256: string | null;
}

export async function request(token: string, path: string, init: RequestInit = {}) {
  if (!path.startsWith('/api/v1/')) throw new Error('Некорректный адрес ресурса.');
  const headers = new Headers(init.headers);
  if (token) headers.set('Authorization', `Bearer ${token}`);
  let response: Response;
  try {
    response = await fetch(path, { ...init, headers, mode: 'same-origin', cache: 'no-store', redirect: 'error' });
  } catch (error) {
    if (init.signal?.aborted) throw error;
    throw new Error('Сервер недоступен. Проверьте, запущен ли API.');
  }
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    if (response.status === 401 && body?.code === 'rex_id_required') location.reload();
    throw new Error(body?.message || `Сервер вернул ошибку ${response.status}.`);
  }
  return response;
}

export function errorText(error: unknown) {
  return error instanceof Error ? error.message : 'Не удалось выполнить запрос.';
}

interface Resource<T> {
  path?: string;
  data?: T;
  error?: string;
}

export function useResource<T>(token: string, path: string | null, revision: string | number = 0, poll = false): Resource<T> {
  const [result, setResult] = useState<Resource<T>>({});
  useEffect(() => {
    if (!path) return;
    const controller = new AbortController();
    let timer: number | undefined;
    let loading = false;
    async function load(resourcePath: string) {
      if (loading || controller.signal.aborted) return;
      loading = true;
      try {
        const response = await request(token, resourcePath, { signal: controller.signal });
        const data: T = await response.json();
        if (!controller.signal.aborted) setResult({ path: resourcePath, data });
      } catch (error) {
        if (!controller.signal.aborted) {
          setResult(previous => ({
            path: resourcePath,
            data: previous.path === resourcePath ? previous.data : undefined,
            error: errorText(error),
          }));
        }
      } finally {
        loading = false;
        if (poll && !controller.signal.aborted && document.visibilityState === 'visible') {
          timer = window.setTimeout(() => void load(resourcePath), 5_000);
        }
      }
    }
    const onVisibility = () => {
      window.clearTimeout(timer);
      if (document.visibilityState === 'visible') void load(path);
    };
    if (poll) document.addEventListener('visibilitychange', onVisibility);
    void load(path);
    return () => {
      controller.abort();
      window.clearTimeout(timer);
      document.removeEventListener('visibilitychange', onVisibility);
    };
  }, [token, path, revision, poll]);
  return result.path === path ? result : {};
}

const dates = new Intl.DateTimeFormat('ru-RU', { dateStyle: 'medium', timeStyle: 'short' });
const numbers = new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 1 });
export const dateText = (value: string) => dates.format(new Date(value));
export const numberText = (value: number) => numbers.format(value);
export const hasPosition = (item: Observation): item is Observation & { lat: number; lon: number } =>
  item.lat !== null && item.lon !== null;

export function durationText(milliseconds: number) {
  const seconds = Math.floor(milliseconds / 1_000);
  const minutes = Math.floor(seconds / 60);
  const short = `${String(minutes % 60).padStart(2, '0')}:${String(seconds % 60).padStart(2, '0')}`;
  return minutes >= 60 ? `${Math.floor(minutes / 60)}:${short}` : short;
}
