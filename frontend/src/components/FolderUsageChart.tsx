import { useQuery } from "@tanstack/react-query";
import { useMemo, useRef, useState, type FocusEvent, type PointerEvent } from "react";
import { api } from "../api";
import { t, tn } from "../i18n";
import { bytes, cx } from "../util";

interface FolderGroup {
  path: string;
  library: string;
  size: number;
  count: number;
}

interface FolderStats {
  level: number;
  total_size: number;
  total_files: number;
  groups: FolderGroup[];
}

interface Slice {
  key: string;
  label: string;
  size: number;
  count: number;
  share: number;
  color: string;
  folders?: number; // how many folders "Other" stands for
}

// Categorical slots 1-5 in fixed order (validated light + dark), "Other" in the muted gray.
const SLOT_VARS = ["var(--series-1)", "var(--series-2)", "var(--series-3)", "var(--series-4)", "var(--series-5)"];
const OTHER_COLOR = "var(--series-other)";
const MAX_SLICES = 5;

const LEVELS: { level: number; label: string }[] = [
  { level: 0, label: "Libraries" },
  { level: 1, label: "Top-level folders" },
  { level: 2, label: "Subfolders" },
];

function toSlices(stats: FolderStats): Slice[] {
  const total = stats.total_size || 1;
  const slices: Slice[] = stats.groups.slice(0, MAX_SLICES).map((g, i) => ({
    key: g.path,
    label: g.path,
    size: g.size,
    count: g.count,
    share: g.size / total,
    color: SLOT_VARS[i],
  }));
  const rest = stats.groups.slice(MAX_SLICES);
  if (rest.length) {
    const size = rest.reduce((n, g) => n + g.size, 0);
    slices.push({
      key: "__other",
      label: t("Other ({n} folders)", { n: rest.length }),
      size,
      count: rest.reduce((n, g) => n + g.count, 0),
      share: size / total,
      color: OTHER_COLOR,
      folders: rest.length,
    });
  }
  return slices;
}

function slicePath(cx0: number, cy0: number, r: number, start: number, end: number): string {
  const p = (a: number) => [cx0 + r * Math.cos(a), cy0 + r * Math.sin(a)];
  const [x0, y0] = p(start);
  const [x1, y1] = p(end);
  const large = end - start > Math.PI ? 1 : 0;
  return `M ${cx0} ${cy0} L ${x0} ${y0} A ${r} ${r} 0 ${large} 1 ${x1} ${y1} Z`;
}

const pct = (share: number) => `${(share * 100).toFixed(share < 0.1 ? 1 : 0)}%`;

/** Pie chart of disk usage per folder (from the database — no disk access). */
export default function FolderUsageChart() {
  const [level, setLevel] = useState(1);
  const [active, setActive] = useState<string | null>(null);
  const [tip, setTip] = useState<{ x: number; y: number } | null>(null);
  const [showAll, setShowAll] = useState(false);
  const boxRef = useRef<HTMLDivElement>(null);
  const { data } = useQuery({
    queryKey: ["folder-stats", level],
    queryFn: () => api.get<FolderStats>(`/admin/stats/folders?level=${level}`),
  });
  const slices = useMemo(() => (data ? toSlices(data) : []), [data]);
  const largest = data?.groups[0];
  const hovered = slices.find((s) => s.key === active) ?? null;

  const R = 100;
  const C = 110;
  let angle = -Math.PI / 2;
  const arcs = slices.map((s) => {
    const start = angle;
    angle += s.share * Math.PI * 2;
    return { ...s, start, end: angle };
  });

  const placeTip = (clientX: number, clientY: number) => {
    const box = boxRef.current?.getBoundingClientRect();
    if (box) setTip({ x: clientX - box.left, y: clientY - box.top });
  };
  const onMove = (key: string) => (e: PointerEvent<SVGElement>) => {
    setActive(key);
    placeTip(e.clientX, e.clientY);
  };
  const onFocus = (key: string) => (e: FocusEvent<SVGElement>) => {
    setActive(key);
    const r = e.currentTarget.getBoundingClientRect();
    placeTip(r.left + r.width / 2, r.top + r.height / 2);
  };
  const clear = () => {
    setActive(null);
    setTip(null);
  };

  return (
    <section className="panel">
      <div className="row gap wrap center-v">
        <div className="panel-title grow" style={{ margin: 0 }}>
          {t("Disk usage by folder")}
        </div>
        <div className="segmented small">
          {LEVELS.map((l) => (
            <button key={l.level} className={cx(level === l.level && "active")} onClick={() => setLevel(l.level)}>
              {t(l.label)}
            </button>
          ))}
        </div>
      </div>

      {!data ? (
        <div className="page-loading" style={{ height: 240 }} />
      ) : !data.groups.length ? (
        <div className="muted mt">{t("No files in the libraries yet.")}</div>
      ) : (
        <>
          {largest && (
            <p className="usage-headline">
              {t("Largest")}: <b className="break">{largest.path}</b> — <b>{bytes(largest.size)}</b>{" "}
              <span className="muted">
                ({pct(largest.size / (data.total_size || 1))} {t("of")} {bytes(data.total_size)}, {tn(largest.count, "{n} file", "{n} files")})
              </span>
            </p>
          )}
          <div className="usage-chart">
            <div className="pie-box" ref={boxRef} onPointerLeave={clear}>
              <svg viewBox={`0 0 ${C * 2} ${C * 2}`} role="img" aria-label={t("Disk usage by folder")}>
                {arcs.length === 1 ? (
                  <circle
                    cx={C}
                    cy={C}
                    r={R}
                    fill={arcs[0].color}
                    className="pie-slice"
                    tabIndex={0}
                    onPointerMove={onMove(arcs[0].key)}
                    onFocus={onFocus(arcs[0].key)}
                    onBlur={clear}
                  />
                ) : (
                  arcs.map((a) => (
                    <path
                      key={a.key}
                      d={slicePath(C, C, R, a.start, a.end)}
                      fill={a.color}
                      className={cx("pie-slice", active && active !== a.key && "dim")}
                      tabIndex={0}
                      aria-label={`${a.label}: ${bytes(a.size)} (${pct(a.share)})`}
                      onPointerMove={onMove(a.key)}
                      onFocus={onFocus(a.key)}
                      onBlur={clear}
                    />
                  ))
                )}
              </svg>
              {hovered && tip && (
                <div className="chart-tip" style={{ left: tip.x, top: tip.y }}>
                  <div className="tip-value">
                    {bytes(hovered.size)} <span className="muted">· {pct(hovered.share)}</span>
                  </div>
                  <div className="tip-row">
                    <span className="tip-key" style={{ background: hovered.color }} />
                    <span className="break">{hovered.label}</span>
                  </div>
                  <div className="muted small">{tn(hovered.count, "{n} file", "{n} files")}</div>
                </div>
              )}
            </div>

            <table className="usage-legend">
              <tbody>
                {slices.map((s) => (
                  <tr key={s.key} className={cx(active === s.key && "active")} onPointerEnter={() => setActive(s.key)} onPointerLeave={clear}>
                    <td>
                      <span className="legend-key" style={{ background: s.color }} />
                    </td>
                    <td className="legend-name break">{s.label}</td>
                    <td className="num">{bytes(s.size)}</td>
                    <td className="num muted">{pct(s.share)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          {data.groups.length > MAX_SLICES && (
            <button className="btn btn-ghost btn-small mt" onClick={() => setShowAll(!showAll)}>
              {showAll ? t("Hide the full list") : t("Show all {n} folders", { n: data.groups.length })}
            </button>
          )}
          {showAll && (
            <table className="table mt">
              <thead>
                <tr>
                  <th>{t("Folder")}</th>
                  <th className="num">{t("Size")}</th>
                  <th className="num">{t("Share")}</th>
                  <th className="num">{t("Files")}</th>
                </tr>
              </thead>
              <tbody>
                {data.groups.map((g) => (
                  <tr key={g.path}>
                    <td className="break">{g.path}</td>
                    <td className="num nowrap">{bytes(g.size)}</td>
                    <td className="num">{pct(g.size / (data.total_size || 1))}</td>
                    <td className="num">{g.count}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          <div className="muted small mt">{t("Computed from the database — the disks are not touched.")}</div>
        </>
      )}
    </section>
  );
}
