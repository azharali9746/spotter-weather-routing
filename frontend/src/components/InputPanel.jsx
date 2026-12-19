import { ArrowUpDown, Calendar, Loader2, Navigation, Weight, AlertCircle } from 'lucide-react';

export default function InputPanel({
  origin,
  destination,
  loadWeightLb,
  departureTime,
  loading,
  error,
  onOriginChange,
  onDestinationChange,
  onLoadWeightChange,
  onDepartureTimeChange,
  onSwapLocations,
  onSubmit,
}) {
  const handleFormSubmit = (e) => {
    e.preventDefault();
    onSubmit();
  };

  return (
    <form className="input-panel" onSubmit={handleFormSubmit} noValidate>
      <div className="locations-group">
        <div className="field">
          <label className="field-label" htmlFor="origin-input">
            Origin
          </label>
          <div className="input-wrap">
            <span className="input-icon">
              <span className="input-dot input-dot--origin" />
            </span>
            <input
              id="origin-input"
              type="text"
              className="text-input text-input--location"
              placeholder="e.g. Chicago, IL"
              value={origin}
              onChange={(e) => onOriginChange(e.target.value)}
              autoComplete="off"
              required
            />
          </div>
        </div>

        <button
          type="button"
          className="swap-btn"
          onClick={onSwapLocations}
          title="Swap origin and destination"
          aria-label="Swap origin and destination"
        >
          <ArrowUpDown size={13} />
        </button>

        <div className="field">
          <label className="field-label" htmlFor="destination-input">
            Destination
          </label>
          <div className="input-wrap">
            <span className="input-icon">
              <span className="input-dot input-dot--dest" />
            </span>
            <input
              id="destination-input"
              type="text"
              className="text-input text-input--location"
              placeholder="e.g. Dallas, TX"
              value={destination}
              onChange={(e) => onDestinationChange(e.target.value)}
              autoComplete="off"
              required
            />
          </div>
        </div>
      </div>

      <div className="field-row">
        <div className="field">
          <label className="field-label" htmlFor="weight-input">
            <Weight size={12} />
            Load Weight (lb)
          </label>
          <input
            id="weight-input"
            type="number"
            min="0"
            max="120000"
            step="500"
            className="text-input text-input--no-icon"
            placeholder="42000"
            value={loadWeightLb}
            onChange={(e) => onLoadWeightChange(e.target.value)}
          />
        </div>

        <div className="field">
          <label className="field-label" htmlFor="departure-input">
            <Calendar size={12} />
            Departure
            <span className="field-optional">(optional)</span>
          </label>
          <input
            id="departure-input"
            type="datetime-local"
            className="text-input text-input--no-icon text-input--compact"
            value={departureTime}
            onChange={(e) => onDepartureTimeChange(e.target.value)}
          />
        </div>
      </div>

      <button type="submit" className="analyze-btn" disabled={loading}>
        {loading ? (
          <>
            <Loader2 size={15} className="spin" />
            Analyzing Weather &amp; Routes...
          </>
        ) : (
          <>
            <Navigation size={14} />
            Analyze Routes
          </>
        )}
      </button>

      {error && (
        <div className="error-banner" role="alert">
          <AlertCircle size={15} />
          <span>{error}</span>
        </div>
      )}
    </form>
  );
}
