import { useMemo } from 'react';
import { ArrowUpRight, Sun, Thermometer, UtilityPole } from 'lucide-react';
import { readingNumber } from '../insights';
import { formatSolarTime, historyLine } from '../solarTime';
import { useTheme } from '../theme';
import { EChart } from './EChart';

const GRID_GUIDE = 245;
const readGrid = (row) => {
  const voltage = readingNumber(row.RVolt);
  return voltage > 0 ? voltage : null;
};
const readTemperature = (row) => readingNumber(row.invTemperation);
const readArrayPower = (row) => readingNumber(row.pvPower ?? row.pv1Power);

function trendOption(rows, { read, color, unit, guide, guideColor, min, max }) {
  if (!rows.some((row) => read(row) !== null)) return null;
  return {
    color: [color],
    grid: { left: 35, right: 12, top: 8, bottom: 20 },
    xAxis: {
      type: 'time', splitNumber: 3, axisTick: { show: false },
      axisLabel: { formatter: (value) => formatSolarTime(value).slice(-5), showMinLabel: true, showMaxLabel: true },
      splitLine: { show: false },
    },
    yAxis: {
      type: 'value', splitNumber: 2, scale: true, min, max,
      axisLabel: { formatter: (value) => `${value}${unit}` },
    },
    series: [{
      type: 'line', showSymbol: false, connectNulls: false, data: historyLine(rows, read),
      lineStyle: { width: 2 },
      ...(guide == null ? { areaStyle: { opacity: .11 } } : {
        markLine: {
          silent: true, symbol: 'none', label: { show: false },
          lineStyle: { color: guideColor, type: 'dashed' }, data: [{ yAxis: guide }],
        },
      }),
    }],
  };
}

export default function OperatingTrends({ rows, hours, insights, capacity, onOpen }) {
  const { isLight } = useTheme();
  const trends = useMemo(() => {
    const gridColor = isLight ? '#00758e' : '#55d2fa';
    const thermalColor = isLight ? '#7446ad' : '#bcacf9';
    const arrayColor = isLight ? '#a6610c' : '#ffc15c';
    const guideColor = isLight ? '#9f3f44' : '#f69995';
    const readUtilization = (row) => {
      const power = readArrayPower(row);
      return power !== null && power >= 0 && capacity > 0 ? power / capacity * 100 : null;
    };
    const format = (value, unit) => value == null ? null : `${Number(value.toFixed(1))} ${unit}`;
    return [
      {
        id: 'grid', title: 'Grid voltage · Phase R', icon: UtilityPole, color: gridColor,
        peak: format(insights.maxGridVoltV, 'V'),
        context: `${insights.overVoltCount} readings at or above the ${GRID_GUIDE} V guide`,
        option: trendOption(rows, {
          read: readGrid, color: gridColor, unit: '', guide: GRID_GUIDE, guideColor,
          min: ({ min }) => Math.min(235, Math.floor(min / 5) * 5),
          max: ({ max }) => Math.max(250, Math.ceil(max / 5) * 5),
        }),
      },
      {
        id: 'inverter', title: 'Inverter temperature', icon: Thermometer, color: thermalColor,
        peak: format(insights.maxInvTempC, '°C'), read: readTemperature,
        context: 'FoxESS inverter temperature sensor',
        option: trendOption(rows, { read: readTemperature, color: thermalColor, unit: '°' }),
      },
      {
        id: 'solar', title: 'Array utilization', icon: Sun, color: arrayColor,
        peak: insights.capacityPct == null ? null : `${Math.round(insights.capacityPct)}%`, read: readArrayPower,
        context: capacity > 0 ? `DC power as a share of ${capacity} kWp rated capacity` : 'Installed DC capacity is unavailable',
        option: trendOption(rows, {
          read: readUtilization, color: arrayColor, unit: '%', guide: 100, guideColor: arrayColor,
          min: 0, max: ({ max }) => Math.max(100, Math.ceil(max / 20) * 20),
        }),
      },
    ];
  }, [rows, capacity, insights, isLight]);

  return (
    <section className="operating-trends" aria-label={`Operating trends for the last ${hours} hours`}>
      {trends.map(({ id, title, icon: Icon, color, peak, option, context, read }) => (
        <article className="solar-panel operating-trend" key={id} style={{ '--trend-color': color }}>
          <button className="trend-heading" onClick={() => onOpen(id, read)} disabled={!option}
            aria-label={`Inspect ${title.toLowerCase()}`}>
            <span><Icon size={16} aria-hidden="true" /> {title}</span>
            {peak && <strong>{peak}<small> peak</small></strong>}
            <ArrowUpRight size={15} aria-hidden="true" />
          </button>
          {option ? <EChart option={option} className="operating-trend-plot" description={`${title} over time, IST. ${context}`} />
            : <p className="trend-unavailable">No readings in this window</p>}
          {option && <p>{context}</p>}
        </article>
      ))}
    </section>
  );
}
