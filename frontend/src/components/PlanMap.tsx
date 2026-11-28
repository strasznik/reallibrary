import { CircleCheck, Layers } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import type { DragEvent as ReactDragEvent, MouseEvent as ReactMouseEvent, PointerEvent as ReactPointerEvent } from "react";
import { Link } from "react-router";
import type { ComicSummary, ReadingPlanDetail, ReadingPlanNode } from "../api";
import { t } from "../i18n";
import { cx, numberLabel, progressFraction, readState } from "../util";
import { ComicCard, Cover, Grid } from "./Cards";
import Modal from "./Modal";

type Edge = ReadingPlanDetail["edges"][number];

/** Card size per screen: a phone gets smaller covers so a row of two still fits. */
function useSizes() {
  const narrow = () => (typeof window !== "undefined" ? window.innerWidth < 640 : false);
  const [small, setSmall] = useState(narrow);
  useEffect(() => {
    const on = () => setSmall(narrow());
    window.addEventListener("resize", on);
    return () => window.removeEventListener("resize", on);
  }, []);
  return small ? { w: 112, cover: 150, h: 236, gapX: 22, gapY: 54 } : { w: 150, cover: 200, h: 300, gapX: 36, gapY: 70 };
}

/**
 * Layers top to bottom: a step sits one row below the lowest of the steps that lead to it (longest path), so
 * every arrow points down. Inside a row the steps follow their parents (average position) to keep arrows short.
 * A plan without arrows reads in the order the AI gave.
 */
export function layout(nodes: ReadingPlanNode[], edges: Edge[]) {
  const index = new Map(nodes.map((n, i) => [n.key, i]));
  const used = edges.length ? edges : nodes.slice(1).map((n, i) => ({ from: nodes[i].key, to: n.key, optional: false }));
  const parents = new Map<string, string[]>(nodes.map((n) => [n.key, []]));
  const children = new Map<string, string[]>(nodes.map((n) => [n.key, []]));
  for (const e of used) {
    if (!index.has(e.from) || !index.has(e.to)) continue;
    parents.get(e.to)!.push(e.from);
    children.get(e.from)!.push(e.to);
  }
  // Kahn's order (ties: the AI's order); the server already removed circles
  const indeg = new Map(nodes.map((n) => [n.key, parents.get(n.key)!.length]));
  const queue = nodes.filter((n) => indeg.get(n.key) === 0).map((n) => n.key);
  const order: string[] = [];
  while (queue.length) {
    queue.sort((a, b) => index.get(a)! - index.get(b)!);
    const k = queue.shift()!;
    order.push(k);
    for (const c of children.get(k)!) {
      indeg.set(c, indeg.get(c)! - 1);
      if (indeg.get(c) === 0) queue.push(c);
    }
  }
  for (const n of nodes) if (!order.includes(n.key)) order.push(n.key);
  const layer = new Map<string, number>();
  for (const k of order) layer.set(k, Math.max(0, ...parents.get(k)!.map((p) => (layer.get(p) ?? 0) + 1)));
  const rows: string[][] = [];
  for (const k of order) (rows[layer.get(k)!] ??= []).push(k);
  const slot = new Map<string, number>();
  rows.forEach((row) => {
    const weight = (k: string) => {
      const ps = parents.get(k)!.filter((p) => slot.has(p));
      return ps.length ? ps.reduce((s, p) => s + slot.get(p)!, 0) / ps.length : index.get(k)!;
    };
    row.sort((a, b) => weight(a) - weight(b) || index.get(a)! - index.get(b)!);
    row.forEach((k, i) => slot.set(k, i - (row.length - 1) / 2));
  });
  return { rows, slot, order, edges: used };
}

function nodeState(n: ReadingPlanNode): "read" | "reading" | "unread" | "missing" {
  if (n.missing || !n.comics.length) return "missing";
  const states = n.comics.map((c) => readState(c));
  if (states.every((s) => s === "read")) return "read";
  return states.some((s) => s !== "unread") ? "reading" : "unread";
}

function itemsLabel(comics: ComicSummary[]): string {
  const nums = comics.map((c) => numberLabel(c)).filter(Boolean);
  if (comics.length === 1) return nums[0] ?? "";
  return nums.length >= 2 ? `${nums[0]} – ${nums[nums.length - 1]}` : t("{n} items", { n: comics.length });
}

/** A press that moves less than this (px) is a click on a step, not a drag. */
const DRAG_SLOP = 5;

/**
 * Drag-to-pan for a mouse (or pen) on the map's scroll box: press anywhere and move to scroll it both ways. A move
 * under DRAG_SLOP stays a click, so a step's link or button still opens; after a real drag the click is swallowed.
 * Touch is left to the browser's own scrolling (`touch-action: pan-x pan-y`), the wheel stays native.
 */
export function useDragPan() {
  const ref = useRef<HTMLDivElement>(null);
  const drag = useRef<{ id: number; x: number; y: number; left: number; top: number; moved: boolean } | null>(null);
  const swallowClick = useRef(false);
  const [dragging, setDragging] = useState(false);

  const end = (e: ReactPointerEvent<HTMLDivElement>) => {
    const d = drag.current;
    if (!d || d.id !== e.pointerId) return;
    drag.current = null;
    if (d.moved) {
      swallowClick.current = true;
      setDragging(false);
      if (ref.current?.hasPointerCapture(e.pointerId)) ref.current.releasePointerCapture(e.pointerId);
    }
  };

  const handlers = {
    onPointerDown: (e: ReactPointerEvent<HTMLDivElement>) => {
      swallowClick.current = false;
      // no preventDefault: links and buttons inside keep their own press behaviour
      if (e.pointerType === "touch" || e.button !== 0 || !ref.current) return;
      const box = ref.current;
      drag.current = { id: e.pointerId, x: e.clientX, y: e.clientY, left: box.scrollLeft, top: box.scrollTop, moved: false };
    },
    onPointerMove: (e: ReactPointerEvent<HTMLDivElement>) => {
      const d = drag.current;
      const box = ref.current;
      if (!d || d.id !== e.pointerId || !box) return;
      const dx = e.clientX - d.x;
      const dy = e.clientY - d.y;
      if (!d.moved) {
        if (Math.hypot(dx, dy) < DRAG_SLOP) return;
        d.moved = true;
        setDragging(true);
        window.getSelection()?.removeAllRanges();
        // keep panning when the pointer leaves the box; released on pointerup / pointercancel
        box.setPointerCapture(e.pointerId);
      }
      box.scrollLeft = d.left - dx;
      box.scrollTop = d.top - dy;
    },
    onPointerUp: end,
    onPointerCancel: end,
    onPointerLeave: end,
    onLostPointerCapture: end,
    onClickCapture: (e: ReactMouseEvent) => {
      if (!swallowClick.current) return;
      swallowClick.current = false;
      e.preventDefault();
      e.stopPropagation();
    },
    // a link or cover image would start the browser's own drag-and-drop instead of panning
    onDragStart: (e: ReactDragEvent) => e.preventDefault(),
  };
  return { ref, dragging, handlers };
}

/** The reading plan as a map: covers in rows, arrows from what comes first to what follows. */
export default function PlanMap({ plan }: { plan: ReadingPlanDetail }) {
  const size = useSizes();
  const pan = useDragPan();
  const [open, setOpen] = useState<ReadingPlanNode | null>(null);
  const { rows, slot, order, edges } = useMemo(() => layout(plan.nodes, plan.edges), [plan.nodes, plan.edges]);
  const byKey = new Map(plan.nodes.map((n) => [n.key, n]));
  const widest = Math.max(1, ...rows.map((r) => r.length));
  const width = widest * size.w + (widest - 1) * size.gapX + 24;
  const height = rows.length * size.h + (rows.length - 1) * size.gapY + 24;
  const pos = (k: string) => {
    const row = rows.findIndex((r) => r.includes(k));
    return { x: width / 2 + slot.get(k)! * (size.w + size.gapX) - size.w / 2, y: 12 + row * (size.h + size.gapY) };
  };
  // "Next": the first step in reading order that is not read yet and that the library has
  const next = order.find((k) => ["unread", "reading"].includes(nodeState(byKey.get(k)!)));

  return (
    <div ref={pan.ref} className={cx("plan-map-scroll", pan.dragging && "dragging")} {...pan.handlers}>
      <div className="plan-map" style={{ width, height }}>
        <svg className="plan-edges" width={width} height={height} aria-hidden>
          <defs>
            <marker id="plan-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
              <path d="M 0 0 L 10 5 L 0 10 z" className="plan-arrow-head" />
            </marker>
          </defs>
          {edges.map((e) => {
            if (!byKey.has(e.from) || !byKey.has(e.to)) return null;
            const a = pos(e.from);
            const b = pos(e.to);
            const x1 = a.x + size.w / 2;
            const y1 = a.y + size.h - 4;
            const x2 = b.x + size.w / 2;
            const y2 = b.y - 2;
            const bend = Math.max(30, (y2 - y1) / 2);
            const done = nodeState(byKey.get(e.from)!) === "read";
            return (
              <path
                key={`${e.from}-${e.to}`}
                d={`M ${x1} ${y1} C ${x1} ${y1 + bend}, ${x2} ${y2 - bend}, ${x2} ${y2}`}
                className={cx("plan-edge", e.optional && "optional", done && "done")}
                markerEnd="url(#plan-arrow)"
              />
            );
          })}
        </svg>
        {plan.nodes.map((n) => {
          const p = pos(n.key);
          const state = nodeState(n);
          const first = n.comics.find((c) => readState(c) !== "read") ?? n.comics[0];
          const frac = n.comics.length ? n.comics.reduce((s, c) => s + progressFraction(c), 0) / n.comics.length : 0;
          const body = (
            <>
              <div className={cx("plan-cover", n.comics.length > 1 && "stack")} style={{ height: size.cover }}>
                {state === "missing" ? (
                  <div className="plan-missing-cover">{t("Not in the library")}</div>
                ) : (
                  <Cover src={first.cover_url} alt={n.label} />
                )}
                {n.comics.length > 1 && <span className="count-pill">{n.comics.length}</span>}
                {state === "read" && (
                  <span className="read-check" title={t("Read")}>
                    <CircleCheck size={20} />
                  </span>
                )}
                {n.key === next && <span className="ribbon">{t("Next")}</span>}
                {frac > 0 && frac < 1 && (
                  <div className="progress-line">
                    <div style={{ width: `${frac * 100}%` }} />
                  </div>
                )}
              </div>
              <div className="plan-text">
                {n.phase && <div className="plan-phase">{n.phase}</div>}
                <div className="plan-label" title={n.label}>
                  {n.label}
                </div>
                {n.comics.length > 0 && <div className="plan-sub">{itemsLabel(n.comics)}</div>}
                {n.note && (
                  <div className="plan-note" title={n.note}>
                    {n.note}
                  </div>
                )}
              </div>
            </>
          );
          const style = { left: p.x, top: p.y, width: size.w, height: size.h };
          const cls = cx("plan-node", `is-${state}`, n.key === next && "is-next");
          if (n.comics.length === 1)
            return (
              <Link key={n.key} to={`/comic/${n.comics[0].id}`} className={cls} style={style} title={n.note ?? n.label}>
                {body}
              </Link>
            );
          return (
            <button key={n.key} type="button" className={cls} style={style} onClick={() => setOpen(n)} title={n.note ?? n.label}>
              {body}
            </button>
          );
        })}
      </div>
      {open && (
        <Modal title={open.label} onClose={() => setOpen(null)} wide>
          {open.phase && (
            <div className="muted small mb">
              <Layers size={13} /> {open.phase}
            </div>
          )}
          {open.note && <p>{open.note}</p>}
          {open.comics.length ? (
            <Grid>
              {open.comics.map((c) => (
                <ComicCard key={c.id} comic={c} />
              ))}
            </Grid>
          ) : (
            <p className="muted">{t("This book is not in the library. The AI suggests it as a step worth getting.")}</p>
          )}
        </Modal>
      )}
    </div>
  );
}
