import { useEffect, useRef } from 'react';
import { init, use } from 'echarts/core';
import { BarChart, LineChart, ScatterChart } from 'echarts/charts';
import { DataZoomComponent, GridComponent, MarkAreaComponent, MarkLineComponent, MarkPointComponent, TooltipComponent } from 'echarts/components';
import { SVGRenderer } from 'echarts/renderers';
import { useTheme } from '../theme';

use([LineChart, BarChart, ScatterChart, GridComponent, TooltipComponent, MarkLineComponent, MarkPointComponent, MarkAreaComponent, DataZoomComponent, SVGRenderer]);

// The chart engine lives in its own file so it is downloaded only when a chart scrolls into view.
export default function ChartCore({ build, deps, height = 260, label, onTime }) {
  const ref = useRef(null);
  const onTimeRef = useRef(onTime);
  onTimeRef.current = onTime;
  const { isLight } = useTheme();
  useEffect(() => {
    if (!ref.current) return undefined;
    const css = getComputedStyle(ref.current);
    const theme = {
      accent: css.getPropertyValue('--solar-accent').trim(), muted: css.getPropertyValue('--solar-muted').trim(),
      line: css.getPropertyValue('--solar-line').trim(), ink: css.getPropertyValue('--solar-ink').trim(), paper: css.getPropertyValue('--solar-paper').trim(),
    };
    const chart = init(ref.current, null, { renderer: 'svg' });
    const opt = build(theme);
    opt.animation = false;
    opt.tooltip = { confine: true, backgroundColor: theme.paper, borderColor: theme.line, textStyle: { color: theme.ink, fontSize: 12 }, ...opt.tooltip };
    chart.setOption(opt);
    if (onTimeRef.current) {
      chart.getZr().on('click', (e) => {
        const p = [e.offsetX, e.offsetY];
        if (chart.containPixel('grid', p)) onTimeRef.current?.(chart.convertFromPixel('grid', p)[0]);
      });
      ref.current.style.cursor = 'crosshair';
    }
    const ro = new ResizeObserver(() => chart.resize());
    ro.observe(ref.current);
    return () => { ro.disconnect(); chart.dispose(); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, isLight]);
  return <div ref={ref} style={{ minHeight: height, flex: `1 1 ${height}px`, width: '100%' }} role="img" aria-label={label} />;
}
