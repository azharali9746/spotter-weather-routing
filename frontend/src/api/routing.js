const DEFAULT_BASE_URL = import.meta.env.PROD ? '' : 'http://127.0.0.1:8000';
const RAW_BASE_URL =
  import.meta.env.VITE_API_BASE_URL !== undefined
    ? import.meta.env.VITE_API_BASE_URL
    : DEFAULT_BASE_URL;
export const API_BASE_URL = RAW_BASE_URL.replace(/\/+$/, '');

export async function analyzeRoutes({ origin, destination, loadWeightLb, departureTime }) {
  const payload = {
    origin: origin.trim(),
    destination: destination.trim(),
    load_weight_lb: loadWeightLb === '' || loadWeightLb == null ? 0 : Number(loadWeightLb),
  };

  if (departureTime && departureTime.trim()) {
    const parsed = new Date(departureTime);
    if (!Number.isNaN(parsed.getTime())) {
      payload.departure_time = parsed.toISOString();
    } else {
      payload.departure_time = departureTime.trim();
    }
  }

  let response;
  try {
    response = await fetch(`${API_BASE_URL}/api/analyze-routes/`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
      },
      body: JSON.stringify(payload),
    });
  } catch (err) {
    const target = API_BASE_URL || window.location.origin;
    throw new Error(
      `Unable to reach the routing backend at ${target}. Make sure the Django server is running.`
    );
  }

  let data = null;
  try {
    data = await response.json();
  } catch {
    data = null;
  }

  if (!response.ok) {
    const message =
      (data && (data.error || data.detail)) ||
      `Request failed with status ${response.status}.`;
    throw new Error(message);
  }

  return data;
}
