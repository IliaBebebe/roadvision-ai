import L from 'leaflet';
import { useEffect, useMemo, useRef, useState } from 'react';
import { classes, durationText, hasPosition } from './api';
import type { Observation, Track } from './api';
import 'leaflet/dist/leaflet.css';

interface Props {
  track: Track | undefined;
  trackError: string | undefined;
  loadingObservations: boolean;
  observations: Observation[];
  visible: Observation[];
  selected: string | null;
  onSelect: (id: string) => void;
  onRetry: () => void;
}

const fitOptions: L.FitBoundsOptions = { padding: [28, 28], maxZoom: 19, animate: false };

export function TripMap({ track, trackError, loadingObservations, observations, visible, selected, onSelect, onRetry }: Props) {
  const container = useRef<HTMLDivElement>(null);
  const map = useRef<L.Map | null>(null);
  const markers = useRef<L.LayerGroup | null>(null);
  const fitted = useRef(false);
  const [streets, setStreets] = useState(false);
  const [tilesUnavailable, setTilesUnavailable] = useState(false);

  const route = track?.coordinates;
  const pins = useMemo(() => visible.filter(hasPosition), [visible]);
  const pinGroups = useMemo(() => {
    const groups = new Map<string, typeof pins>();
    for (const pin of pins) {
      const key = `${pin.lat},${pin.lon}`;
      const samePosition = groups.get(key);
      if (samePosition) samePosition.push(pin);
      else groups.set(key, [pin]);
    }
    return groups;
  }, [pins]);
  const unmapped = visible.length - pins.length;
  const bounds = useMemo(() => {
    const extent = L.latLngBounds([]);
    for (const segment of route ?? []) {
      for (const [lon, lat] of segment) extent.extend([lat, lon]);
    }
    for (const item of observations.filter(hasPosition)) extent.extend([item.lat, item.lon]);
    return extent;
  }, [route, observations]);
  const loading = (!track && !trackError) || loadingObservations;
  const hasData = bounds.isValid();

  useEffect(() => {
    if (!container.current) return;
    const instance = L.map(container.current, {
      center: [0, 0], zoom: 2, maxZoom: 19, zoomControl: false, scrollWheelZoom: false,
      zoomAnimation: false, fadeAnimation: false, markerZoomAnimation: false,
    });
    instance.attributionControl.setPrefix(false);
    L.control.zoom({ zoomInTitle: 'Приблизить карту', zoomOutTitle: 'Отдалить карту' }).addTo(instance);
    L.control.scale({ imperial: false }).addTo(instance);
    map.current = instance;
    markers.current = L.layerGroup().addTo(instance);
    const resize = new ResizeObserver(() => instance.invalidateSize({ pan: false }));
    resize.observe(container.current);
    return () => {
      resize.disconnect();
      instance.remove();
      map.current = null;
      markers.current = null;
      fitted.current = false;
    };
  }, [hasData]);

  useEffect(() => {
    if (!map.current || !route?.length) return;
    const line = L.polyline(route.map(segment => segment.map(([lon, lat]) => L.latLng(lat, lon))), {
      className: 'route-line', weight: 5, opacity: 1, interactive: false,
    }).addTo(map.current);
    return () => { line.remove(); };
  }, [route, hasData]);

  useEffect(() => {
    if (!map.current || !streets) return;
    const tiles = L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
      attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
      referrerPolicy: 'origin', maxZoom: 19,
    }).on('tileerror', () => setTilesUnavailable(true)).addTo(map.current);
    return () => { tiles.remove(); };
  }, [streets, hasData]);

  useEffect(() => {
    const group = markers.current;
    if (!group) return;
    for (const items of pinGroups.values()) {
      const [first] = items;
      const multiple = items.length > 1;
      const label = (item: Observation) => `${item.class_code} ${classes[item.class_code]}, ${durationText(item.best_pts_us / 1000)}`;
      const title = multiple ? `Срабатывания в одной точке (${items.length})` : label(first);
      const isSelected = items.some(item => item.id === selected);
      const badge = document.createElement('span');
      badge.textContent = multiple ? String(items.length) : '';
      badge.setAttribute('aria-hidden', 'true');
      const marker = L.marker([first.lat, first.lon], {
        title, keyboard: true,
        zIndexOffset: isSelected ? 1000 : 0,
        icon: L.divIcon({
          className: `observation-marker${isSelected ? ' observation-marker-selected' : ''}${multiple ? ' observation-marker-group' : ''}`,
          html: badge, iconSize: [44, 44], iconAnchor: [22, 22],
        }),
      }).addTo(group);
      const element = marker.getElement();
      if (multiple) {
        element?.setAttribute('aria-expanded', 'false');
        const choices = document.createElement('div');
        choices.className = 'marker-options';
        for (const [index, item] of items.entries()) {
          const button = document.createElement('button');
          button.type = 'button';
          button.textContent = `${index + 1}. ${label(item)}`;
          button.addEventListener('click', () => {
            marker.closePopup();
            onSelect(item.id);
          });
          choices.append(button);
        }
        marker.bindPopup(choices, { maxWidth: 240, maxHeight: 216 });
        marker.on('popupopen', () => {
          element?.setAttribute('aria-expanded', 'true');
          const popup = marker.getPopup()?.getElement();
          const closeButton = popup?.querySelector<HTMLAnchorElement>('.leaflet-popup-close-button');
          closeButton?.setAttribute('aria-label', 'Закрыть список срабатываний');
          if (closeButton) closeButton.onclick = () => marker.getElement()?.focus({ preventScroll: true });
          if (popup) popup.onkeydown = event => {
            if (event.key === 'Escape') {
              event.stopPropagation();
              marker.closePopup();
              marker.getElement()?.focus({ preventScroll: true });
            }
          };
          choices.querySelector('button')?.focus({ preventScroll: true });
        });
        marker.on('popupclose', () => element?.setAttribute('aria-expanded', 'false'));
      } else {
        marker.on('click', () => onSelect(first.id));
      }
      element?.setAttribute('aria-label', title);
      element?.setAttribute('aria-pressed', String(isSelected));
      const activate = () => {
        if (multiple) marker.togglePopup();
        else onSelect(first.id);
      };
      element?.addEventListener('keydown', event => {
        if (event.key === ' ' || event.key === 'Enter') event.preventDefault();
        if (event.key === 'Enter' && !event.repeat) activate();
      });
      element?.addEventListener('keyup', event => {
        if (event.key === ' ') activate();
      });
    }
    return () => { group.clearLayers(); };
  }, [pinGroups, selected, onSelect, hasData]);

  useEffect(() => {
    if (!fitted.current && !loading && hasData && map.current) {
      map.current.invalidateSize({ pan: false });
      map.current.fitBounds(bounds, fitOptions);
      fitted.current = true;
    }
  }, [bounds, hasData, loading]);

  useEffect(() => {
    const instance = map.current;
    const pin = pins.find(item => item.id === selected);
    if (!instance || !pin) return;
    const position = L.latLng(pin.lat, pin.lon);
    if (!instance.getBounds().pad(-0.15).contains(position)) instance.panTo(position, { animate: false });
  }, [pins, selected, hasData]);

  const emptyMessage = loading ? 'Загрузка данных для карты…' : trackError && !track ? 'Карта недоступна.' :
    track?.reason === 'no_gps' ? 'В поездке нет точек GPS.' : 'Для маршрута недостаточно последовательных точек GPS.';

  return <>
    {trackError && <div className="pane-body actions">
      <p role="alert" className="error">Не удалось загрузить маршрут. {trackError}</p>
      <button type="button" onClick={onRetry}>Повторить</button>
    </div>}
    {hasData && <ul className="map-legend" aria-label="Обозначения на карте">
      <li>{route?.length ? <><span className="legend-route" aria-hidden="true" />Маршрут по GPS</> :
        'Маршрут по GPS недоступен'}</li>
      <li><span className="legend-hit" aria-hidden="true" />Срабатывания на карте ({pins.length})</li>
      {unmapped > 0 && <li className="muted">Без геопривязки ({unmapped})</li>}
    </ul>}
    <div className="map-frame">
      {hasData ? <div ref={container} className="map-canvas" role="region" aria-label="Карта маршрута и наблюдений" /> :
        <p className="map-empty" role="status">{emptyMessage}</p>}
    </div>
    {hasData && <div className="map-tools">
      <button type="button" onClick={() => map.current?.fitBounds(bounds, fitOptions)}>
        Показать всю поездку
      </button>
      <label className="check"><input type="checkbox" checked={streets} onChange={event => {
        setTilesUnavailable(false);
        setStreets(event.target.checked);
      }} /> Подложка OpenStreetMap</label>
    </div>}
    {tilesUnavailable && <p role="status" className="note">Подложка загрузилась не полностью. Маршрут и метки доступны.</p>}
  </>;
}
