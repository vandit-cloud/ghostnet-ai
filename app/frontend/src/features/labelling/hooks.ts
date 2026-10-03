"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { apiFetch } from "@/api/client";

/** [x1, y1, x2, y2] in frame pixels, top-left origin. */
export type Box = [number, number, number, number];
export type LabelSource = "prelabel" | "sam" | "stamp" | "manual" | "unet" | "brush";
export type LabellingMode = "hand" | "tool";
export type Route = "sam" | "stamp" | "drag" | "unet";

export interface LabellingConfig {
  classes: string[];
  routes: Record<string, Route>;
  stamps: Record<string, { w_frac: number; h_frac: number }>;
}

export interface Prelabel {
  id: string;
  label_class: string;
  box: Box;
  polygon: [number, number][] | null;
  score: number;
  below_floor: boolean;
  source: LabelSource;
}

export interface Label {
  label_class: string;
  box: Box;
  polygon?: [number, number][] | null;
  source: LabelSource;
  model_score?: number | null;
}

export interface ClickResult {
  route: Route;
  box: Box | null;
  source: LabelSource;
  score: number | null;
  autofill: boolean;
}

export interface LabellingSession {
  id: string;
  frame_id: string;
  labeller: string;
  mode: LabellingMode;
  started_at: string;
  finished_at: string;
  seconds: number;
  prelabels_shown: number;
  has_net_mask: boolean;
  labels: (Label & { id: string })[];
}

export interface LabellingFrame {
  id: string;
  frame_id: string;
  survey_id: string;
  n_sessions: number;
  n_labels: number | null;
  last_labelled_at: string | null;
}

export function useLabellingConfig() {
  return useQuery({
    queryKey: ["labelling-config"],
    queryFn: () => apiFetch<LabellingConfig>("/labelling/config"),
    staleTime: Infinity,
  });
}

export function useLabellingFrames(surveyId: string | undefined) {
  return useQuery({
    queryKey: ["labelling-frames", surveyId],
    queryFn: () => apiFetch<LabellingFrame[]>(`/labelling/frames?survey_id=${surveyId}`),
    enabled: Boolean(surveyId),
  });
}

/** Runs the detector, so it is only fetched in tool mode -- a hand-mode frame
 *  must not even have seen the model's opinion, or the trial is contaminated. */
export function usePrelabels(frameId: string | undefined, enabled: boolean) {
  return useQuery({
    queryKey: ["labelling-prelabels", frameId],
    queryFn: () => apiFetch<Prelabel[]>(`/labelling/frames/${frameId}/prelabels`),
    enabled: Boolean(frameId) && enabled,
    staleTime: Infinity,
  });
}

export function useSavedLabels(frameId: string | undefined) {
  return useQuery({
    queryKey: ["labelling-labels", frameId],
    queryFn: () => apiFetch<LabellingSession | null>(`/labelling/frames/${frameId}/labels`),
    enabled: Boolean(frameId),
  });
}

export function useTrialSessions(surveyId: string | undefined) {
  return useQuery({
    queryKey: ["labelling-trial", surveyId],
    queryFn: () => apiFetch<LabellingSession[]>(`/labelling/trial?survey_id=${surveyId}`),
    enabled: Boolean(surveyId),
  });
}

export function useClickTool(frameId: string | undefined) {
  return useMutation({
    mutationFn: (payload: { label_class: string; x: number; y: number }) =>
      apiFetch<ClickResult>(`/labelling/frames/${frameId}/click`, {
        method: "POST",
        body: JSON.stringify(payload),
      }),
  });
}

export function useSaveLabels(frameId: string | undefined, surveyId: string | undefined) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (payload: {
      mode: LabellingMode;
      started_at: string;
      finished_at: string;
      prelabels_shown: number;
      labels: Label[];
      /** Painted ghost_net layer, base64 PNG at the frame's size. */
      net_mask_png?: string | null;
      net_mask_source?: "brush" | "unet" | null;
    }) =>
      apiFetch<LabellingSession>(`/labelling/frames/${frameId}/labels`, {
        method: "PUT",
        body: JSON.stringify(payload),
      }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["labelling-labels", frameId] });
      queryClient.invalidateQueries({ queryKey: ["labelling-frames", surveyId] });
      queryClient.invalidateQueries({ queryKey: ["labelling-trial", surveyId] });
    },
  });
}
