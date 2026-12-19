import { Award, Ban } from 'lucide-react';
import { RISK_LEVELS, getRiskMeta } from '../constants/risk.js';

export default function RouteCard({ route, isSelected, onSelect }) {
  const maxRisk = getRiskMeta(route.max_risk_label ?? route.max_risk_level);
  const total = route.total_distance_miles || 1;
  const segments = [
    { key: 'low', miles: route.low_miles || 0, color: RISK_LEVELS[0].color },
    { key: 'mod', miles: route.moderate_miles || 0, color: RISK_LEVELS[1].color },
    { key: 'high', miles: route.high_miles || 0, color: RISK_LEVELS[2].color },
    { key: 'sev', miles: route.severe_miles || 0, color: RISK_LEVELS[3].color },
    { key: 'nt', miles: route.no_travel_miles || 0, color: RISK_LEVELS[4].color },
  ];

  const classes = [
    'route-card',
    isSelected ? 'route-card--selected' : '',
    route.disqualified ? 'route-card--disqualified' : '',
  ]
    .filter(Boolean)
    .join(' ');

  return (
    <button
      type="button"
      className={classes}
      onClick={() => onSelect(route.route_id)}
      aria-pressed={isSelected}
    >
      <div className="route-card-top">
        <div className="badge-group">
          <span className={`rank-badge ${route.is_recommended ? 'rank-badge--best' : ''}`}>
            {route.is_recommended && <Award size={12} />}
            #{route.rank} {route.is_recommended ? 'Recommended' : ''}
          </span>
          {route.disqualified && (
            <span className="disqualified-badge">
              <Ban size={11} />
              Disqualified (No Travel)
            </span>
          )}
        </div>

        <span
          className="risk-pill"
          style={{
            backgroundColor: maxRisk.bg,
            borderColor: maxRisk.border,
            color: maxRisk.text,
          }}
        >
          {maxRisk.label}
        </span>
      </div>

      <div className="route-card-title">
        <span className="route-name">{route.summary}</span>
        <span className="route-id">{route.route_id}</span>
      </div>

      <div className="route-kpis">
        <div className="kpi">
          <span className="kpi-label">Distance</span>
          <span className="kpi-value">{Number(route.total_distance_miles).toFixed(0)} mi</span>
        </div>
        <div className="kpi">
          <span className="kpi-label">Duration</span>
          <span className="kpi-value">{Number(route.total_duration_hours).toFixed(1)} hr</span>
        </div>
        <div className="kpi">
          <span className="kpi-label">Avg Risk</span>
          <span className="kpi-value">{Number(route.weighted_avg_risk).toFixed(2)}</span>
        </div>
      </div>

      <div className="risk-bar" aria-label="Risk mileage breakdown">
        {segments.map((seg) =>
          seg.miles > 0 ? (
            <div
              key={seg.key}
              className="risk-bar-seg"
              style={{
                width: `${(seg.miles / total) * 100}%`,
                backgroundColor: seg.color,
              }}
              title={`${seg.miles.toFixed(1)} mi`}
            />
          ) : null
        )}
      </div>

      <div className="hazard-miles">
        <div className="hazard-chip">
          <span className="hazard-chip-label">
            <span className="hazard-dot" style={{ background: RISK_LEVELS[2].color }} />
            High
          </span>
          <span className="hazard-chip-val">{Number(route.high_miles || 0).toFixed(0)}</span>
        </div>
        <div className="hazard-chip">
          <span className="hazard-chip-label">
            <span className="hazard-dot" style={{ background: RISK_LEVELS[3].color }} />
            Severe
          </span>
          <span className="hazard-chip-val">{Number(route.severe_miles || 0).toFixed(0)}</span>
        </div>
        <div className="hazard-chip">
          <span className="hazard-chip-label">
            <span className="hazard-dot" style={{ background: RISK_LEVELS[4].color }} />
            No Trv
          </span>
          <span className="hazard-chip-val">{Number(route.no_travel_miles || 0).toFixed(0)}</span>
        </div>
      </div>
    </button>
  );
}
