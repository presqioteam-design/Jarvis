// A small dark map with the route drawn on it: Esri's dark grey basemap and its place names (no key) placed by hand,
// with the pickup, drop-off and road route as an SVG layer. Fits itself to whatever points it has.
import { useMemo } from "react";

const ESRI = "https://server.arcgisonline.com/ArcGIS/rest/services/Canvas";

export type Pt = { lat: number; lng: number; label?: string };

const TILE = 256;
const MAX_ZOOM = 15;

function project(p: Pt, z: number) {
  const s = TILE * 2 ** z;
  const lat = Math.max(-85, Math.min(85, p.lat)) * (Math.PI / 180);
  return { x: ((p.lng + 180) / 360) * s, y: ((1 - Math.log(Math.tan(lat) + 1 / Math.cos(lat)) / Math.PI) / 2) * s };
}

export default function RouteMap({ pickup, dropoff, path = [], options = [], width = 440, height = 230 }: {
  pickup?: Pt | null; dropoff?: Pt | null; path?: Pt[]; options?: Pt[]; width?: number; height?: number;
}) {
  const view = useMemo(() => {
    const pts = [pickup, dropoff, ...path, ...options].filter(Boolean) as Pt[];
    if (!pts.length) return null;
    const pad = 34;
    let z = MAX_ZOOM;
    if (pts.length > 1) {
      for (; z > 3; z--) {
        const xs = pts.map((p) => project(p, z).x), ys = pts.map((p) => project(p, z).y);
        if (Math.max(...xs) - Math.min(...xs) <= width - 2 * pad && Math.max(...ys) - Math.min(...ys) <= height - 2 * pad) break;
      }
    } else z = 13;
    const xs = pts.map((p) => project(p, z).x), ys = pts.map((p) => project(p, z).y);
    const cx = (Math.max(...xs) + Math.min(...xs)) / 2, cy = (Math.max(...ys) + Math.min(...ys)) / 2;
    const left = cx - width / 2, top = cy - height / 2;
    const tiles: { key: string; x: number; y: number; src: string; labels: string }[] = [];
    const n = 2 ** z;
    for (let tx = Math.floor(left / TILE); tx <= Math.floor((left + width) / TILE); tx++) {
      for (let ty = Math.floor(top / TILE); ty <= Math.floor((top + height) / TILE); ty++) {
        if (ty < 0 || ty >= n) continue;
        const wx = ((tx % n) + n) % n;
        tiles.push({ key: `${z}/${tx}/${ty}`, x: tx * TILE - left, y: ty * TILE - top,
          src: `${ESRI}/World_Dark_Gray_Base/MapServer/tile/${z}/${ty}/${wx}`,
          labels: `${ESRI}/World_Dark_Gray_Reference/MapServer/tile/${z}/${ty}/${wx}` });
      }
    }
    const at = (p: Pt) => { const q = project(p, z); return { x: q.x - left, y: q.y - top }; };
    return { tiles, at };
  }, [pickup, dropoff, path, options, width, height]);

  if (!view) return null;
  const a = pickup ? view.at(pickup) : null;
  const b = dropoff ? view.at(dropoff) : null;
  const line = path.length > 1 ? path.map(view.at).map((p) => `${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(" ") : "";
  return (
    <div className="route-map" style={{ width, height }}>
      {view.tiles.map((t) => <img key={t.key} src={t.src} alt="" draggable={false} style={{ left: t.x, top: t.y }} />)}
      {view.tiles.map((t) => <img key={`n${t.key}`} className="labels" src={t.labels} alt="" draggable={false}
        style={{ left: t.x, top: t.y }} />)}
      <svg width={width} height={height} viewBox={`0 0 ${width} ${height}`}>
        {line && <polyline key={line.length} className="route-line glow" points={line} />}
        {line && <polyline key={`l${line.length}`} className="route-line" points={line} />}
        {!line && a && b && <line className="route-guess" x1={a.x} y1={a.y} x2={b.x} y2={b.y} />}
        {options.map((o, i) => { const p = view.at(o); return (
          <g key={i} className="route-option"><circle cx={p.x} cy={p.y} r={9} /><text x={p.x} y={p.y + 4}>{i + 1}</text></g>
        ); })}
        {a && <g className="route-pin from"><circle cx={a.x} cy={a.y} r={10} /><text x={a.x} y={a.y + 4}>A</text></g>}
        {b && <g className="route-pin to"><circle cx={b.x} cy={b.y} r={10} /><text x={b.x} y={b.y + 4}>B</text></g>}
      </svg>
      <span className="route-credit">Esri, HERE, Garmin, © OpenStreetMap</span>
    </div>
  );
}
