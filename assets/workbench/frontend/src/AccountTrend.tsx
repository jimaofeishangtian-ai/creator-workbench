import { useEffect, useId, useRef, useState } from "react";
import { ChevronLeft, ChevronRight } from "lucide-react";

export const measures = {
  followers: "粉丝总量", net: "每日净增", views: "每日播放", published: "每日投稿",
  completion: "每日完播率", five_seconds: "5 秒留存", two_second_exit: "2 秒跳出",
};
export type Metric = keyof typeof measures;
export type Day = { day: string } & Partial<Record<Metric, number>>;

const compact = new Intl.NumberFormat("zh-CN", { notation: "compact", maximumFractionDigits: 1 });
const rate = (metric: Metric) => ["completion", "five_seconds", "two_second_exit"].includes(metric);
export const shortDate = (date: string) => date.slice(5).replace("-", "/");
const fullValue = (metric: Metric, value?: number) => value == null ? "暂无数据"
  : rate(metric) ? `${(value * 100).toFixed(2)}%` : value.toLocaleString("zh-CN");
const tickValue = (metric: Metric, value: number) => rate(metric)
  ? `${Number((value * 100).toFixed(2))}%` : compact.format(value);

function scale(values: number[], metric: Metric, line: boolean) {
  const min = line ? Math.min(...values) : Math.min(0, ...values);
  const max = line ? Math.max(...values) : Math.max(0, ...values);
  const interval = (max - min || (rate(metric) ? .04 : 4)) / 4;
  const magnitude = 10 ** Math.floor(Math.log10(interval));
  const step = Math.max(rate(metric) ? .0001 : 1, magnitude * ([1, 2, 2.5, 5, 10].find(n => n * magnitude >= interval) ?? 10));
  const low = Math.floor(min / step) * step;
  const high = Math.max(low + step, Math.ceil(max / step) * step);
  const ticks = Array.from({length: Math.round((high - low) / step) + 1},
    (_, i) => Number((low + i * step).toPrecision(10)));
  return { low, high, ticks };
}

export default function AccountTrend({ days, metric, active, onDay, peakDay }: {
  days: Day[]; metric: Metric; active: number; onDay: (index: number) => void; peakDay?: string;
}) {
  const parent = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(0);
  const id = useId();

  useEffect(() => {
    const box = parent.current;
    if (!box) return;
    const observer = new ResizeObserver(([entry]) => setWidth(Math.round(entry.contentRect.width)));
    observer.observe(box);
    return () => observer.disconnect();
  }, []);

  const points = days.map(day => day[metric]);
  const values = points.filter((value): value is number => value != null);
  const focus = days[active];
  const line = metric === "followers";
  const height = 218;
  const left = width < 390 ? 44 : 52, right = 11, top = 12, bottom = height - 28;
  const plotWidth = width - left - right;
  const ready = values.length > 0 && plotWidth > 0;
  const { low, high, ticks } = scale(values.length ? values : [0], metric, line);
  const spacing = plotWidth / days.length;
  const x = (index: number) => left + (index + .5) * spacing;
  const y = (value: number) => bottom - (value - low) * (bottom - top) / (high - low);
  const last = days.length - 1;
  const labelCount = width < 345 ? 4 : width < 540 ? 5 : 6;
  const labels = Array.from({length: labelCount}, (_, i) => Math.round(i * last / (labelCount - 1)));
  const segments: string[][] = [];
  points.forEach((value, i) => {
    if (value == null) return;
    if (i === 0 || points[i - 1] == null) segments.push([]);
    segments[segments.length - 1].push(`${x(i)},${y(value)}`);
  });

  return <div className={`account-trend ${line ? "is-followers" : "is-bars"}`}>
    <div className="account-trend-plot" ref={parent}>
      {!values.length && <div className="account-chart-empty">此区间暂无{measures[metric]}数据</div>}
      {ready && <svg width={width} height={height} viewBox={`0 0 ${width} ${height}`} role="img" aria-label={`30 天${measures[metric]}趋势`}>
        <defs><linearGradient id={id} x1="0" x2="0" y1="0" y2="1" gradientUnits="objectBoundingBox">
          <stop offset="0%" stopColor="currentColor" stopOpacity=".20"/>
          <stop offset="100%" stopColor="currentColor" stopOpacity="0"/>
        </linearGradient></defs>
        {ticks.map(tick => <g key={tick} className="account-chart-axis">
          <line className={tick === 0 ? "zero" : ""} x1={left} x2={width - right} y1={y(tick)} y2={y(tick)}/>
          <text x={left - 8} y={y(tick) + 4} textAnchor="end">{tickValue(metric, tick)}</text>
        </g>)}
        {labels.map(index => <text key={index} className="account-chart-axis" x={x(index)} y={height - 7}
          textAnchor={index === last ? "end" : index === 0 ? "start" : "middle"}>{shortDate(days[index].day)}</text>)}
        {line && segments.map(segment => {
          const start = segment[0].split(",")[0], end = segment[segment.length - 1].split(",")[0];
          return <g key={start}>
            {segment.length > 1 && <polygon points={`${start},${bottom} ${segment.join(" ")} ${end},${bottom}`} fill={`url(#${id})`}/>}
            <polyline points={segment.join(" ")} className="account-chart-line"/>
          </g>;
        })}
        {!line && points.map((value, index) => {
          if (value == null) return null;
          const base = y(0);
          return <rect key={days[index].day} x={x(index) - spacing * .33} width={spacing * .66}
            y={value === 0 ? base - 1 : Math.min(base, y(value))} height={Math.max(1, Math.abs(base - y(value)))}
            rx={Math.min(3, spacing * .19)}
            className={`account-chart-bar${value < 0 ? " negative" : ""}${days[index].day === peakDay ? " peak" : ""}${index === active ? " active" : ""}`}/>;
        })}
        <line className="account-chart-cursor" x1={x(active)} x2={x(active)} y1={top} y2={bottom}/>
        {line && points.map((value, index) => value != null && (index === active || (points[index-1] == null && points[index+1] == null))
          ? <circle key={days[index].day} className="account-chart-dot" cx={x(index)} cy={y(value)} r={index === active ? 5 : 3}/> : null)}
        {days.map((day, index) => <rect key={day.day} x={left + index * spacing} width={spacing} y={top} height={bottom - top}
          fill="transparent" onPointerEnter={event => { if (event.pointerType !== "touch") onDay(index); }} onClick={() => onDay(index)}>
          <title>{day.day} · {fullValue(metric, day[metric])}</title>
        </rect>)}
      </svg>}
    </div>
    {values.length > 0 && <div className="account-trend-readout">
      <div><span className="account-series-swatch" aria-hidden="true"/><time dateTime={focus.day}>{shortDate(focus.day)}</time><b>{fullValue(metric, focus[metric])}</b></div>
      <div className="account-trend-arrows">
        <button type="button" className="icon-button" aria-label={`${measures[metric]}前一天`} disabled={active === 0} onClick={() => onDay(active - 1)}><ChevronLeft size={17}/></button>
        <button type="button" className="icon-button" aria-label={`${measures[metric]}后一天`} disabled={active === last} onClick={() => onDay(active + 1)}><ChevronRight size={17}/></button>
      </div>
    </div>}
  </div>;
}
