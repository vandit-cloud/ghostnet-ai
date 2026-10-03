"use client";

import clsx from "clsx";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { AppShell } from "@/components/AppShell";
import { EmptyState, ErrorState, LoadingSkeleton } from "@/components/States";
import { useToastStore } from "@/components/Toast";
import { CLASS_COLOURS, LabelCanvas, type LabelCanvasHandle } from "@/features/labelling/LabelCanvas";
import {
  type Box,
  type Label,
  type LabellingMode,
  type LabellingSession,
  type Prelabel,
  useClickTool,
  useLabellingConfig,
  useLabellingFrames,
  usePrelabels,
  useSaveLabels,
  useSavedLabels,
  useTrialSessions,
} from "@/features/labelling/hooks";
import { useFrameImage } from "@/features/sonar/hooks";
import { useSurveys } from "@/features/surveys/hooks";

const ROUTE_HINT: Record<string, string> = {
  sam: "click the object -- SAM outlines it",
  stamp: "click the centre -- drops a standard-size box",
  drag: "drag a box",
  unet: "paint over the net with the brush",
};

const BRUSH_MIN = 1;
const BRUSH_MAX = 30;

/** Trial surveys fix their mode, so a frame can't be timed on the wrong side. */
function trialMode(survey: { name: string; source: string | null } | undefined): LabellingMode | null {
  if (!survey || survey.source !== "labelling-trial") return null;
  if (/by hand/i.test(survey.name)) return "hand";
  if (/with tool/i.test(survey.name)) return "tool";
  return null;
}

function median(xs: number[]): number | null {
  if (!xs.length) return null;
  const s = [...xs].sort((a, b) => a - b);
  const m = Math.floor(s.length / 2);
  return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2;
}

function TrialSummary({ sessions }: { sessions: LabellingSession[] }) {
  const rows = (["hand", "tool"] as const).map((mode) => {
    const ss = sessions.filter((s) => s.mode === mode);
    const labels = ss.reduce((n, s) => n + s.labels.length, 0);
    const secs = ss.reduce((n, s) => n + s.seconds, 0);
    return { mode, frames: ss.length, med: median(ss.map((s) => s.seconds)), perLabel: labels ? secs / labels : null };
  });
  return (
    <table className="w-full text-xs">
      <thead className="text-slate-500">
        <tr>
          <th className="text-left font-medium">mode</th>
          <th className="text-right font-medium">frames</th>
          <th className="text-right font-medium">median s/frame</th>
          <th className="text-right font-medium">s/label</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((r) => (
          <tr key={r.mode}>
            <td>{r.mode}</td>
            <td className="text-right">{r.frames}</td>
            <td className="text-right">{r.med === null ? "--" : r.med.toFixed(1)}</td>
            <td className="text-right">{r.perLabel === null ? "--" : r.perLabel.toFixed(1)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export default function LabellingPage() {
  const push = useToastStore((s) => s.push);
  const { data: surveys } = useSurveys(1, 100);
  const { data: config } = useLabellingConfig();
  const canvasRef = useRef<LabelCanvasHandle>(null);

  const [surveyId, setSurveyId] = useState<string>();
  const [frameId, setFrameId] = useState<string>();
  const [mode, setMode] = useState<LabellingMode>("tool");
  const [drawClass, setDrawClass] = useState("wreck");
  const [brushRadius, setBrushRadius] = useState(4);
  const [erase, setErase] = useState(false);

  // Per-frame working state. Reset whenever the frame or the mode changes.
  const [labels, setLabels] = useState<Label[]>([]);
  const [decided, setDecided] = useState<Set<string>>(new Set());
  const [suggestion, setSuggestion] = useState<{ box: Box; cls: string; score: number | null } | null>(null);
  const [selected, setSelected] = useState<number | null>(null);
  const [startedAt, setStartedAt] = useState<Date | null>(null);
  const [imgSize, setImgSize] = useState<[number, number] | null>(null);
  // How the net layer was made: a person's stroke anywhere makes it "brush".
  const [netStroked, setNetStroked] = useState(false);
  const [netFromModel, setNetFromModel] = useState(false);

  const survey = surveys?.items.find((s) => s.id === surveyId);
  const lockedMode = trialMode(survey);
  useEffect(() => {
    if (lockedMode) setMode(lockedMode);
  }, [lockedMode]);

  const frames = useLabellingFrames(surveyId);
  const image = useFrameImage(frameId);
  const prelabelQuery = usePrelabels(frameId, mode === "tool");
  const saved = useSavedLabels(frameId);
  const trial = useTrialSessions(surveyId);
  const clickTool = useClickTool(frameId);
  const save = useSaveLabels(frameId, surveyId);

  const pending: Prelabel[] = useMemo(
    () => (mode === "tool" ? (prelabelQuery.data ?? []).filter((p) => !decided.has(p.id)) : []),
    [mode, prelabelQuery.data, decided]
  );
  const pendingNets = pending.filter((p) => p.label_class === "ghost_net" && p.polygon);

  useEffect(() => {
    setLabels([]);
    setDecided(new Set());
    setSuggestion(null);
    setSelected(null);
    setNetStroked(false);
    setNetFromModel(false);
    setStartedAt(null); // the clock starts when the image is on screen, not when it is requested
  }, [frameId, mode]);

  const route = config?.routes[drawClass] ?? "drag";
  const brushActive = drawClass === "ghost_net";

  const addLabel = useCallback((l: Label) => setLabels((ls) => [...ls, l]), []);

  function acceptPrelabel(id: string) {
    const p = prelabelQuery.data?.find((x) => x.id === id);
    if (!p) return;
    if (p.label_class === "ghost_net" && p.polygon) {
      // A net outline goes into the paint layer, where it can be erased and extended.
      canvasRef.current?.paintPolygon(p.polygon);
      setNetFromModel(true);
    } else {
      addLabel({ label_class: p.label_class, box: p.box, polygon: p.polygon, source: p.source, model_score: p.score });
    }
    setDecided((d) => new Set(d).add(id));
  }

  function rejectPrelabel(id: string) {
    setDecided((d) => new Set(d).add(id));
  }

  function onDrag(box: Box) {
    setSuggestion(null);
    addLabel({ label_class: drawClass, box, source: "manual" });
  }

  async function onClickPoint(x: number, y: number) {
    setSelected(null);
    if (mode === "hand") return; // hand mode is drag-only, by definition of the trial
    if (route === "drag" || route === "unet") {
      push(`${drawClass}: ${ROUTE_HINT[route]}`, "info");
      return;
    }
    try {
      const r = await clickTool.mutateAsync({ label_class: drawClass, x, y });
      if (!r.box) {
        push("SAM found nothing at that point -- drag a box instead", "error");
      } else if (r.autofill) {
        addLabel({ label_class: drawClass, box: r.box, source: r.source, model_score: r.score });
      } else {
        setSuggestion({ box: r.box, cls: drawClass, score: r.score });
      }
    } catch (e) {
      push(e instanceof Error ? e.message : "Click tool failed", "error");
    }
  }

  function acceptSuggestion() {
    if (!suggestion) return;
    addLabel({ label_class: suggestion.cls, box: suggestion.box, source: "sam", model_score: suggestion.score });
    setSuggestion(null);
  }

  function nextFrame() {
    const list = frames.data ?? [];
    const i = list.findIndex((f) => f.id === frameId);
    const next = list.slice(i + 1).find((f) => f.n_sessions === 0) ?? list[i + 1];
    if (next) setFrameId(next.id);
  }

  async function onSave() {
    if (!frameId || !startedAt) return;
    const netPng = canvasRef.current?.toPNG() ?? null;
    try {
      await save.mutateAsync({
        mode,
        started_at: startedAt.toISOString(),
        finished_at: new Date().toISOString(),
        prelabels_shown: mode === "tool" ? prelabelQuery.data?.length ?? 0 : 0,
        labels,
        net_mask_png: netPng,
        net_mask_source: netPng ? (netStroked || !netFromModel ? "brush" : "unet") : null,
      });
      const n = labels.length + (netPng ? 1 : 0);
      push(`Saved ${n} label${n === 1 ? "" : "s"}${netPng ? " (incl. net mask)" : ""}`, "success");
      nextFrame();
    } catch (e) {
      push(e instanceof Error ? e.message : "Save failed", "error");
    }
  }

  // Keyboard: 1-5 class, Enter/Esc SAM suggestion, Del remove selected, A accept
  // confident pre-labels, S save. Brush: [ ] size, E eraser, Ctrl+Z undo.
  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      const tag = (e.target as HTMLElement)?.tagName;
      if (tag === "SELECT" || tag === "INPUT") return;
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "z") {
        e.preventDefault();
        canvasRef.current?.undo();
        return;
      }
      const idx = Number(e.key) - 1;
      if (config && idx >= 0 && idx < config.classes.length) setDrawClass(config.classes[idx]);
      else if (e.key === "[") setBrushRadius((r) => Math.max(BRUSH_MIN, r - 1));
      else if (e.key === "]") setBrushRadius((r) => Math.min(BRUSH_MAX, r + 1));
      else if ((e.key === "e" || e.key === "E") && brushActive) setErase((v) => !v);
      else if (e.key === "Enter") acceptSuggestion();
      else if (e.key === "Escape") setSuggestion(null);
      else if ((e.key === "Delete" || e.key === "Backspace") && selected !== null) {
        setLabels((ls) => ls.filter((_, i) => i !== selected));
        setSelected(null);
      } else if (e.key === "a" || e.key === "A") pending.filter((p) => !p.below_floor).forEach((p) => acceptPrelabel(p.id));
      else if (e.key === "s" || e.key === "S") onSave();
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  return (
    <AppShell title="Labelling (beta)">
      <div className="grid gap-4 lg:grid-cols-[16rem_1fr_18rem]">
        {/* Frames */}
        <div className="panel space-y-3 p-3">
          <select
            className="w-full border border-abyss-600 bg-transparent px-2 py-1 text-sm"
            value={surveyId ?? ""}
            onChange={(e) => {
              setSurveyId(e.target.value || undefined);
              setFrameId(undefined);
            }}
          >
            <option value="">Choose a survey…</option>
            {surveys?.items.map((s) => (
              <option key={s.id} value={s.id}>
                {s.name}
              </option>
            ))}
          </select>
          {frames.isLoading ? (
            <LoadingSkeleton rows={4} />
          ) : (
            <ul className="max-h-[70vh] space-y-1 overflow-y-auto text-sm">
              {frames.data?.map((f) => (
                <li key={f.id}>
                  <button
                    onClick={() => setFrameId(f.id)}
                    className={clsx(
                      "flex w-full justify-between px-2 py-1 text-left",
                      f.id === frameId ? "bg-cyan-accent/10 text-cyan-accent" : "hover:bg-abyss-700"
                    )}
                  >
                    <span className="truncate">{f.frame_id}</span>
                    <span className="text-xs text-slate-500">{f.n_sessions ? `✓ ${f.n_labels}` : ""}</span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>

        {/* Canvas */}
        <div className="space-y-2">
          {!frameId ? (
            <EmptyState title="Pick a frame" description="Choose a survey, then a frame from the list." />
          ) : image.isError ? (
            <ErrorState message="Could not load the frame image." />
          ) : !image.url ? (
            <LoadingSkeleton rows={6} label="Loading frame…" />
          ) : (
            <LabelCanvas
              key={`${frameId}-${mode}`}
              ref={canvasRef}
              imageUrl={image.url}
              labels={labels}
              prelabels={pending}
              suggestion={suggestion?.box ?? null}
              suggestionClass={suggestion?.cls ?? null}
              selected={selected}
              drawClass={drawClass}
              brush={{ active: brushActive, radius: brushRadius, erase }}
              onImageLoad={(w, h) => {
                setImgSize([w, h]);
                setStartedAt((t) => t ?? new Date());
              }}
              onDrag={onDrag}
              onClickPoint={onClickPoint}
              onSelect={setSelected}
              onAcceptPrelabel={acceptPrelabel}
              onRejectPrelabel={rejectPrelabel}
              onNetStroke={() => setNetStroked(true)}
            />
          )}
          <p className="text-xs text-slate-500">
            {brushActive
              ? "Net brush: paint over the net · E eraser · [ ] brush size · Ctrl+Z undo · S saves"
              : mode === "tool"
                ? "Dashed = model pre-label: click to accept, shift-click to reject, A accepts all above the floor. Drag draws a box · click a label to select, Del removes · Enter/Esc accept/drop a SAM suggestion · S saves"
                : "Hand mode: drag every box yourself; for nets press 5 and paint. Click a label to select, Del removes · S saves"}
            {imgSize ? ` · ${imgSize[0]}×${imgSize[1]} px` : ""}
          </p>
        </div>

        {/* Tools */}
        <div className="space-y-4">
          <div className="panel space-y-2 p-3">
            <p className="text-xs font-medium uppercase text-slate-500">Mode</p>
            <div className="flex gap-2">
              {(["tool", "hand"] as const).map((m) => (
                <button
                  key={m}
                  disabled={lockedMode !== null && lockedMode !== m}
                  onClick={() => setMode(m)}
                  className={clsx(
                    "flex-1 border px-2 py-1 text-sm disabled:opacity-30",
                    mode === m ? "border-cyan-accent bg-cyan-accent/10 text-cyan-accent" : "border-abyss-600"
                  )}
                >
                  {m === "tool" ? "With tool" : "By hand"}
                </button>
              ))}
            </div>
            {lockedMode && <p className="text-xs text-slate-500">Locked by this trial survey.</p>}
          </div>

          <div className="panel space-y-1 p-3">
            <p className="text-xs font-medium uppercase text-slate-500">Class</p>
            {config?.classes.map((c, i) => (
              <button
                key={c}
                onClick={() => setDrawClass(c)}
                className={clsx(
                  "flex w-full items-center gap-2 px-2 py-1 text-left text-sm",
                  drawClass === c ? "bg-cyan-accent/10" : "hover:bg-abyss-700"
                )}
              >
                <span className="inline-block h-3 w-3" style={{ background: CLASS_COLOURS[c] }} />
                <span className="flex-1">
                  {i + 1}. {c.replace("_", " ")}
                </span>
              </button>
            ))}
            <p className="pt-1 text-xs text-slate-500">
              {mode === "tool" || brushActive ? ROUTE_HINT[route] : ROUTE_HINT.drag}
              {clickTool.isPending ? " · working…" : ""}
            </p>
          </div>

          {brushActive && (
            <div className="panel space-y-2 p-3 text-sm">
              <p className="text-xs font-medium uppercase text-slate-500">Net brush</p>
              <div className="flex gap-2">
                <button
                  onClick={() => setErase(false)}
                  className={clsx("flex-1 border px-2 py-1", !erase ? "border-cyan-accent bg-cyan-accent/10" : "border-abyss-600")}
                >
                  Paint
                </button>
                <button
                  onClick={() => setErase(true)}
                  className={clsx("flex-1 border px-2 py-1", erase ? "border-cyan-accent bg-cyan-accent/10" : "border-abyss-600")}
                >
                  Erase (E)
                </button>
              </div>
              <label className="flex items-center gap-2 text-xs">
                Size
                <input
                  type="range"
                  min={BRUSH_MIN}
                  max={BRUSH_MAX}
                  value={brushRadius}
                  onChange={(e) => setBrushRadius(Number(e.target.value))}
                  className="flex-1"
                />
                <span className="w-8 text-right">{brushRadius}px</span>
              </label>
              <div className="flex gap-2">
                {mode === "tool" && (
                  <button
                    disabled={!pendingNets.length}
                    onClick={() => pendingNets.forEach((p) => acceptPrelabel(p.id))}
                    className="flex-1 border border-abyss-600 px-2 py-1 disabled:opacity-30"
                    title="Fill the U-Net's outline(s) into the paint layer, then erase or extend"
                  >
                    Use model outline{pendingNets.length ? ` (${pendingNets.length})` : ""}
                  </button>
                )}
                <button
                  onClick={() => {
                    canvasRef.current?.clear();
                    setNetStroked(true);
                  }}
                  className="flex-1 border border-abyss-600 px-2 py-1"
                >
                  Clear net
                </button>
              </div>
              <p className="text-xs text-slate-500">
                Paint only the net strands, not the seabed between them. Ctrl+Z undoes a stroke.
              </p>
            </div>
          )}

          <div className="panel space-y-2 p-3 text-sm">
            <p className="text-xs font-medium uppercase text-slate-500">This frame</p>
            <p>
              {labels.length} box{labels.length === 1 ? "" : "es"}
              {netStroked || netFromModel ? " · net painted" : ""}
              {mode === "tool" && prelabelQuery.data ? ` · ${pending.length} pre-label(s) undecided` : ""}
              {mode === "tool" && prelabelQuery.isFetching ? " · running model…" : ""}
            </p>
            {saved.data && (
              <p className="text-xs text-slate-500">
                Labelled before by {saved.data.labeller} ({saved.data.labels.length} labels, {saved.data.seconds}s).
                Saving again records a correction.
              </p>
            )}
            {suggestion && (
              <div className="flex gap-2">
                <button className="flex-1 border border-abyss-600 px-2 py-1" onClick={acceptSuggestion}>
                  Accept SAM box
                </button>
                <button className="flex-1 border border-abyss-600 px-2 py-1" onClick={() => setSuggestion(null)}>
                  Drop
                </button>
              </div>
            )}
            <button
              disabled={!startedAt || save.isPending}
              onClick={onSave}
              className="w-full bg-imperial px-3 py-2 font-medium text-paper disabled:opacity-40"
            >
              {save.isPending ? "Saving…" : "Save & next (S)"}
            </button>
          </div>

          <div className="panel space-y-2 p-3">
            <p className="text-xs font-medium uppercase text-slate-500">Timed trial</p>
            {trial.data ? <TrialSummary sessions={trial.data} /> : <p className="text-xs text-slate-500">Pick a survey.</p>}
          </div>
        </div>
      </div>
    </AppShell>
  );
}
