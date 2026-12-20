import { useState } from 'react';
import { CloudLightning, Route } from 'lucide-react';
import { analyzeRoutes } from './api/routing.js';
import InputPanel from './components/InputPanel.jsx';
import RouteCard from './components/RouteCard.jsx';
import RouteMap from './components/RouteMap.jsx';
import DepartureHeatmap from './components/DepartureHeatmap.jsx';
import { formatUtcShort } from './constants/risk.js';

export default function App() {
  const [origin, setOrigin] = useState('Chicago, IL');
  const [destination, setDestination] = useState('Dallas, TX');
  const [loadWeightLb, setLoadWeightLb] = useState('42000');
  const [departureTime, setDepartureTime] = useState('');

  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [result, setResult] = useState(null);
  const [analysisId, setAnalysisId] = useState(0);
  const [selectedRouteId, setSelectedRouteId] = useState(null);

  const runAnalysis = async (overrideDepartureTime) => {
    const depToUse =
      overrideDepartureTime !== undefined ? overrideDepartureTime : departureTime;

    if (!origin.trim() || !destination.trim()) {
      setError('Please enter both an origin and a destination.');
      return;
    }

    setLoading(true);
    setError('');

    try {
      const data = await analyzeRoutes({
        origin,
        destination,
        loadWeightLb,
        departureTime: depToUse,
      });
      setResult(data);
      setAnalysisId((prev) => prev + 1);
      const firstId = data?.routes?.[0]?.route_id || null;
      setSelectedRouteId(firstId);
    } catch (err) {
      setError(err.message || 'Failed to analyze routes.');
    } finally {
      setLoading(false);
    }
  };

  const handleSwapLocations = () => {
    setOrigin(destination);
    setDestination(origin);
  };

  const handleApplyHeatmapDeparture = (localValue) => {
    setDepartureTime(localValue);
    runAnalysis(localValue);
  };

  const routes = result?.routes || [];

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <header className="sidebar-header">
          <div className="brand">
            <div className="brand-mark" aria-hidden="true">
              <CloudLightning size={18} />
            </div>
            <div>
              <h1 className="brand-title">Spotter Weather Routing</h1>
              <p className="brand-subtitle">Load-aware freight risk analysis</p>
            </div>
          </div>
        </header>

        <div className="sidebar-scroll">
          <InputPanel
            origin={origin}
            destination={destination}
            loadWeightLb={loadWeightLb}
            departureTime={departureTime}
            loading={loading}
            error={error}
            onOriginChange={setOrigin}
            onDestinationChange={setDestination}
            onLoadWeightChange={setLoadWeightLb}
            onDepartureTimeChange={setDepartureTime}
            onSwapLocations={handleSwapLocations}
            onSubmit={() => runAnalysis()}
          />

          <section aria-label="Ranked route options">
            <div className="section-header">
              <h2 className="section-title">Ranked Routes</h2>
              {result && (
                <span className="section-meta">{formatUtcShort(result.departure_time_utc)}</span>
              )}
            </div>

            {loading && (
              <div className="routes-list">
                <div className="skeleton-card" />
                <div className="skeleton-card" />
              </div>
            )}

            {!loading && routes.length > 0 && (
              <div className="routes-list">
                {routes.map((route) => (
                  <RouteCard
                    key={route.route_id}
                    route={route}
                    isSelected={route.route_id === selectedRouteId}
                    onSelect={setSelectedRouteId}
                  />
                ))}
              </div>
            )}

            {!loading && routes.length === 0 && !error && (
              <div className="empty-state">
                <Route size={20} color="#94a3b8" />
                <p className="empty-state-title">No routes analyzed yet</p>
                <p className="empty-state-text">
                  Enter an origin, destination, and load weight, then click{' '}
                  <strong>Analyze Routes</strong> to compare weather risk and departure windows.
                </p>
              </div>
            )}
          </section>
        </div>
      </aside>

      <main className="main-stage">
        <RouteMap
          routes={routes}
          origin={result?.origin}
          destination={result?.destination}
          selectedRouteId={selectedRouteId}
          onSelectRoute={setSelectedRouteId}
          analysisId={analysisId}
        />

        {result?.heatmap && result.heatmap.length > 0 && (
          <DepartureHeatmap
            key={analysisId}
            heatmap={result.heatmap}
            onApplyDepartureTime={handleApplyHeatmapDeparture}
            disabled={loading}
          />
        )}
      </main>
    </div>
  );
}
