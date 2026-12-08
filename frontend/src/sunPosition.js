// Where the sun is in the sky: azimuth (compass degrees, 0 = north, clockwise) and elevation (degrees above the horizon).
// NOAA's simple formulas; good to about a degree, which is plenty for a picture of a roof. Time is Indian Standard Time (UTC+5:30, meridian 82.5 E).
import { sunTimes } from './siteProfile.js';

const rad = (d) => (d * Math.PI) / 180;
const deg = (r) => (r * 180) / Math.PI;

// The day's sun path as Indian-time hours, starting and ending exactly at the sunrise and sunset the rest of the app shows.
export function sunHours(latitude, longitude, isoDate, step = 0.2) {
  const sun = sunTimes(isoDate, latitude, longitude);
  if (!sun) return [];
  const hour = (ts) => Math.floor((ts - Date.parse(`${isoDate}T00:00:00+05:30`)) / 60_000) / 60;
  const rise = hour(sun.sunrise); const set = hour(sun.sunset);
  const out = [rise];
  for (let t = Math.ceil(rise / step) * step; t < set; t += step) if (t > rise) out.push(t);
  return [...out, set];
}

export function sunPosition(latitude, longitude, isoDate, hourIST) {
  const t = Date.parse(`${isoDate}T00:00:00Z`);
  const dayOfYear = Math.floor((t - Date.parse(`${isoDate.slice(0, 4)}-01-01T00:00:00Z`)) / 86_400_000) + 1;
  const decl = rad(23.45 * Math.sin(rad((360 / 365) * (284 + dayOfYear))));
  const b = rad((360 / 365) * (dayOfYear - 81));
  const eot = 9.87 * Math.sin(2 * b) - 7.53 * Math.cos(b) - 1.5 * Math.sin(b); // minutes
  const solarMinutes = hourIST * 60 + 4 * (longitude - 82.5) + eot;
  const ha = rad((solarMinutes / 60 - 12) * 15);
  const lat = rad(latitude);
  const elevation = Math.asin(Math.sin(lat) * Math.sin(decl) + Math.cos(lat) * Math.cos(decl) * Math.cos(ha));
  const azimuth = (deg(Math.atan2(Math.sin(ha), Math.cos(ha) * Math.sin(lat) - Math.tan(decl) * Math.cos(lat))) + 180 + 360) % 360;
  return { azimuth, elevation: deg(elevation) };
}

const POINTS = ['north', 'north-north-east', 'north-east', 'east-north-east', 'east', 'east-south-east', 'south-east', 'south-south-east', 'south', 'south-south-west', 'south-west', 'west-south-west', 'west', 'west-north-west', 'north-west', 'north-north-west'];
export const compassWords = (az) => POINTS[Math.round((((az % 360) + 360) % 360) / 22.5) % 16];
