import { useEffect, useMemo, useRef, useState } from 'react';
import { connect, init, use } from 'echarts/core';
import { BarChart, BoxplotChart, HeatmapChart, LineChart, ScatterChart } from 'echarts/charts';
import {
  AriaComponent, DataZoomComponent, GridComponent, LegendComponent, MarkAreaComponent, MarkLineComponent,
  MarkPointComponent, TitleComponent, TooltipComponent, VisualMapComponent,
} from 'echarts/components';
import { CanvasRenderer, SVGRenderer } from 'echarts/renderers';
import { Maximize2, Minimize2 } from 'lucide-react';
import { useTheme } from '../theme';
import { formatSolarTime } from '../solarTime';

use([
  CanvasRenderer, SVGRenderer, BarChart, BoxplotChart, HeatmapChart, LineChart, ScatterChart, AriaComponent,
  DataZoomComponent, GridComponent, LegendComponent, MarkAreaComponent, MarkLineComponent, MarkPointComponent,
  TitleComponent, TooltipComponent, VisualMapComponent,
]);

function mapAxis(axis, transform) {
  if (!axis) return undefined;
  return Array.isArray(axis) ? axis.map(transform) : transform(axis);
}

function tuneChart(option, isLight, description) {
  if (!option) return option;
  const ink = isLight ? '#253852' : '#edf4ff';
  const muted = isLight ? '#49617c' : '#aebfda';
  const line = isLight ? '#dce5f0' : '#263750';
  const surface = isLight ? '#ffffff' : '#111b2e';
  const fontFamily = '"Segoe UI", system-ui, sans-serif';
  const paintAxis = (axis) => ({
    ...axis,
    axisLabel: { ...axis.axisLabel, color: muted, fontSize: 12, hideOverlap: true },
    axisLine: { ...axis.axisLine, lineStyle: { ...axis.axisLine?.lineStyle, color: line } },
    nameTextStyle: { ...axis.nameTextStyle, color: muted, fontSize: 12 },
    splitLine: { ...axis.splitLine, lineStyle: { ...axis.splitLine?.lineStyle, color: line } },
  });
  const legend = option.legend && {
    type: 'plain', itemWidth: 17, itemHeight: 9, ...option.legend,
    textStyle: { ...option.legend.textStyle, color: ink, fontSize: 12 },
    pageTextStyle: { color: muted }, pageIconColor: ink, pageIconInactiveColor: line,
  };
  const hasTimeAxis = [option.xAxis].flat().some((axis) => axis?.type === 'time');
  const baseOption = {
    ...option,
    animation: false,
    textStyle: { ...option.textStyle, color: ink, fontFamily },
    aria: { enabled: Boolean(description), label: { description } },
    xAxis: mapAxis(option.xAxis, paintAxis),
    yAxis: mapAxis(option.yAxis, paintAxis),
    legend,
  };
  if (option.tooltip) {
    baseOption.tooltip = {
      ...option.tooltip,
      confine: true,
      triggerOn: 'mousemove|click',
      backgroundColor: surface,
      borderColor: line,
      textStyle: { ...option.tooltip.textStyle, color: ink, fontSize: 12, fontFamily },
      axisPointer: {
        ...option.tooltip.axisPointer,
        lineStyle: { ...option.tooltip.axisPointer?.lineStyle, color: muted, type: 'dashed' },
        label: {
          ...option.tooltip.axisPointer?.label,
          backgroundColor: surface,
          color: ink,
          ...(hasTimeAxis && {
            formatter: (point) => point.axisDimension === 'x'
              ? formatSolarTime(point.value)
              : Number(point.value).toLocaleString('en-IN', { maximumFractionDigits: 2 }),
          }),
        },
      },
    };
  }
  if (option.title) baseOption.title = { ...option.title, textStyle: { ...option.title.textStyle, color: muted } };
  if (option.visualMap) baseOption.visualMap = { ...option.visualMap, textStyle: { ...option.visualMap.textStyle, color: muted, fontSize: 11 } };
  if (Array.isArray(option.dataZoom)) {
    baseOption.dataZoom = option.dataZoom.map((zoom) => zoom.type === 'slider'
      ? {
          ...zoom, height: 21, borderColor: line, backgroundColor: surface,
          fillerColor: isLight ? 'rgba(45,108,169,.17)' : 'rgba(82,160,232,.2)',
          moveHandleSize: 8, handleSize: '110%', handleStyle: { color: isLight ? '#37689b' : '#85b9ee' },
          dataBackground: { lineStyle: { color: muted }, areaStyle: { color: line } },
          textStyle: { ...zoom.textStyle, color: muted },
        }
      : { ...zoom, zoomOnMouseWheel: 'ctrl', moveOnMouseMove: 'shift', moveOnMouseWheel: false }
    );
  }
  if (!option.grid) return baseOption;

  return {
    ...baseOption,
    media: [{
      query: { maxWidth: 460 },
      option: {
        xAxis: mapAxis(option.xAxis, (axis) => ({
          splitNumber: axis?.type === 'category' ? undefined : 3,
          axisLabel: { ...axis.axisLabel, fontSize: 11, hideOverlap: true, margin: 7 },
          nameTextStyle: { fontSize: 11 },
        })),
        yAxis: mapAxis(option.yAxis, (axis) => ({
          splitNumber: 4,
          axisLabel: { ...axis.axisLabel, fontSize: 11, hideOverlap: true },
          nameTextStyle: { fontSize: 11 },
        })),
        ...(legend && { legend: {
          type: option.series?.length > 3 ? 'scroll' : legend.type,
          itemWidth: 14, itemHeight: 10, itemGap: 8, textStyle: { fontSize: 11 },
        } }),
      },
    }, { option: {} }],
  };
}

export function EChart({
  option, group, description, className = 'h-72 w-full', onTimeSelect, cursorTimestamp, cursorRange,
}) {
  const containerRef = useRef(null);
  const chartRef = useRef(null);
  const { isLight } = useTheme();
  const timeSelection = useRef(null);
  const interactive = Boolean(onTimeSelect);
  const pointCount = option?.series?.reduce((total, series) => total + (series.data?.length || 0), 0) || 0;
  const renderer = pointCount > 1000 ? 'canvas' : 'svg';
  useEffect(() => {
    timeSelection.current = onTimeSelect;
  }, [onTimeSelect]);

  const themedOption = useMemo(() => {
    if (!interactive || !option?.series?.length) return tuneChart(option, isLight, description);
    return tuneChart({
      ...option,
      series: option.series.map((series, index) => index === 0 ? { ...series, id: 'selected-reading' } : series),
    }, isLight, description);
  }, [option, isLight, description, interactive]);

  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;

    const chart = init(el, undefined, { renderer });
    chartRef.current = chart;

    if (group) {
      chart.group = group;
      connect(group);
    }
    const selectTime = (event) => {
      if (!timeSelection.current) return;
      const pixel = [event.offsetX, event.offsetY];
      if (!chart.containPixel({ gridIndex: 0 }, pixel)) return;
      const timestamp = chart.convertFromPixel({ xAxisIndex: 0 }, pixel[0]);
      if (Number.isFinite(timestamp)) timeSelection.current(timestamp);
    };
    chart.getZr().on('click', selectTime);

    const observer = new ResizeObserver(() => {
      chart.resize();
    });
    observer.observe(el);

    return () => {
      observer.disconnect();
      chart.getZr().off('click', selectTime);
      chart.dispose();
      chartRef.current = null;
    };
  }, [group, renderer]);

  useEffect(() => {
    if (chartRef.current && themedOption) {
      chartRef.current.setOption(themedOption, { notMerge: true, lazyUpdate: true });
    }
  }, [themedOption, renderer]);

  useEffect(() => {
    if (!interactive || !option?.series?.length || !chartRef.current) return;
    const originalMarkLine = option.series[0].markLine;
    const originalMarkArea = option.series[0].markArea;
    chartRef.current.setOption({
      series: [{
        id: 'selected-reading',
        markLine: {
          silent: true, symbol: 'none', label: { show: false },
          ...originalMarkLine,
          data: [
            ...(originalMarkLine?.data || []),
            ...(Number.isFinite(cursorTimestamp) ? [{
              xAxis: cursorTimestamp, label: { show: false },
              lineStyle: { color: isLight ? '#245985' : '#a3dfff', type: 'dashed', width: 1.4 },
            }] : []),
          ],
        },
        markArea: {
          silent: true,
          ...originalMarkArea,
          data: [
            ...(originalMarkArea?.data || []),
            ...(cursorRange ? [[
              { xAxis: cursorRange.start, itemStyle: { color: 'rgba(79, 214, 251, 0.13)' } },
              { xAxis: cursorRange.end },
            ]] : []),
          ],
        },
      }],
    });
  }, [interactive, option, themedOption, cursorTimestamp, cursorRange, isLight, renderer]);

  return <div ref={containerRef} className={`solar-chart-plot ${className}`} />;
}

export function ChartCard({
  title,
  subtitle,
  badge,
  icon: Icon,
  option,
  group,
  heightClass = 'h-72',
  headerRight,
  headerLeft,
  lead,
  children,
  onTimeSelect,
  cursorTimestamp,
  cursorRange,
}) {
  const [expanded, setExpanded] = useState(false);
  const expandRef = useRef(null);
  const closeChart = () => {
    setExpanded(false);
    expandRef.current?.focus();
  };
  const plot = option && <EChart option={option} group={group} description={[title, subtitle].filter(Boolean).join('. ')}
    className={`${heightClass} w-full`} onTimeSelect={onTimeSelect} cursorTimestamp={cursorTimestamp} cursorRange={cursorRange} />;

  return (
    <>
      <div className="solar-chart-card">
        {headerLeft && lead}
        <div className="solar-chart-header">
          <div className={headerLeft ? 'sr-only' : 'solar-chart-header-main'}>
            {Icon && (
              <div className="solar-chart-icon">
                <Icon className="h-4 w-4" />
              </div>
            )}
            <div className="solar-chart-title-wrap">
              <h3>{title}</h3>
              {subtitle && <p className="solar-chart-description">{subtitle}</p>}
            </div>
          </div>
          {headerLeft}
          <div className="solar-chart-tools">
            {headerRight}
            {badge && (
              <span className="rounded-md border border-slate-700/80 bg-slate-950/80 px-2 py-0.5 font-mono text-[11px] text-slate-400">
                {badge}
              </span>
            )}
            <button
              ref={expandRef}
              onClick={() => setExpanded(true)}
              title="Expand chart"
              aria-label={`Expand ${title}`}
              className="solar-icon"
            >
              <Maximize2 className="h-3.5 w-3.5" />
            </button>
          </div>
        </div>
        {!headerLeft && lead}
        {plot}
        {children}
      </div>

      {expanded && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-3" onKeyDown={(event) => event.key === 'Escape' && closeChart()}>
          <div role="dialog" aria-modal="true" aria-label={title} className="solar-chart-dialog flex h-[88dvh] w-full max-w-6xl flex-col rounded-xl p-3 sm:p-5">
            <div className="mb-3 flex items-start justify-between gap-3">
              <div>
                <h3 className="text-base font-semibold">{title}</h3>
                {subtitle && <p className="solar-chart-description">{subtitle}</p>}
              </div>
              <button
                onClick={closeChart}
                className="solar-button shrink-0" autoFocus
              >
                <Minimize2 className="h-3.5 w-3.5" />
                Close
              </button>
            </div>
            <div className="min-h-0 flex-1">
              <EChart option={option} description={title} className="h-full w-full" onTimeSelect={onTimeSelect}
                cursorTimestamp={cursorTimestamp} cursorRange={cursorRange} />
            </div>
            {onTimeSelect && children}
          </div>
        </div>
      )}
    </>
  );
}
