import type { VideoDistribution } from './types';

const CAPACITY = 240;
const FPS_WINDOW_MS = 2_000;

function round(value: number) {
  return Math.round(value * 1000) / 1000;
}

function summary(values: number[]): VideoDistribution {
  if (!values.length) return { p50: null, p95: null, max: null };
  const ordered = [...values].sort((left, right) => left - right);
  const percentile = (fraction: number) => {
    const position = (ordered.length - 1) * fraction;
    const lower = Math.floor(position);
    const upper = Math.min(lower + 1, ordered.length - 1);
    return round(ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower));
  };
  return { p50: percentile(0.5), p95: percentile(0.95), max: round(ordered[ordered.length - 1]) };
}

class Window {
  private values: number[] = [];
  add(value: number) {
    if (!Number.isFinite(value) || value < 0) return;
    this.values.push(value);
    if (this.values.length > CAPACITY) this.values.shift();
  }
  summary() {
    return summary(this.values);
  }
  clear() {
    this.values = [];
  }
}

export interface FrameTimingInput {
  ipcMs: number; pipelineMs: number; endToEndMs: number; videoFrameMs: number; drawMs: number;
  receivedAt: number; servedAt?: number; producedAtMs?: number | null;
}

export interface DisplayPipelineSnapshot {
  samples: number; displayHz: number | null; drawnFrames: number; requestedFrames: number; emptyResponses: number;
  ipcMs: VideoDistribution; mainAgeMs: VideoDistribution; transportMs: VideoDistribution;
  pipelineMs: VideoDistribution; endToEndMs: VideoDistribution; videoFrameMs: VideoDistribution;
  drawMs: VideoDistribution; frameIntervalMs: VideoDistribution;
}

const windows = {
  ipcMs: new Window(), mainAgeMs: new Window(), transportMs: new Window(),
  pipelineMs: new Window(), endToEndMs: new Window(), videoFrameMs: new Window(),
  drawMs: new Window(), frameIntervalMs: new Window(),
};
let drawnFrames = 0;
let requestedFrames = 0;
let emptyResponses = 0;
let lastDrawAt = 0;
let drawTimes: number[] = [];

export const videoMetrics = {
  reset() {
    for (const window of Object.values(windows)) window.clear();
    drawnFrames = requestedFrames = emptyResponses = 0;
    lastDrawAt = 0;
    drawTimes = [];
  },
  recordRequest() {
    requestedFrames += 1;
  },
  recordEmpty() {
    emptyResponses += 1;
  },
  recordFrame(timing: FrameTimingInput) {
    const now = performance.now();
    if (lastDrawAt) windows.frameIntervalMs.add(now - lastDrawAt);
    lastDrawAt = now;
    drawTimes.push(Date.now());
    windows.ipcMs.add(timing.ipcMs);
    if (timing.servedAt !== undefined) windows.mainAgeMs.add(timing.servedAt - timing.receivedAt);
    if (timing.producedAtMs !== undefined && timing.producedAtMs !== null) {
      windows.transportMs.add(timing.receivedAt - timing.producedAtMs);
    }
    windows.pipelineMs.add(timing.pipelineMs);
    windows.endToEndMs.add(timing.endToEndMs);
    windows.videoFrameMs.add(timing.videoFrameMs);
    windows.drawMs.add(timing.drawMs);
    drawnFrames += 1;
  },
  snapshot(): DisplayPipelineSnapshot {
    const now = Date.now();
    drawTimes = drawTimes.filter(time => now - time <= FPS_WINDOW_MS);
    const span = drawTimes.length > 1 ? drawTimes[drawTimes.length - 1] - drawTimes[0] : 0;
    return {
      samples: drawnFrames,
      displayHz: span > 0 ? round(((drawTimes.length - 1) * 1000) / span) : null,
      drawnFrames, requestedFrames, emptyResponses,
      ipcMs: windows.ipcMs.summary(),
      mainAgeMs: windows.mainAgeMs.summary(),
      transportMs: windows.transportMs.summary(),
      pipelineMs: windows.pipelineMs.summary(),
      endToEndMs: windows.endToEndMs.summary(),
      videoFrameMs: windows.videoFrameMs.summary(),
      drawMs: windows.drawMs.summary(),
      frameIntervalMs: windows.frameIntervalMs.summary(),
    };
  },
};
