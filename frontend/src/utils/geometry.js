const EARTH_RADIUS_MILES = 3958.7613;

function toRadians(deg) {
  return (deg * Math.PI) / 180;
}

function haversineMiles(lat1, lon1, lat2, lon2) {
  const dLat = toRadians(lat2 - lat1);
  const dLon = toRadians(lon2 - lon1);
  const a =
    Math.sin(dLat / 2) ** 2 +
    Math.cos(toRadians(lat1)) * Math.cos(toRadians(lat2)) * Math.sin(dLon / 2) ** 2;
  const c = 2 * Math.atan2(Math.sqrt(a), Math.sqrt(Math.max(0, 1 - a)));
  return EARTH_RADIUS_MILES * c;
}

/**
 * Slices an OSRM LineString into per-checkpoint GeoJSON LineString features
 * colored by each segment's weather risk level.
 */
export function buildRiskSegmentsGeoJSON(routes, selectedRouteId) {
  const features = [];

  for (const route of routes || []) {
    const coords = route.geometry?.coordinates || [];
    const checkpoints = route.checkpoints || [];
    const isSelected = route.route_id === selectedRouteId;

    if (coords.length < 2 || checkpoints.length < 2 || route.total_distance_miles <= 0) {
      features.push({
        type: 'Feature',
        properties: {
          route_id: route.route_id,
          risk_level: route.max_risk_level ?? 0,
          is_selected: isSelected,
          rank: route.rank ?? 99,
          disqualified: Boolean(route.disqualified),
        },
        geometry: {
          type: 'LineString',
          coordinates: coords,
        },
      });
      continue;
    }

    // Build cumulative distances along the polyline.
    const cum = [0];
    for (let i = 1; i < coords.length; i += 1) {
      const [lon1, lat1] = coords[i - 1];
      const [lon2, lat2] = coords[i];
      cum.push(cum[i - 1] + haversineMiles(lat1, lon1, lat2, lon2));
    }
    const geomTotal = cum[cum.length - 1];
    if (geomTotal <= 0) continue;

    // Extract polyline slice for each [checkpoint[i], checkpoint[i+1]] interval.
    const totalDist = route.total_distance_miles;
    let cursor = 0;

    const interpolateAt = (targetDist) => {
      while (cursor < coords.length - 2 && cum[cursor + 1] < targetDist) {
        cursor += 1;
      }
      const d0 = cum[cursor];
      const d1 = cum[cursor + 1];
      const t = d1 > d0 ? Math.min(1, Math.max(0, (targetDist - d0) / (d1 - d0))) : 0;
      const [lon0, lat0] = coords[cursor];
      const [lon1, lat1] = coords[cursor + 1];
      return {
        point: [lon0 + (lon1 - lon0) * t, lat0 + (lat1 - lat0) * t],
        idx: cursor,
      };
    };

    for (let s = 0; s < checkpoints.length - 1; s += 1) {
      const cpStart = checkpoints[s];
      const cpEnd = checkpoints[s + 1];
      const startGeom = (cpStart.mile_marker / totalDist) * geomTotal;
      const endGeom = Math.min(geomTotal, (cpEnd.mile_marker / totalDist) * geomTotal);

      const startInfo = interpolateAt(startGeom);
      const savedIdx = startInfo.idx;
      const endInfo = interpolateAt(endGeom);

      const segCoords = [startInfo.point];
      for (let k = savedIdx + 1; k <= endInfo.idx && k < coords.length; k += 1) {
        segCoords.push(coords[k]);
      }
      segCoords.push(endInfo.point);

      if (segCoords.length >= 2) {
        features.push({
          type: 'Feature',
          properties: {
            route_id: route.route_id,
            risk_level: cpStart.risk_level ?? 0,
            is_selected: isSelected,
            rank: route.rank ?? 99,
            disqualified: Boolean(route.disqualified),
          },
          geometry: {
            type: 'LineString',
            coordinates: segCoords,
          },
        });
      }
    }
  }

  return {
    type: 'FeatureCollection',
    features,
  };
}

export function buildCheckpointsGeoJSON(route) {
  if (!route || !route.checkpoints) {
    return { type: 'FeatureCollection', features: [] };
  }

  return {
    type: 'FeatureCollection',
    features: route.checkpoints.map((cp, index) => ({
      type: 'Feature',
      properties: {
        index,
        route_id: route.route_id,
        route_summary: route.summary,
        mile_marker: cp.mile_marker,
        eta_utc: cp.eta_utc,
        wind_speed_mph: cp.wind_speed_mph,
        rain_rate_in_hr: cp.rain_rate_in_hr,
        snow_rate_in_hr: cp.snow_rate_in_hr,
        risk_level: cp.risk_level,
        risk_label: cp.risk_label,
      },
      geometry: {
        type: 'Point',
        coordinates: [cp.lon, cp.lat],
      },
    })),
  };
}

export function computeRoutesBounds(routes) {
  let minLon = Infinity;
  let minLat = Infinity;
  let maxLon = -Infinity;
  let maxLat = -Infinity;

  for (const route of routes || []) {
    const coords = route.geometry?.coordinates || [];
    for (const [lon, lat] of coords) {
      if (lon < minLon) minLon = lon;
      if (lon > maxLon) maxLon = lon;
      if (lat < minLat) minLat = lat;
      if (lat > maxLat) maxLat = lat;
    }
  }

  if (!Number.isFinite(minLon) || !Number.isFinite(minLat)) {
    return null;
  }

  return [
    [minLon, minLat],
    [maxLon, maxLat],
  ];
}
