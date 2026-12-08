// Words for the shade windows the server finds (solar_model/shade.py), so every page says the same thing. Times are hours: 13.5 is 13:30.
export const clockOf = (h) => `${String(Math.floor(h)).padStart(2, '0')}:${h % 1 ? '30' : '00'}`;
export const spanOf = (w) => `${clockOf(w.from)} to ${clockOf(w.to)}`;
// "from 13:00 to 16:00, even its better days reach only about 47% of ... (short on 7 of 8 days)"
export const shortfall = (w) => `from ${spanOf(w)}, even its better days reach only about ${w.pct}% of what a healthy plant of this size makes under a clear sky (short on ${w.lowDays} of ${w.days} days)`;
export const shortfalls = (lows) => (lows || []).map(shortfall).join('; and ');
// Shade that leaves some of the 08:00 to 16:00 stretch alone shows the panels and inverter can deliver.
export const partOfDay = (lows) => (lows || []).reduce((t, w) => t + w.to - w.from, 0) <= 6;
export const lookTimes = (lows) => (lows || []).map((w) => `${w.look} at about ${clockOf(Math.floor(w.from + w.to) / 2)}`).join(', and ');
