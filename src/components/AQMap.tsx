import React, { useState, useEffect, useCallback, useRef } from 'react';
import { MapContainer, TileLayer, Marker, Popup, useMap } from 'react-leaflet';
import 'leaflet/dist/leaflet.css';
import 'leaflet.heat';
import { formatPM25 } from '@/utils/aqiUtils';
import { X, LocateFixed } from 'lucide-react';
import L from 'leaflet';
import { useNavigate } from 'react-router-dom';
import { Crosshair } from 'lucide-react';
import { useSensors } from '@/hooks/useSensors';



// Fix for default marker icons in Leaflet with React
(L.Icon.Default.prototype as any)._getIconUrl = undefined;
L.Icon.Default.mergeOptions({
  iconRetinaUrl: 'https://unpkg.com/leaflet@1.9.4/dist/images/marker-icon-2x.png',
  iconUrl: 'https://unpkg.com/leaflet@1.9.4/dist/images/marker-icon.png',
  shadowUrl: 'https://unpkg.com/leaflet@1.9.4/dist/images/marker-shadow.png',
});

// AQI color = inner fill (health signal). Region color = outer ring
// (organizational/spatial signal). Both coexist on each marker.
const REGION_COLORS: Record<string, string> = {
  A: '#f59e0b', // amber — New Albany Industrial Park
  B: '#a855f7', // purple — Data Centers
  C: '#06b6d4', // teal — Other
};

const getRegionColor = (region?: string | null): string =>
  (region && REGION_COLORS[region]) || 'rgba(255,255,255,0.7)';

const STALE_COLOR = '#9ca3af';
const STALE_AFTER_MS = 2 * 60 * 60 * 1000;

/** True when a sensor hasn't sent PM2.5 for 2+ hours (or at all in 12 h). */
const isStale = (lastUpdated?: string | Date | null): boolean =>
  !lastUpdated || Date.now() - new Date(String(lastUpdated) + 'Z').getTime() > STALE_AFTER_MS;

const iconCache = new Map<string, L.DivIcon>();

const createColoredIcon = (aqiColor: string, regionColor?: string, stale = false) => {
  const ring = regionColor || 'rgba(255,255,255,0.7)';
  const cacheKey = `${aqiColor}|${ring}|${stale}`;
  const cached = iconCache.get(cacheKey);
  if (cached) return cached;
  const icon = L.divIcon({
    className: 'custom-div-icon',
    html: `<div style="background-color: ${aqiColor}; width: 42px; opacity: ${stale ? 0.45 : 0.85}; height: 42px; border-radius: 50%; box-shadow: 0 0 0 3px ${ring}, 0 0 0 5px ${aqiColor}30; display: flex; align-items: center; justify-content: center;"></div>`,
    iconSize: [42, 42],
    iconAnchor: [21, 21],
  });
  iconCache.set(cacheKey, icon);
  return icon;
};

// Small fixed nudge per sensor so co-located monitors don't sit exactly on
// top of each other. Derived from the id, so it's the same every render.
const stableOffset = (id: string, salt: number, range: number): number => {
  let h = salt;
  for (let i = 0; i < id.length; i++) h = (h * 31 + id.charCodeAt(i)) | 0;
  return ((h % 1000) / 1000) * range;
};

const FitBounds = ({ sensors, fitKey }: { sensors: any[]; fitKey: string }) => {
  const map = useMap();
  const fittedFor = useRef<string | null>(null);

  useEffect(() => {
    if (sensors.length > 0 && fittedFor.current !== fitKey) {
      fittedFor.current = fitKey;
      const bounds = L.latLngBounds(
        sensors.map((sensor) => [
          sensor.location.lat + stableOffset(sensor.id, 1, 0.0005),
          sensor.location.lng + stableOffset(sensor.id, 2, 0.0005),
        ])
      );
      if (bounds.isValid()) {
        map.fitBounds(bounds, {
          paddingTopLeft: [50, 50],
          paddingBottomRight: [150, 100],
          maxZoom: 13,
        });
        if (map.getZoom() < 10) {
          map.setZoom(10);
        }
      }
    }
  }, [map, sensors]);

  return null;
};

const CurrentLocationButton = () => {
  const map = useMap();
  const [isLocating, setIsLocating] = useState(false);
  const [userLocationMarker, setUserLocationMarker] = useState<L.Marker | null>(null);

  const handleLocate = useCallback(() => {
    setIsLocating(true);
    
    // First check if geolocation is supported
    if (!navigator.geolocation) {
      alert("Geolocation is not supported by your browser");
      setIsLocating(false);
      return;
    }

    // Request high accuracy position
    const options = {
      enableHighAccuracy: true,
      timeout: 5000,
      maximumAge: 0
    };

    navigator.geolocation.getCurrentPosition(
      (position) => {
        const { latitude, longitude } = position.coords;
        const latlng = L.latLng(latitude, longitude);
        map.flyTo(latlng, 15);

        if (userLocationMarker) {
          userLocationMarker.remove();
        }

        const newUserMarker = L.marker(latlng, {
          icon: L.divIcon({
            className: 'user-location-icon',
            html: `<div style="background-color: #7a9c1f; width: 16px; height: 16px; border-radius: 50%; border: 3px solid white; box-shadow: 0 0 0 2px #7a9c1f;"></div>`,
            iconSize: [22, 22],
            iconAnchor: [11, 11],
          })
        }).addTo(map).bindPopup("You are here!").openPopup();
        setUserLocationMarker(newUserMarker);
        setIsLocating(false);
      },
      (error) => {
        let errorMessage = "Could not access your location.";
        switch (error.code) {
          case error.PERMISSION_DENIED:
            errorMessage = "Location permission denied. Please enable location services in your browser settings.";
            break;
          case error.POSITION_UNAVAILABLE:
            errorMessage = "Location information is unavailable.";
            break;
          case error.TIMEOUT:
            errorMessage = "Location request timed out.";
            break;
        }
        alert(errorMessage);
        setIsLocating(false);
      },
      options
    );
  }, [map, userLocationMarker]);

  return (
    <button
      onClick={handleLocate}
      disabled={isLocating}
      className="absolute top-4 right-4 z-[1000] bg-card p-2.5 rounded-lg shadow-lg hover:bg-muted transition-colors disabled:opacity-60"
      title="Show my location"
      aria-label="Show my location"
    >
      {isLocating ? (
        <svg className="animate-spin h-5 w-5 text-primary" xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 24 24">
          <circle className="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="4"></circle>
          <path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z"></path>
        </svg>
      ) : (
        <LocateFixed className="h-5 w-5 text-foreground" />
      )}
    </button>
  );
};

const RecenterButton = ({ sensors }: { sensors: any[] }) => {
  const map = useMap();

  const handleRecenter = () => {
    if (sensors.length > 0) {
      const bounds = L.latLngBounds(
        sensors.map(sensor => [
          sensor.location.lat + stableOffset(sensor.id, 1, 0.0005),
          sensor.location.lng + stableOffset(sensor.id, 2, 0.0005)
        ])
      );
      if (bounds.isValid()) {
        map.fitBounds(bounds, { padding: [50, 50] });
      }
    }
  };

  return (
    <button
      onClick={handleRecenter}
      className="absolute top-16 right-4 z-[1000] bg-card p-2.5 rounded-lg shadow-lg hover:bg-muted transition-colors"
      title="Recenter to show all sensors"
      aria-label="Recenter map to all sensors"
    >
      <Crosshair className="h-5 w-5 text-foreground" />
    </button>
  );
};

const HeatmapLayer = ({ sensors, visible }: { sensors: any[]; visible: boolean }) => {
  const map = useMap();

  useEffect(() => {
    if (!visible || sensors.length === 0) {
      // Remove existing heat layer
      map.eachLayer((layer: any) => {
        if (layer._heat) map.removeLayer(layer);
      });
      return;
    }

    // Remove old heat layer first
    map.eachLayer((layer: any) => {
      if (layer._heat) map.removeLayer(layer);
    });

    const heatData: [number, number, number][] = sensors.map((s: any) => [
      s.location.lat,
      s.location.lng,
      Math.min(s.pm25 / 30, 1), // normalize intensity
    ]);

    const heat = (L as any).heatLayer(heatData, {
      radius: 45,
      blur: 35,
      maxZoom: 15,
      gradient: {
        0.0: '#4ade80',
        0.3: '#facc15',
        0.5: '#fb923c',
        0.7: '#f87171',
        0.9: '#c084fc',
        1.0: '#ef4444',
      },
    });

    heat.addTo(map);

    return () => {
      map.removeLayer(heat);
    };
  }, [map, sensors, visible]);

  return null;
};

const AQMap = () => {
  const navigate = useNavigate();
  const [selectedSensor, setSelectedSensor] = useState<string | null>(null);
  const { data: sensors = [], isLoading, error } = useSensors();
  const [mapInstance, setMapInstance] = useState<L.Map | null>(null);
  const [showHeatmap, setShowHeatmap] = useState(false);
  const [showMarkers, setShowMarkers] = useState(true);
  // Tile picker: Light is the standalone dashboard default; the embed
  // (which sits inside a dark Google Site) starts on Dark instead so it
  // blends with the host page. Users can switch via the picker either way.
  const isEmbedContext =
    typeof window !== 'undefined' && window.location.pathname.startsWith('/embed');
  const [mapStyle, setMapStyle] = useState<'light' | 'dark' | 'satellite'>(
    isEmbedContext ? 'dark' : 'light',
  );
  const [regionFilter, setRegionFilter] = useState<'all' | 'A' | 'B' | 'C'>('all');

  const visibleSensors = regionFilter === 'all'
    ? sensors
    : sensors.filter((s) => s.region === regionFilter);

  // Re-flow map when its container resizes (iframe resize, mobile rotation, etc.)
  useEffect(() => {
    if (!mapInstance) return;
    const container = mapInstance.getContainer();
    const ro = new ResizeObserver(() => {
      mapInstance.invalidateSize();
    });
    ro.observe(container);
    const onWinResize = () => mapInstance.invalidateSize();
    window.addEventListener('resize', onWinResize);
    return () => {
      ro.disconnect();
      window.removeEventListener('resize', onWinResize);
    };
  }, [mapInstance]);

  // Dark style uses the same OSM tiles as light but applies a CSS invert
  // filter (see .leaflet-tiles-dark in index.css). No API key needed, works
  // reliably at any zoom. Satellite swaps to Esri imagery.
  const tileUrls: Record<string, { url: string; attribution: string }> = {
    light: {
      url: 'https://tile.openstreetmap.org/{z}/{x}/{y}.png',
      attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
    },
    dark: {
      url: 'https://tile.openstreetmap.org/{z}/{x}/{y}.png',
      attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
    },
    satellite: {
      url: 'https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}',
      attribution: '&copy; Esri',
    },
  };

  if (error && isLoading) {
    return (
      <div className="relative w-full h-full rounded-xl shadow-sm overflow-hidden flex items-center justify-center bg-gray-50">
        <div className="text-center text-red-600 p-4 bg-red-100 rounded-lg">
          <h2 className="text-lg font-semibold">Error loading map data</h2>
          <p className="mt-1 text-sm">{error.message}</p>
        </div>
      </div>
    );
  }

  return (
    <div className="relative w-full h-full rounded-xl shadow-sm overflow-hidden">
      <MapContainer
        center={[39.9612, -82.9988]}
        zoom={13}
        minZoom={9}
        style={{ height: '100%', width: '100%' }}
        className="z-0"
        ref={(map) => setMapInstance(map)}
      >
        <TileLayer
          key={mapStyle}
          attribution={tileUrls[mapStyle].attribution}
          url={tileUrls[mapStyle].url}
          className={mapStyle === 'dark' ? 'leaflet-tiles-dark' : ''}
        />

        <CurrentLocationButton />

    <RecenterButton sensors={sensors} />


        {visibleSensors.length > 0 && <FitBounds sensors={visibleSensors} fitKey={regionFilter} />}

        <HeatmapLayer sensors={visibleSensors} visible={showHeatmap} />

        {showMarkers && visibleSensors.map((sensor) => {
          const position: [number, number] = [
            sensor.location.lat + stableOffset(sensor.id, 1, 0.0005),
            sensor.location.lng + stableOffset(sensor.id, 2, 0.0005)
          ];

          return (
            <Marker
              key={sensor.id}
              position={position}
              icon={createColoredIcon(
                isStale(sensor.lastUpdated) ? STALE_COLOR : sensor.aqiCategory?.color || STALE_COLOR,
                getRegionColor((sensor as any).region),
                isStale(sensor.lastUpdated),
              )}
              eventHandlers={{
                click: (e) => {
                  const map = e.target._map as L.Map;
                  const marker = e.target as L.Marker;
                  setSelectedSensor(sensor.id);

                  // On narrow viewports (iframes on phones) skip the big
                  // fly-to-zoom-15 because it pushes the popup off-screen.
                  // Let Leaflet's own autoPan + keepInView bring the popup
                  // into view instead.
                  const viewportWidth = map.getContainer().clientWidth;
                  if (viewportWidth >= 500 && map.getZoom() < 14) {
                    const latlng = marker.getLatLng();
                    map.flyTo(latlng, 14, { animate: true, duration: 0.4 });
                    map.once('zoomend moveend', () => {
                      if (marker.getPopup() && !marker.isPopupOpen()) marker.openPopup();
                    });
                  } else {
                    if (marker.getPopup() && !marker.isPopupOpen()) marker.openPopup();
                  }
                },
              }}
            >
              <Popup maxWidth={220} minWidth={180} autoPan keepInView autoPanPaddingTopLeft={[12, 64]} autoPanPaddingBottomRight={[12, 12]}>
                <div className="p-0.5 w-[180px]">
                  <div className="font-semibold text-sm leading-tight mb-1.5">
                    {(sensor as any).nickname || sensor.name}
                  </div>

                  <div className="flex items-center flex-wrap gap-1 mb-2">
                    {isStale(sensor.lastUpdated) ? (
                      <span className="text-[10px] inline-block px-1.5 py-0.5 rounded-full font-semibold bg-gray-200 text-gray-600">
                        Not reporting
                      </span>
                    ) : (
                      <span
                        className="text-[10px] inline-block px-1.5 py-0.5 rounded-full font-semibold"
                        style={{
                          backgroundColor: `${sensor.aqiCategory?.color || '#e5e7eb'}33`,
                          color: sensor.aqiCategory?.color || '#4b5563'
                        }}
                      >
                        {sensor.aqiCategory?.category || 'N/A'}
                      </span>
                    )}
                    {sensor.trend && sensor.trend !== 'steady' && (
                      <span
                        className="text-[10px] font-semibold text-gray-600"
                        title="Change over the last 30 minutes"
                      >
                        {sensor.trend === 'rising' ? '↑ rising' : '↓ falling'}
                      </span>
                    )}
                    {(sensor as any).region && (
                      <span
                        className="text-[10px] inline-flex items-center gap-1 px-1.5 py-0.5 rounded-full font-semibold"
                        style={{
                          backgroundColor: `${getRegionColor((sensor as any).region)}22`,
                          color: getRegionColor((sensor as any).region),
                        }}
                      >
                        <span
                          className="w-1.5 h-1.5 rounded-full"
                          style={{ backgroundColor: getRegionColor((sensor as any).region) }}
                        />
                        {(sensor as any).region}
                      </span>
                    )}
                  </div>

                  <div className="grid grid-cols-3 gap-1 text-[11px] mb-1">
                    <div className="text-center">
                      <div className="text-gray-500 text-[9px] uppercase">PM2.5</div>
                      <div className="font-semibold">{formatPM25(sensor.pm25)}</div>
                    </div>
                    <div className="text-center">
                      <div className="text-gray-500 text-[9px] uppercase">PM1</div>
                      <div className="font-semibold">{(sensor as any).pm1 != null ? (sensor as any).pm1.toFixed(1) : '—'}</div>
                    </div>
                    <div className="text-center">
                      <div className="text-gray-500 text-[9px] uppercase">Temp</div>
                      <div className="font-semibold">{sensor.temperature?.toFixed(0) ?? '—'}°C</div>
                    </div>
                  </div>
                  <div className="grid grid-cols-3 gap-1 text-[11px] mb-2">
                    <div className="text-center">
                      <div className="text-gray-500 text-[9px] uppercase">Humid</div>
                      <div className="font-semibold">{sensor.humidity?.toFixed(0) ?? '—'}%</div>
                    </div>
                    <div className="text-center">
                      <div className="text-gray-500 text-[9px] uppercase">VOC</div>
                      <div className="font-semibold">{(sensor as any).vocIndex != null ? Math.round((sensor as any).vocIndex) : '—'}</div>
                    </div>
                    <div className="text-center">
                      <div className="text-gray-500 text-[9px] uppercase">NOx</div>
                      <div className="font-semibold">{(sensor as any).noxIndex != null ? Math.round((sensor as any).noxIndex) : '—'}</div>
                    </div>
                  </div>

                  <div className="text-[9px] text-gray-500 text-center mb-1.5">
                    Updated {sensor.lastUpdated ? new Date(sensor.lastUpdated + 'Z').toLocaleString([], {
                      month: 'short',
                      day: 'numeric',
                      hour: 'numeric',
                      minute: '2-digit',
                    }) : '—'}
                  </div>

                  <button
                    className="w-full text-center bg-primary hover:bg-primary/90 text-primary-foreground text-[11px] font-semibold py-1 rounded transition-all"
                    onClick={(e) => {
                      e.stopPropagation();
                      navigate(`/dashboard?sensorId=${sensor.id}#charts`);
                    }}
                  >
                    View Details
                  </button>
                </div>
              </Popup>
            </Marker>
          );
        })}
      </MapContainer>

      {/* Region filter chips (top-left) */}
      <div className="absolute top-4 left-14 z-[1000] inline-flex items-center gap-1 bg-card/95 backdrop-blur-sm rounded-full shadow-md p-1 text-xs font-medium">
        {(['all', 'A', 'B', 'C'] as const).map((r) => {
          const selected = regionFilter === r;
          const chipColor = r === 'all' ? undefined : REGION_COLORS[r];
          return (
            <button
              key={r}
              onClick={() => setRegionFilter(r)}
              className={`px-2.5 py-1 [@media(pointer:coarse)]:py-2 rounded-full transition-all inline-flex items-center gap-1 ${
                selected ? 'bg-primary text-primary-foreground' : 'text-foreground/70 hover:bg-muted'
              }`}
              style={!selected && chipColor ? { color: chipColor } : undefined}
            >
              {chipColor && (
                <span
                  className="w-1.5 h-1.5 rounded-full"
                  style={{ backgroundColor: chipColor }}
                />
              )}
              {r === 'all' ? 'All' : r}
            </button>
          );
        })}
      </div>

      {/* Layer controls */}
      <div className="absolute bottom-4 left-4 z-[1000] flex flex-col gap-1.5">
        <button
          onClick={() => setMapStyle(mapStyle === 'light' ? 'dark' : mapStyle === 'dark' ? 'satellite' : 'light')}
          className="px-3 py-2.5 rounded-lg text-xs font-medium shadow-md bg-card text-foreground [@media(min-width:500px)]:hidden"
          aria-label="Change map style"
        >
          {mapStyle.charAt(0).toUpperCase() + mapStyle.slice(1)}
        </button>
        <button
          onClick={() => setShowMarkers(!showMarkers)}
          className={`px-3 py-1.5 [@media(pointer:coarse)]:py-2.5 rounded-lg text-xs font-medium shadow-md transition-all hidden [@media(min-width:500px)]:block ${
            showMarkers ? 'bg-primary text-primary-foreground' : 'bg-card text-foreground hover:bg-muted'
          }`}
        >
          Markers
        </button>
        <div className="mt-1 bg-card rounded-lg shadow-md overflow-hidden hidden [@media(min-width:500px)]:block">
          {(['light', 'dark', 'satellite'] as const).map((style) => (
            <button
              key={style}
              onClick={() => setMapStyle(style)}
              className={`block w-full px-3 py-1.5 [@media(pointer:coarse)]:py-2.5 text-xs font-medium transition-colors ${
                mapStyle === style ? 'bg-primary/15 text-primary' : 'text-foreground/80 hover:bg-muted'
              }`}
            >
              {style.charAt(0).toUpperCase() + style.slice(1)}
            </button>
          ))}
        </div>
      </div>

      {/* AQI Legend. On narrow iframes (<500px) renders as a floating "i"
          toggle to preserve map area; otherwise shows inline. */}
      <AQILegend />
    </div>
  );
};

const AQI_LEGEND_ITEMS = [
  { label: 'Good', color: '#4ade80' },
  { label: 'Moderate', color: '#facc15' },
  { label: 'Unhealthy for Sensitive', color: '#f97316' },
  { label: 'Unhealthy', color: '#ef4444' },
  { label: 'Very Unhealthy', color: '#8b5cf6' },
  { label: 'Hazardous', color: '#7f1d1d' },
];

const AQILegend = () => {
  const [open, setOpen] = useState(false);
  return (
    <>
      {/* Compact toggle shown ONLY on narrow iframes. */}
      <button
        onClick={() => setOpen((v) => !v)}
        aria-label="AQI legend"
        className="absolute bottom-16 right-4 z-[1001] bg-card text-foreground w-9 h-9 rounded-full shadow-md flex items-center justify-center text-sm font-semibold [@media(min-width:500px)]:hidden"
      >
        {open ? '×' : 'i'}
      </button>

      {/* Full legend: always visible at >=500px, toggleable below. */}
      <div
        className={`absolute bottom-28 right-4 [@media(min-width:500px)]:bottom-16 bg-card/90 backdrop-blur-md px-3 py-2.5 rounded-lg shadow-md text-xs z-[1000] ${
          open ? 'block' : 'hidden'
        } [@media(min-width:500px)]:block`}
      >
        <div className="font-medium mb-1.5 text-foreground">AQI (fill)</div>
        <div className="flex flex-col space-y-1 mb-3">
          {AQI_LEGEND_ITEMS.map((item) => (
            <div key={item.label} className="flex items-center gap-2">
              <div
                className="w-3 h-3 rounded-full border border-border"
                style={{ backgroundColor: item.color }}
              />
              <span className="text-foreground/80">{item.label}</span>
            </div>
          ))}
        </div>
        <div className="flex items-center gap-2 mb-3 -mt-1">
          <div className="w-3 h-3 rounded-full border border-border opacity-60" style={{ backgroundColor: '#9ca3af' }} />
          <span className="text-foreground/80">Not reporting</span>
        </div>
        <div className="font-medium mb-1.5 text-foreground">Region (ring)</div>
        <div className="flex flex-col space-y-1">
          {[
            { label: 'A — New Albany Industrial', color: REGION_COLORS.A },
            { label: 'B — Data Centers', color: REGION_COLORS.B },
            { label: 'C — Other', color: REGION_COLORS.C },
          ].map((item) => (
            <div key={item.label} className="flex items-center gap-2">
              <div
                className="w-3 h-3 rounded-full"
                style={{
                  backgroundColor: 'transparent',
                  boxShadow: `inset 0 0 0 2px ${item.color}`,
                }}
              />
              <span className="text-foreground/80">{item.label}</span>
            </div>
          ))}
        </div>
      </div>
    </>
  );
};

export default AQMap;