import { useState } from 'react';
import { Clock } from 'lucide-react';
import { formatUtcShort, getRiskMeta, toDatetimeLocalValue } from '../constants/risk.js';

export default function DepartureHeatmap({ heatmap, onApplyDepartureTime, disabled }) {
  const [hoveredIdx, setHoveredIdx] = useState(null);
  const [pinnedIdx, setPinnedIdx] = useState(null);

  if (!heatmap || heatmap.length === 0) return null;

  const activeIdx = hoveredIdx !== null ? hoveredIdx : pinnedIdx !== null ? pinnedIdx : 0;
  const activeEntry = heatmap[activeIdx] || heatmap[0];
  const activeRisk = getRiskMeta(activeEntry.max_risk_label ?? activeEntry.max_risk_level);

  const getCellHeight = (entry) => {
    const level = entry.max_risk_level ?? 0;
    // Taller bars draw immediate attention to riskier departure windows while keeping all 49 easy to scan.
    const heights = [48, 62, 76, 88, 100];
    return `${heights[Math.min(4, Math.max(0, level))]}%`;
  };

  const handleApply = () => {
    if (!activeEntry || !onApplyDepartureTime) return;
    onApplyDepartureTime(toDatetimeLocalValue(activeEntry.departure_time_utc));
  };

  return (
    <section className="heatmap-panel" aria-label="0 to 48 hour departure risk heatmap">
      <div className="heatmap-header">
        <div className="heatmap-title-group">
          <Clock size={14} color="#475569" />
          <h2 className="heatmap-title">0–48h Departure Heatmap</h2>
          <span className="heatmap-subtitle">({heatmap.length} hourly windows · click to inspect)</span>
        </div>

        <div className="heatmap-readout">
          <span className="heatmap-readout-time">
            +{activeEntry.offset_hour}h · {formatUtcShort(activeEntry.departure_time_utc)}
          </span>
          <span
            className="risk-pill"
            style={{
              backgroundColor: activeRisk.bg,
              borderColor: activeRisk.border,
              color: activeRisk.text,
            }}
          >
            {activeEntry.disqualified ? 'Disqualified' : activeRisk.label}
          </span>
          <span className="heatmap-readout-item">
            Best <strong>{activeEntry.best_route_id}</strong>
          </span>
          <span className="heatmap-readout-item">
            Avg <strong>{Number(activeEntry.weighted_avg_risk).toFixed(2)}</strong>
          </span>
          {(activeEntry.severe_miles > 0 || activeEntry.no_travel_miles > 0) && (
            <span className="heatmap-readout-item">
              Sev/NT{' '}
              <strong>
                {Number(activeEntry.severe_miles).toFixed(0)}/
                {Number(activeEntry.no_travel_miles).toFixed(0)} mi
              </strong>
            </span>
          )}
          {pinnedIdx !== null && (
            <button
              type="button"
              className="heatmap-apply-btn"
              onClick={handleApply}
              disabled={disabled}
            >
              Re-analyze +{activeEntry.offset_hour}h
            </button>
          )}
        </div>
      </div>

      <div className="heatmap-scroll">
        <div
          className="heatmap-grid"
          role="list"
          onMouseLeave={() => setHoveredIdx(null)}
        >
          {heatmap.map((entry, idx) => {
            const meta = getRiskMeta(entry.max_risk_label ?? entry.max_risk_level);
            const isActive = idx === activeIdx;
            return (
              <button
                key={entry.offset_hour}
                type="button"
                role="listitem"
                className={`heatmap-cell ${isActive ? 'heatmap-cell--active' : ''}`}
                style={{
                  height: getCellHeight(entry),
                  backgroundColor: meta.color,
                  opacity: pinnedIdx !== null && pinnedIdx !== idx && hoveredIdx === null ? 0.65 : 1,
                }}
                aria-label={`+${entry.offset_hour} hours: ${meta.label}, best route ${entry.best_route_id}`}
                title={`+${entry.offset_hour}h (${formatUtcShort(entry.departure_time_utc)}) — ${meta.label}`}
                onMouseEnter={() => setHoveredIdx(idx)}
                onFocus={() => setHoveredIdx(idx)}
                onClick={() => setPinnedIdx(pinnedIdx === idx ? null : idx)}
              />
            );
          })}
        </div>

        <div className="heatmap-axis">
          <span>+0h</span>
          <span>+6h</span>
          <span>+12h</span>
          <span>+18h</span>
          <span>+24h</span>
          <span>+30h</span>
          <span>+36h</span>
          <span>+42h</span>
          <span>+48h</span>
        </div>
      </div>
    </section>
  );
}
