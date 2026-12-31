import React, { useEffect, useMemo, useState } from 'react';
import {
  AreaChart,
  Area,
  XAxis,
  YAxis,
  CartesianGrid,
  Tooltip,
  ReferenceArea,
  ResponsiveContainer,
} from 'recharts';
import { Loader2 } from 'lucide-react';
import { API } from '@/config/api';
import { apiGet, prefetch } from '@/lib/queryClient';
import { AQI_BREAKPOINTS, getAQICategory } from '@/utils/aqiUtils';

type Range = '24h' | '7d' | '30d';

interface AQIChartProps {
  type?: 'line' | 'bar';
  data?: any[];
  timeRange?: Range;
  sensorId?: string;
  selectedMetric?: string;
  height?: number;
  onDataLoaded?: () => void;
  onLoadingChange?: (loading: boolean) => void;
}

interface Point {
  label: string; // axis tick
  full: string;  // tooltip heading
  value: number | null;
}

const METRIC_NAMES: Record<string, string> = {
  'pm2.5': 'PM2.5', pm10: 'PM10', pm4: 'PM4', pm1: 'PM1',
  temperature: 'Temperature', humidity: 'Humidity', pressure: 'Pressure',
  voc: 'VOC index', nox: 'NOx index',
};

const METRIC_UNITS: Record<string, string> = {
  'pm2.5': 'µg/m³', pm10: 'µg/m³', pm4: 'µg/m³', pm1: 'µg/m³',
  temperature: '°C', humidity: '%', pressure: 'hPa', voc: '', nox: '',
};

const METRIC_COLORS: Record<string, string> = {
  pm10: '#65a30d', pm4: '#84cc16', pm1: '#7a9c1f',
  temperature: '#f97316', humidity: '#06b6d4', pressure: '#a855f7',
  voc: '#10b981', nox: '#f43f5e',
};

const DECIMALS: Record<string, number> = { humidity: 0, pressure: 0, voc: 0, nox: 0 };

const params = (range: Range, sensorId: string, metric: string) =>
  range === '24h'
    ? ([API.hourly, { sensor_id: sensorId, metric }] as const)
    : ([API.historical, { time_range: range, sensor_id: sensorId, metric }] as const);

const hourKey = (d: Date) => d.toISOString().slice(0, 13) + ':00:00';

/** 24 clock-hour slots ending now; hours with no readings stay empty so gaps show. */
function hourlyPoints(rows: any[], metric: string): Point[] {
  const byHour = new Map(rows.map((r) => [r.time, r[metric]]));
  const now = new Date();
  now.setUTCMinutes(0, 0, 0);
  const points: Point[] = [];
  for (let i = 23; i >= 0; i--) {
    const d = new Date(now.getTime() - i * 3600_000);
    const v = byHour.get(hourKey(d));
    points.push({
      label: d.toLocaleTimeString([], { hour: 'numeric' }),
      full: d.toLocaleString([], { weekday: 'short', hour: 'numeric', minute: '2-digit' }),
      value: typeof v === 'number' ? v : null,
    });
  }
  return points;
}

function dailyPoints(rows: any[], metric: string, range: Range): Point[] {
  const days = range === '7d' ? 7 : 30;
  const cutoff = Date.now() - days * 86_400_000;
  return rows
    .filter((r) => new Date(r.timestamp).getTime() > cutoff) // timestamps are local midnight
    .map((r) => {
      const d = new Date(r.timestamp);
      return {
        label: range === '7d'
          ? d.toLocaleDateString([], { weekday: 'short' })
          : d.toLocaleDateString([], { month: 'short', day: 'numeric' }),
        full: d.toLocaleDateString([], { weekday: 'short', month: 'short', day: 'numeric' }),
        value: typeof r[metric] === 'number' ? r[metric] : null,
      };
    });
}

function yDomain(metric: string, values: number[]): [number, number] {
  const max = values.length ? Math.max(...values) : 0;
  const min = values.length ? Math.min(...values) : 0;
  switch (metric) {
    case 'pm2.5': return [0, Math.max(12, Math.ceil(max * 1.25))]; // keeps the Good/Moderate line in view
    case 'humidity': return [0, 100];
    case 'temperature':
    case 'pressure': return [Math.floor(min - 3), Math.ceil(max + 3)]; // can go below 0 °C
    case 'voc': return [0, Math.max(200, Math.ceil(max * 1.2))];
    case 'nox': return [0, Math.max(5, Math.ceil(max * 1.2))];
    default: return [0, Math.max(10, Math.ceil(max * 1.25))];
  }
}

const AQIChart: React.FC<AQIChartProps> = ({
  timeRange = '24h',
  sensorId,
  height = 300,
  selectedMetric = 'pm2.5',
  onDataLoaded,
  onLoadingChange,
}) => {
  const metric = selectedMetric;
  const [points, setPoints] = useState<Point[]>([]);
  // What the points on screen are, which lags the selection while the next range/metric loads.
  const [shown, setShown] = useState<{ range: Range; metric: string }>({ range: timeRange, metric: selectedMetric })
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(false);

  useEffect(() => {
    if (!sensorId) return;
    let cancelled = false; // a newer selection wins even if an older request finishes later
    setLoading(true);
    onLoadingChange?.(true);
    setError(false);

    const [url, query] = params(timeRange, sensorId, metric);
    apiGet(url, query)
      .then(({ data }) => {
        if (cancelled) return;
        setPoints(timeRange === '24h' ? hourlyPoints(data, metric) : dailyPoints(data, metric, timeRange));
        setShown({ range: timeRange, metric });
        onDataLoaded?.();
      })
      .catch(() => { if (!cancelled) setError(true); })
      .finally(() => {
        if (cancelled) return;
        setLoading(false);
        onLoadingChange?.(false);
      });

    // If the viewer stays on this sensor and metric, load the other ranges in
    // the background so switching to them is instant.
    const warm = setTimeout(() => {
      (['24h', '7d', '30d'] as Range[])
        .filter((r) => r !== timeRange)
        .forEach((r) => {
          const [u, q] = params(r, sensorId, metric);
          prefetch(u, q);
        });
    }, 1000);

    return () => { cancelled = true; clearTimeout(warm); };
  }, [sensorId, timeRange, metric]);

  const values = useMemo(
    () => points.map((p) => p.value).filter((v): v is number => v != null),
    [points],
  );
  const m = shown.metric;
  const [yMin, yMax] = yDomain(m, values);
  const unit = METRIC_UNITS[m] ?? '';
  const decimals = DECIMALS[m] ?? 1;
  const isPM25 = m === 'pm2.5';
  const color = METRIC_COLORS[m] ?? '#64748b';
  const gradientId = `fill-${m.replace(/[^a-z0-9]/gi, '')}`;

  // AQI category bands behind PM2.5, edge to edge (9.0 to 35.4, not 9.1).
  const bands = isPM25
    ? AQI_BREAKPOINTS.map((bp, i) => ({
        from: i === 0 ? 0 : AQI_BREAKPOINTS[i - 1].max,
        to: bp.max,
        color: bp.color,
        name: bp.category === 'Unhealthy for Sensitive Groups' ? 'Sensitive groups' : bp.category,
      })).filter((b) => b.from < yMax)
    : [];

  const ChartTooltip = ({ active, payload }: any) => {
    if (!active || !payload?.length) return null;
    const p: Point = payload[0].payload;
    if (p.value == null) return null;
    const cat = isPM25 ? getAQICategory(p.value) : null;
    return (
      <div className="rounded-lg border border-border bg-popover px-3 py-2 text-sm text-popover-foreground shadow-md">
        <p className="text-xs text-muted-foreground">{p.full}</p>
        <p className="font-semibold tabular-nums">
          {p.value.toFixed(decimals)} {unit}
        </p>
        {cat && (
          <p className="flex items-center gap-1.5 text-xs">
            <span className="h-2 w-2 rounded-full" style={{ backgroundColor: cat.color }} />
            {cat.category}
          </p>
        )}
      </div>
    );
  };

  if (error && points.length === 0) {
    return (
      <div className="flex items-center justify-center rounded-lg bg-muted/40 text-sm text-muted-foreground" style={{ height }}>
        Couldn't load this chart. Try again in a minute.
      </div>
    );
  }

  if (points.length === 0) {
    return (
      <div className="flex items-center justify-center rounded-lg bg-muted/40 animate-pulse" style={{ height }}>
        <Loader2 className="h-5 w-5 animate-spin text-muted-foreground" />
      </div>
    );
  }

  return (
    <div className="relative">
      {loading && (
        <div className="absolute right-2 top-2 z-10 flex items-center gap-1.5 rounded-full border border-border bg-background/90 px-2.5 py-1 text-xs text-muted-foreground shadow-sm">
          <Loader2 className="h-3.5 w-3.5 animate-spin" />
          Loading
        </div>
      )}
      {!loading && values.length === 0 && (
        <div className="absolute inset-0 z-10 flex items-center justify-center text-sm text-muted-foreground">
          No {METRIC_NAMES[m] ?? m} readings in this range.
        </div>
      )}
      <div className={`transition-opacity duration-200 ${loading ? 'opacity-40' : 'opacity-100'} text-slate-700 dark:text-slate-200`}>
        <ResponsiveContainer width="100%" height={height}>
          <AreaChart data={points} margin={{ top: 8, right: 8, left: 0, bottom: 0 }}>
            <defs>
              <linearGradient id={gradientId} x1="0" y1="0" x2="0" y2="1">
                <stop offset="0%" stopColor={color} stopOpacity={0.35} />
                <stop offset="100%" stopColor={color} stopOpacity={0.02} />
              </linearGradient>
            </defs>
            {bands.map((b) => (
              <ReferenceArea
                key={b.name}
                y1={b.from}
                y2={Math.min(b.to, yMax)}
                fill={b.color}
                fillOpacity={0.13}
                strokeOpacity={0}
                ifOverflow="hidden"
                label={
                  (Math.min(b.to, yMax) - b.from) / yMax > 0.12
                    ? { value: b.name, position: 'insideTopRight', fontSize: 10, fill: '#64748b' }
                    : undefined
                }
              />
            ))}
            <CartesianGrid vertical={false} stroke="#94a3b8" strokeOpacity={0.2} />
            <XAxis
              dataKey="label"
              tick={{ fontSize: 11, fill: '#94a3b8' }}
              tickLine={false}
              axisLine={false}
              interval="preserveStartEnd"
              minTickGap={shown.range === '24h' ? 28 : 16}
            />
            <YAxis
              domain={[yMin, yMax]}
              allowDataOverflow
              tick={{ fontSize: 11, fill: '#94a3b8' }}
              tickLine={false}
              axisLine={false}
              width={44}
            />
            <Tooltip content={<ChartTooltip />} cursor={{ stroke: '#94a3b8', strokeDasharray: '3 3' }} />
            <Area
              type="monotone"
              dataKey="value"
              stroke={isPM25 ? 'currentColor' : color}
              strokeWidth={2}
              fill={isPM25 ? 'none' : `url(#${gradientId})`}
              dot={false}
              activeDot={{ r: 5, stroke: '#fff', strokeWidth: 2, fill: isPM25 ? '#334155' : color }}
              connectNulls={false}
              isAnimationActive={false}
            />
          </AreaChart>
        </ResponsiveContainer>
      </div>
      <p className="mt-1 text-center text-xs text-muted-foreground">
        {shown.range === '24h' ? 'Hourly' : 'Daily'} averages{unit ? `, ${unit}` : ''}
      </p>
    </div>
  );
};

export default AQIChart;
