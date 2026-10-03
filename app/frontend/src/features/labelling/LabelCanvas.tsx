"use client";

import { forwardRef, useCallback, useEffect, useImperativeHandle, useRef, useState } from "react";

import type { Box, Label, Prelabel } from "./hooks";

/* Five classes on raw sonar need five hues that survive amber, grey and blue
 * palettes alike and a red-green deficiency -- the IBM colour-blind-safe set.
 * Kept here rather than in palette.ts: these mark ground truth on imagery,
 * not console chrome, and must not drift with a retheme. */
export const CLASS_COLOURS: Record<string, string> = {
  wreck: "#FFB000",
  plane: "#FE6100",
  debris: "#DC267F",
  ghost_pot: "#648FFF",
  ghost_net: "#785EF0",
};

/** A pointer that moved less than this many SCREEN pixels is a click, not a drag. */
const CLICK_SLOP_PX = 5;
/** Undo depth for the net brush. One snapshot is W*H*4 bytes (1.6 MB at 640 px). */
const UNDO_DEPTH = 30;

export interface BrushState {
  /** Painting nets instead of drawing boxes. */
  active: boolean;
  /** Radius in FRAME pixels, so a stroke is the same width whatever the zoom. */
  radius: number;
  erase: boolean;
}

/** What the page can do to the net layer. */
export interface LabelCanvasHandle {
  /** Fill a polygon into the net layer -- how a U-Net outline is accepted. */
  paintPolygon: (points: [number, number][]) => void;
  clear: () => void;
  undo: () => void;
  isEmpty: () => boolean;
  /** The net layer as base64 PNG (no data: prefix), or null when nothing is painted. */
  toPNG: () => string | null;
}

interface Props {
  imageUrl: string;
  labels: Label[];
  prelabels: Prelabel[];
  suggestion: Box | null;
  suggestionClass: string | null;
  selected: number | null;
  drawClass: string;
  brush: BrushState;
  onImageLoad: (w: number, h: number) => void;
  onDrag: (box: Box) => void;
  onClickPoint: (x: number, y: number) => void;
  onSelect: (index: number | null) => void;
  onAcceptPrelabel: (id: string) => void;
  onRejectPrelabel: (id: string) => void;
  /** Called after each brush or eraser stroke, so the page knows a person touched the net layer. */
  onNetStroke: () => void;
}

function norm(a: [number, number], b: [number, number]): Box {
  return [Math.min(a[0], b[0]), Math.min(a[1], b[1]), Math.max(a[0], b[0]), Math.max(a[1], b[1])];
}

/**
 * The frame with its labels drawn over it, in FRAME PIXELS.
 *
 * Two layers sit over the image. A <canvas> at the image's natural size holds
 * the painted ghost_net mask: nets are thin dotted chains, so their label is
 * pixels, not a box. An SVG whose viewBox is the natural size carries the boxes,
 * pre-labels and pointer handling. A pointer position comes back through
 * getScreenCTM().inverse() already in frame pixels, so a brush dab and a box
 * corner land on the same pixel grid the backend and training export use.
 */
export const LabelCanvas = forwardRef<LabelCanvasHandle, Props>(function LabelCanvas(props, ref) {
  const { imageUrl, labels, prelabels, suggestion, suggestionClass, selected, drawClass, brush } = props;
  const svgRef = useRef<SVGSVGElement>(null);
  const maskRef = useRef<HTMLCanvasElement>(null);
  const undoStack = useRef<ImageData[]>([]);
  const lastPt = useRef<[number, number] | null>(null);
  const [size, setSize] = useState<[number, number] | null>(null);
  const [start, setStart] = useState<{ img: [number, number]; screen: [number, number] } | null>(null);
  const [draft, setDraft] = useState<Box | null>(null);
  const [painting, setPainting] = useState(false);
  const [hover, setHover] = useState<[number, number] | null>(null);

  const ctx = useCallback(() => maskRef.current?.getContext("2d", { willReadFrequently: true }) ?? null, []);

  function snapshot() {
    const c = ctx();
    if (!c || !size) return;
    undoStack.current.push(c.getImageData(0, 0, size[0], size[1]));
    if (undoStack.current.length > UNDO_DEPTH) undoStack.current.shift();
  }

  function dab(from: [number, number] | null, to: [number, number]) {
    const c = ctx();
    if (!c) return;
    c.globalCompositeOperation = brush.erase ? "destination-out" : "source-over";
    c.strokeStyle = CLASS_COLOURS.ghost_net;
    c.fillStyle = CLASS_COLOURS.ghost_net;
    c.lineCap = "round";
    c.lineJoin = "round";
    c.lineWidth = brush.radius * 2;
    if (from) {
      c.beginPath();
      c.moveTo(from[0], from[1]);
      c.lineTo(to[0], to[1]);
      c.stroke();
    } else {
      c.beginPath();
      c.arc(to[0], to[1], brush.radius, 0, Math.PI * 2);
      c.fill();
    }
  }

  useImperativeHandle(ref, () => ({
    paintPolygon(points) {
      const c = ctx();
      if (!c || points.length < 3) return;
      snapshot();
      c.globalCompositeOperation = "source-over";
      c.fillStyle = CLASS_COLOURS.ghost_net;
      c.beginPath();
      c.moveTo(points[0][0], points[0][1]);
      for (const [x, y] of points.slice(1)) c.lineTo(x, y);
      c.closePath();
      c.fill();
    },
    clear() {
      const c = ctx();
      if (!c || !size) return;
      snapshot();
      c.clearRect(0, 0, size[0], size[1]);
    },
    undo() {
      const c = ctx();
      const prev = undoStack.current.pop();
      if (c && prev) c.putImageData(prev, 0, 0);
    },
    isEmpty() {
      const c = ctx();
      if (!c || !size) return true;
      const data = c.getImageData(0, 0, size[0], size[1]).data;
      for (let i = 3; i < data.length; i += 4) if (data[i] > 0) return false;
      return true;
    },
    toPNG() {
      if (!maskRef.current || this.isEmpty()) return null;
      return maskRef.current.toDataURL("image/png").split(",")[1];
    },
  }));

  // A new frame is a new component (the page keys it by frame), but guard the
  // undo stack anyway: a snapshot from another frame must never be restored.
  useEffect(() => {
    undoStack.current = [];
  }, [imageUrl]);

  function toImage(e: React.PointerEvent): [number, number] {
    const svg = svgRef.current!;
    const pt = svg.createSVGPoint();
    pt.x = e.clientX;
    pt.y = e.clientY;
    const p = pt.matrixTransform(svg.getScreenCTM()!.inverse());
    const [w, h] = size ?? [Infinity, Infinity];
    return [Math.min(Math.max(p.x, 0), w), Math.min(Math.max(p.y, 0), h)];
  }

  function onPointerDown(e: React.PointerEvent) {
    if (e.button !== 0) return;
    (e.target as Element).setPointerCapture?.(e.pointerId);
    const p = toImage(e);
    if (brush.active) {
      snapshot();
      setPainting(true);
      dab(null, p);
      lastPt.current = p;
      return;
    }
    setStart({ img: p, screen: [e.clientX, e.clientY] });
  }

  function onPointerMove(e: React.PointerEvent) {
    const p = toImage(e);
    setHover(p);
    if (brush.active) {
      if (painting) {
        dab(lastPt.current, p);
        lastPt.current = p;
      }
      return;
    }
    if (start) setDraft(norm(start.img, p));
  }

  function onPointerUp(e: React.PointerEvent) {
    if (brush.active) {
      if (painting) props.onNetStroke();
      setPainting(false);
      lastPt.current = null;
      return;
    }
    if (!start) return;
    const moved = Math.hypot(e.clientX - start.screen[0], e.clientY - start.screen[1]);
    if (moved < CLICK_SLOP_PX) {
      props.onClickPoint(start.img[0], start.img[1]);
    } else {
      const box = norm(start.img, toImage(e));
      if (box[2] - box[0] >= 2 && box[3] - box[1] >= 2) props.onDrag(box);
    }
    setStart(null);
    setDraft(null);
  }

  const stroke = size ? Math.max(1.5, size[0] / 400) : 2;
  // While painting, boxes and pre-labels must not swallow the pointer.
  const overlayEvents = brush.active ? "none" : undefined;

  return (
    <div className="relative w-full select-none bg-black">
      {/* eslint-disable-next-line @next/next/no-img-element */}
      <img
        src={imageUrl}
        alt="Sonar frame"
        className="block w-full"
        draggable={false}
        onLoad={(e) => {
          const img = e.currentTarget;
          setSize([img.naturalWidth, img.naturalHeight]);
          props.onImageLoad(img.naturalWidth, img.naturalHeight);
        }}
      />
      {size && (
        <canvas
          ref={maskRef}
          width={size[0]}
          height={size[1]}
          className="pointer-events-none absolute inset-0 h-full w-full"
          style={{ opacity: 0.55 }}
        />
      )}
      {size && (
        <svg
          ref={svgRef}
          viewBox={`0 0 ${size[0]} ${size[1]}`}
          preserveAspectRatio="none"
          className={brush.active ? "absolute inset-0 h-full w-full cursor-none" : "absolute inset-0 h-full w-full cursor-crosshair"}
          onPointerDown={onPointerDown}
          onPointerMove={onPointerMove}
          onPointerUp={onPointerUp}
          onPointerLeave={() => setHover(null)}
        >
          {prelabels.map((p) => (
            <g
              key={p.id}
              className="cursor-pointer"
              pointerEvents={overlayEvents}
              onPointerDown={(e) => e.stopPropagation()}
              onClick={(e) => {
                e.stopPropagation();
                if (e.shiftKey) props.onRejectPrelabel(p.id);
                else props.onAcceptPrelabel(p.id);
              }}
            >
              <title>{`${p.label_class} ${p.score.toFixed(2)} -- click to accept, shift-click to reject`}</title>
              {p.polygon ? (
                <polygon
                  points={p.polygon.map(([x, y]) => `${x},${y}`).join(" ")}
                  fill={CLASS_COLOURS[p.label_class]}
                  fillOpacity={0.15}
                  stroke={CLASS_COLOURS[p.label_class]}
                  strokeWidth={stroke}
                  strokeDasharray={`${stroke * 3} ${stroke * 2}`}
                  opacity={p.below_floor ? 0.5 : 1}
                />
              ) : (
                <rect
                  x={p.box[0]}
                  y={p.box[1]}
                  width={p.box[2] - p.box[0]}
                  height={p.box[3] - p.box[1]}
                  fill="transparent"
                  stroke={CLASS_COLOURS[p.label_class]}
                  strokeWidth={stroke}
                  strokeDasharray={`${stroke * 3} ${stroke * 2}`}
                  opacity={p.below_floor ? 0.5 : 1}
                />
              )}
            </g>
          ))}

          {labels.map((l, i) => (
            <g
              key={i}
              className="cursor-pointer"
              pointerEvents={overlayEvents}
              onPointerDown={(e) => e.stopPropagation()}
              onClick={(e) => {
                e.stopPropagation();
                props.onSelect(selected === i ? null : i);
              }}
            >
              {l.polygon && (
                <polygon
                  points={l.polygon.map(([x, y]) => `${x},${y}`).join(" ")}
                  fill={CLASS_COLOURS[l.label_class]}
                  fillOpacity={0.25}
                  stroke="none"
                />
              )}
              <rect
                x={l.box[0]}
                y={l.box[1]}
                width={l.box[2] - l.box[0]}
                height={l.box[3] - l.box[1]}
                fill={selected === i ? CLASS_COLOURS[l.label_class] : "transparent"}
                fillOpacity={selected === i ? 0.2 : 0}
                stroke={CLASS_COLOURS[l.label_class]}
                strokeWidth={selected === i ? stroke * 2 : stroke}
              />
            </g>
          ))}

          {suggestion && suggestionClass && (
            <rect
              x={suggestion[0]}
              y={suggestion[1]}
              width={suggestion[2] - suggestion[0]}
              height={suggestion[3] - suggestion[1]}
              fill="white"
              fillOpacity={0.08}
              stroke="white"
              strokeWidth={stroke}
              strokeDasharray={`${stroke} ${stroke * 2}`}
              pointerEvents="none"
            />
          )}

          {draft && (
            <rect
              x={draft[0]}
              y={draft[1]}
              width={draft[2] - draft[0]}
              height={draft[3] - draft[1]}
              fill="transparent"
              stroke={CLASS_COLOURS[drawClass]}
              strokeWidth={stroke}
              pointerEvents="none"
            />
          )}

          {brush.active && hover && (
            <circle
              cx={hover[0]}
              cy={hover[1]}
              r={brush.radius}
              fill="none"
              stroke={brush.erase ? "white" : CLASS_COLOURS.ghost_net}
              strokeWidth={Math.max(1, stroke / 2)}
              strokeDasharray={brush.erase ? `${stroke} ${stroke}` : undefined}
              pointerEvents="none"
            />
          )}
        </svg>
      )}
    </div>
  );
});
