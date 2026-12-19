import { useEffect, useRef } from 'react';
import maplibregl from 'maplibre-gl';
import 'maplibre-gl/dist/maplibre-gl.css';
import { Maximize2 } from 'lucide-react';
import { RISK_LEVELS, RISK_ORDER, formatUtcShort, getRiskMeta } from '../constants/risk.js';
import {
  buildCheckpointsGeoJSON,
  buildRiskSegmentsGeoJSON,
  computeRoutesBounds,
} from '../utils/geometry.js';

const CARTO_TILES = [
  'https://a.basemaps.cartocdn.com/light_all/{z}/{x}/{y}.png',
  'https://b.basemaps.cartocdn.com/light_all/{z}/{x}/{y}.png',
  'https://c.basemaps.cartocdn.com/light_all/{z}/{x}/{y}.png',
];

const OSM_TILES = ['https://tile.openstreetmap.org/{z}/{x}/{y}.png'];

const BASEMAP_STYLE = {
  version: 8,
  sources: {
    basemap: {
      type: 'raster',
      tiles: CARTO_TILES,
      tileSize: 256,
      attribution:
        '&copy; <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noreferrer">OpenStreetMap</a> &copy; <a href="https://carto.com/attributions" target="_blank" rel="noreferrer">CARTO</a>',
    },
  },
  layers: [
    {
      id: 'map-background',
      type: 'background',
      paint: {
        'background-color': '#eef2f6',
      },
    },
    {
      id: 'basemap-layer',
      type: 'raster',
      source: 'basemap',
      minzoom: 0,
      maxzoom: 19,
    },
  ],
};

const RISK_COLOR_EXPRESSION = [
  'match',
  ['get', 'risk_level'],
  0,
  RISK_LEVELS[0].color,
  1,
  RISK_LEVELS[1].color,
  2,
  RISK_LEVELS[2].color,
  3,
  RISK_LEVELS[3].color,
  4,
  RISK_LEVELS[4].color,
  '#64748b',
];

function escapeHtml(value) {
  return String(value ?? '')
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&#39;');
}

function buildCheckpointPopupHtml(props) {
  const meta = getRiskMeta(props.risk_label ?? Number(props.risk_level));
  return `
    <div class="popup-header">
      <span class="popup-title">Mile ${escapeHtml(Number(props.mile_marker).toFixed(1))}</span>
      <span class="risk-pill" style="background:${meta.bg};border-color:${meta.border};color:${meta.text};">
        ${escapeHtml(meta.label)}
      </span>
    </div>
    <div class="popup-grid">
      <span class="popup-key">ETA (UTC)</span>
      <span class="popup-val">${escapeHtml(formatUtcShort(props.eta_utc))}</span>
      <span class="popup-key">Wind</span>
      <span class="popup-val">${escapeHtml(Number(props.wind_speed_mph).toFixed(1))} mph</span>
      <span class="popup-key">Rain</span>
      <span class="popup-val">${escapeHtml(Number(props.rain_rate_in_hr).toFixed(3))} in/hr</span>
      <span class="popup-key">Snow</span>
      <span class="popup-val">${escapeHtml(Number(props.snow_rate_in_hr).toFixed(3))} in/hr</span>
    </div>
  `;
}

function buildEndpointsGeoJSON(origin, destination) {
  const features = [];
  if (origin && Number.isFinite(origin.lon) && Number.isFinite(origin.lat)) {
    features.push({
      type: 'Feature',
      properties: { role: 'origin', name: origin.name || origin.query || 'Origin' },
      geometry: { type: 'Point', coordinates: [origin.lon, origin.lat] },
    });
  }
  if (destination && Number.isFinite(destination.lon) && Number.isFinite(destination.lat)) {
    features.push({
      type: 'Feature',
      properties: {
        role: 'destination',
        name: destination.name || destination.query || 'Destination',
      },
      geometry: { type: 'Point', coordinates: [destination.lon, destination.lat] },
    });
  }
  return { type: 'FeatureCollection', features };
}

export default function RouteMap({
  routes,
  origin,
  destination,
  selectedRouteId,
  onSelectRoute,
  analysisId,
}) {
  const wrapperRef = useRef(null);
  const containerRef = useRef(null);
  const mapRef = useRef(null);
  const mapReadyRef = useRef(false);
  const onSelectRouteRef = useRef(onSelectRoute);
  const hoverPopupRef = useRef(null);
  const clickPopupRef = useRef(null);
  const lastFittedAnalysisRef = useRef(null);
  const usedOsmFallbackRef = useRef(false);
  const basemapErrorsRef = useRef(0);

  useEffect(() => {
    onSelectRouteRef.current = onSelectRoute;
  }, [onSelectRoute]);

  const syncDataToMap = (map) => {
    if (!map || !mapReadyRef.current) return;
    const selectedRoute = (routes || []).find((r) => r.route_id === selectedRouteId) || null;
    const routesSrc = map.getSource('routes-source');
    const cpsSrc = map.getSource('checkpoints-source');
    const endsSrc = map.getSource('endpoints-source');

    if (routesSrc) {
      routesSrc.setData(buildRiskSegmentsGeoJSON(routes, selectedRouteId));
    }
    if (cpsSrc) {
      cpsSrc.setData(buildCheckpointsGeoJSON(selectedRoute));
    }
    if (endsSrc) {
      endsSrc.setData(buildEndpointsGeoJSON(origin, destination));
    }
  };

  const fitToRoutes = () => {
    const map = mapRef.current;
    if (!map || !mapReadyRef.current) return;
    map.resize();
    const bounds = computeRoutesBounds(routes);
    if (!bounds) return;
    map.fitBounds(bounds, {
      padding: { top: 64, right: 64, bottom: 72, left: 64 },
      duration: 550,
      maxZoom: 12,
    });
  };

  // Initialize MapLibre once.
  useEffect(() => {
    if (!containerRef.current || mapRef.current) return;

    const map = new maplibregl.Map({
      container: containerRef.current,
      style: BASEMAP_STYLE,
      center: [-95.5, 38.5],
      zoom: 3.7,
    });

    map.addControl(new maplibregl.NavigationControl({ showCompass: true }), 'top-right');

    hoverPopupRef.current = new maplibregl.Popup({
      closeButton: false,
      closeOnClick: false,
      offset: 12,
      maxWidth: '280px',
    });

    clickPopupRef.current = new maplibregl.Popup({
      closeButton: true,
      closeOnClick: true,
      offset: 12,
      maxWidth: '280px',
    });

    // Fall back from Carto Positron to OpenStreetMap raster tiles if Carto fails to load.
    map.on('error', (event) => {
      if (event?.sourceId === 'basemap' && !usedOsmFallbackRef.current) {
        basemapErrorsRef.current += 1;
        if (basemapErrorsRef.current >= 2) {
          usedOsmFallbackRef.current = true;
          const src = map.getSource('basemap');
          if (src && typeof src.setTiles === 'function') {
            src.setTiles(OSM_TILES);
          }
        }
      }
    });

    map.on('load', () => {
      map.addSource('routes-source', {
        type: 'geojson',
        data: { type: 'FeatureCollection', features: [] },
      });
      map.addSource('checkpoints-source', {
        type: 'geojson',
        data: { type: 'FeatureCollection', features: [] },
      });
      map.addSource('endpoints-source', {
        type: 'geojson',
        data: { type: 'FeatureCollection', features: [] },
      });

      // Unselected routes (dimmed underneath).
      map.addLayer({
        id: 'routes-unselected',
        type: 'line',
        source: 'routes-source',
        filter: ['==', ['get', 'is_selected'], false],
        layout: {
          'line-join': 'round',
          'line-cap': 'round',
        },
        paint: {
          'line-color': RISK_COLOR_EXPRESSION,
          'line-width': 4,
          'line-opacity': 0.35,
          'line-dasharray': [2, 1.5],
        },
      });

      // Selected route white casing for contrast.
      map.addLayer({
        id: 'routes-selected-casing',
        type: 'line',
        source: 'routes-source',
        filter: ['==', ['get', 'is_selected'], true],
        layout: {
          'line-join': 'round',
          'line-cap': 'round',
        },
        paint: {
          'line-color': '#ffffff',
          'line-width': 9,
          'line-opacity': 0.92,
        },
      });

      // Selected route colored by segment risk level.
      map.addLayer({
        id: 'routes-selected',
        type: 'line',
        source: 'routes-source',
        filter: ['==', ['get', 'is_selected'], true],
        layout: {
          'line-join': 'round',
          'line-cap': 'round',
        },
        paint: {
          'line-color': RISK_COLOR_EXPRESSION,
          'line-width': 5.5,
          'line-opacity': 0.96,
        },
      });

      // Checkpoint markers for the selected route.
      map.addLayer({
        id: 'checkpoints-circle',
        type: 'circle',
        source: 'checkpoints-source',
        paint: {
          'circle-radius': 4.8,
          'circle-color': RISK_COLOR_EXPRESSION,
          'circle-stroke-width': 1.8,
          'circle-stroke-color': '#ffffff',
        },
      });

      // Origin & Destination markers.
      map.addLayer({
        id: 'endpoints-circle',
        type: 'circle',
        source: 'endpoints-source',
        paint: {
          'circle-radius': 7.5,
          'circle-color': [
            'match',
            ['get', 'role'],
            'origin',
            '#16a34a',
            'destination',
            '#dc2626',
            '#0f172a',
          ],
          'circle-stroke-width': 2.5,
          'circle-stroke-color': '#ffffff',
        },
      });

      // Hover popup on checkpoint markers.
      map.on('mouseenter', 'checkpoints-circle', (e) => {
        map.getCanvas().style.cursor = 'pointer';
        const feat = e.features?.[0];
        if (!feat) return;
        const coords = feat.geometry.coordinates.slice();
        hoverPopupRef.current
          .setLngLat(coords)
          .setHTML(buildCheckpointPopupHtml(feat.properties))
          .addTo(map);
      });

      map.on('mouseleave', 'checkpoints-circle', () => {
        map.getCanvas().style.cursor = '';
        hoverPopupRef.current?.remove();
      });

      // Click popup on checkpoint markers.
      map.on('click', 'checkpoints-circle', (e) => {
        const feat = e.features?.[0];
        if (!feat) return;
        hoverPopupRef.current?.remove();
        const coords = feat.geometry.coordinates.slice();
        clickPopupRef.current
          .setLngLat(coords)
          .setHTML(buildCheckpointPopupHtml(feat.properties))
          .addTo(map);
      });

      // Click unselected route line to select it.
      map.on('click', 'routes-unselected', (e) => {
        const routeId = e.features?.[0]?.properties?.route_id;
        if (routeId && onSelectRouteRef.current) {
          clickPopupRef.current?.remove();
          onSelectRouteRef.current(routeId);
        }
      });

      map.on('mouseenter', 'routes-unselected', () => {
        map.getCanvas().style.cursor = 'pointer';
      });
      map.on('mouseleave', 'routes-unselected', () => {
        map.getCanvas().style.cursor = '';
      });

      mapReadyRef.current = true;
      map.resize();
      syncDataToMap(map);
    });

    // Keep MapLibre canvas sized cleanly whenever its container or window resizes.
    const handleResize = () => {
      if (mapRef.current) {
        mapRef.current.resize();
      }
    };

    let resizeObserver = null;
    if (typeof ResizeObserver !== 'undefined' && wrapperRef.current) {
      resizeObserver = new ResizeObserver(handleResize);
      resizeObserver.observe(wrapperRef.current);
    }
    window.addEventListener('resize', handleResize);

    // Trigger a post-layout resize in case initial paint settled asynchronously.
    const rafId = requestAnimationFrame(handleResize);

    mapRef.current = map;

    return () => {
      cancelAnimationFrame(rafId);
      window.removeEventListener('resize', handleResize);
      resizeObserver?.disconnect();
      hoverPopupRef.current?.remove();
      clickPopupRef.current?.remove();
      map.remove();
      mapRef.current = null;
      mapReadyRef.current = false;
    };
  }, []);

  // Update GeoJSON layers when routes, selection, or endpoints change.
  useEffect(() => {
    clickPopupRef.current?.remove();
    hoverPopupRef.current?.remove();
    syncDataToMap(mapRef.current);
    const rafId = requestAnimationFrame(() => {
      mapRef.current?.resize();
    });
    return () => cancelAnimationFrame(rafId);
  }, [routes, selectedRouteId, origin, destination]);

  // Auto-fit bounds when a new analysis completes.
  useEffect(() => {
    if (!analysisId || lastFittedAnalysisRef.current === analysisId) return;
    if (!routes || routes.length === 0) return;

    const tryFit = () => {
      if (!mapReadyRef.current || !mapRef.current) return false;
      fitToRoutes();
      lastFittedAnalysisRef.current = analysisId;
      return true;
    };

    if (!tryFit()) {
      const timer = setInterval(() => {
        if (tryFit()) clearInterval(timer);
      }, 100);
      return () => clearInterval(timer);
    }
  }, [analysisId, routes]);

  const selectedRoute = (routes || []).find((r) => r.route_id === selectedRouteId);

  return (
    <div ref={wrapperRef} className="map-container-wrap">
      <div ref={containerRef} className="map-canvas" />

      <div className="map-legend" aria-label="Risk level legend">
        {RISK_ORDER.map((lvl) => (
          <span key={lvl} className="legend-item">
            <span
              className="legend-swatch"
              style={{ backgroundColor: RISK_LEVELS[lvl].color }}
            />
            {RISK_LEVELS[lvl].label}
          </span>
        ))}
      </div>

      {routes && routes.length > 0 && (
        <div className="map-actions">
          <button type="button" className="map-chip-btn" onClick={fitToRoutes}>
            <Maximize2 size={13} />
            Fit Routes
          </button>
        </div>
      )}

      {selectedRoute && (
        <div className="map-route-pill">
          <strong>
            #{selectedRoute.rank} {selectedRoute.summary}
          </strong>
          <span>
            {Number(selectedRoute.total_distance_miles).toFixed(0)} mi ·{' '}
            {selectedRoute.checkpoints?.length || 0} checkpoints (every{' '}
            {selectedRoute.sampling_interval_miles} mi)
          </span>
        </div>
      )}
    </div>
  );
}
