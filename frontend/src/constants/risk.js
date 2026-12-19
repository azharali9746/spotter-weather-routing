export const RISK_LEVELS = {
  0: {
    level: 0,
    key: 'LOW',
    label: 'Low',
    color: '#16a34a',
    bg: '#ecfdf3',
    border: '#bbf7d0',
    text: '#166534',
  },
  1: {
    level: 1,
    key: 'MODERATE',
    label: 'Moderate',
    color: '#eab308',
    bg: '#fefce8',
    border: '#fde047',
    text: '#854d0e',
  },
  2: {
    level: 2,
    key: 'HIGH',
    label: 'High',
    color: '#f97316',
    bg: '#fff7ed',
    border: '#fdba74',
    text: '#9a3412',
  },
  3: {
    level: 3,
    key: 'SEVERE',
    label: 'Severe',
    color: '#dc2626',
    bg: '#fef2f2',
    border: '#fca5a5',
    text: '#991b1b',
  },
  4: {
    level: 4,
    key: 'NO_TRAVEL',
    label: 'No Travel',
    color: '#7f1d1d',
    bg: '#450a0a',
    border: '#991b1b',
    text: '#fef2f2',
  },
};

export const RISK_ORDER = [0, 1, 2, 3, 4];

export function getRiskMeta(levelOrLabel) {
  if (typeof levelOrLabel === 'number' && RISK_LEVELS[levelOrLabel]) {
    return RISK_LEVELS[levelOrLabel];
  }
  const normalized = String(levelOrLabel || 'LOW').toUpperCase();
  const match = Object.values(RISK_LEVELS).find((item) => item.key === normalized);
  return match || RISK_LEVELS[0];
}

export function formatUtcShort(isoString) {
  if (!isoString) return '—';
  const date = new Date(isoString);
  if (Number.isNaN(date.getTime())) return isoString;
  const mon = date.toLocaleString('en-US', { month: 'short', timeZone: 'UTC' });
  const day = String(date.getUTCDate()).padStart(2, '0');
  const hh = String(date.getUTCHours()).padStart(2, '0');
  const mm = String(date.getUTCMinutes()).padStart(2, '0');
  return `${mon} ${day}, ${hh}:${mm} UTC`;
}

export function formatHourLabel(isoString) {
  if (!isoString) return '';
  const date = new Date(isoString);
  if (Number.isNaN(date.getTime())) return '';
  const hh = String(date.getUTCHours()).padStart(2, '0');
  return `${hh}:00Z`;
}

export function toDatetimeLocalValue(isoString) {
  if (!isoString) return '';
  const date = new Date(isoString);
  if (Number.isNaN(date.getTime())) return '';
  const pad = (n) => String(n).padStart(2, '0');
  return (
    `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}` +
    `T${pad(date.getHours())}:${pad(date.getMinutes())}`
  );
}
