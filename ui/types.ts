export interface Point { x: number; y: number }
export interface StickRegion { center: [number, number]; radius: [number, number] }
export interface Profile {
  name: string;
  orientation: 'portrait' | 'landscape-left' | 'landscape-right';
  deadzone: number; threshold: number; poll_hz: number; keepalive_ms: number;
  left_stick: StickRegion; right_stick: StickRegion | null;
  buttons: Record<string, [number, number]>;
}
export interface ControllerInput {
  connected: boolean; buttons: string[]; lx: number; ly: number; rx: number; ry: number; lt: number; rt: number;
}
export interface Contact { identity: number; x: number; y: number; touching: boolean }
export interface SessionStatus {
  running?: boolean; phase?: 'idle' | 'connecting' | 'running' | 'stopping' | 'unavailable'; mode?: 'simulate' | 'live' | null;
  connected?: boolean; active?: Contact[]; dropped?: string[]; frames?: number; send_ms?: number;
  interval_ms?: number; message?: string; input?: ControllerInput;
  error?: { message: string; code?: string } | string | null;
  releaseSucceeded?: boolean | null; lastStatus?: SessionStatus;
  latency?: LatencyMetrics | null;
}
export interface LatencyDistribution { p50: number | null; p95: number | null; max: number | null }
export interface LatencyMetrics {
  samples: number; sample_interval_ms: LatencyDistribution; send_ms: LatencyDistribution;
  host_processing_ms: LatencyDistribution; sample_hz: number | null; sample_wait_estimate_ms: number | null;
}
export interface StreamSourceStatus { running: boolean; url: string | null; clients: number; fps: number; width: number; height: number; message: string; error?: string }
export interface Device { udid: string; connection: string; ProductType?: string; ProductVersion?: string; developer_mode?: boolean | null; native_only?: boolean; info_error?: string }
export interface Detection {
  controllers: { index: number; description: string }[];
  devices: Device[]; backend_api?: boolean; backend_error?: string; device_error?: string; controller_error?: string;
}
export interface ImageAsset { dataUrl: string; width: number; height: number }
export type MirrorQuality = 'balanced' | 'sharp' | 'native';
export type MirrorSource = 'usb' | 'airplay';
export type MirrorStartOptions =
  | { source: 'usb'; quality: MirrorQuality; udid: string; name?: string }
  | { source: 'airplay'; quality: Exclude<MirrorQuality, 'native'>; name?: string; udid?: never };
export interface MirrorDevice { id: string; name: string; productType?: string; osVersion?: string }
export interface VideoDistribution { p50: number | null; p95: number | null; max: number | null }
export interface VideoPipelineStatus {
  samples?: number; receive_hz?: number | null; decode_hz?: number | null;
  decoded_frames?: number; decode_errors?: number;
  queue_depth_last?: number | null; queue_depth_max?: number | null;
  queue_ms?: VideoDistribution; annexb_ms?: VideoDistribution; init_ms?: VideoDistribution;
  decode_ms?: VideoDistribution; rotate_ms?: VideoDistribution;
  reformat_ms?: VideoDistribution; copy_ms?: VideoDistribution; total_ms?: VideoDistribution;
  hwaccel?: string | null; scaled?: boolean;
  rtp?: { packets: number; frames: number; expected: number; loss_packets: number; loss_pct: number | null };
}
export interface MirrorStatus {
  phase: 'idle' | 'starting' | 'waiting' | 'streaming' | 'error'; running: boolean;
  source?: MirrorSource; audioSupported?: boolean;
  receiverName: string; quality: MirrorQuality; devices: MirrorDevice[]; selectedDeviceId: string | null;
  width: number; height: number; fps: number; receivedFrames: number; droppedFrames: number;
  frameAgeMs: number | null; message: string; error?: string; pid?: number;
  pipeline?: VideoPipelineStatus;
}
export interface MirrorFrame {
  sequence: number; width: number; height: number; strides: [number, number, number];
  planeSizes: [number, number, number]; data: Uint8Array; receivedAt: number; deviceId: string; fullRange?: boolean;
  producedAtMs?: number | null; servedAt?: number;
}
export interface MirrorAudioChunk {
  sequence: number; data: Uint8Array; sampleRate: number; channels: number;
  bitsPerSample: number; deviceId: string;
}
export const idleMirrorStatus: MirrorStatus = {
  phase: 'idle', running: false, receiverName: 'Controller Mapping', quality: 'sharp',
  devices: [], selectedDeviceId: null, width: 0, height: 0, fps: 0, receivedFrames: 0,
  droppedFrames: 0, frameAgeMs: null, message: '投屏接收器尚未启动',
};
export interface BackendEvent { event: string; data: unknown }
export interface MapperAPI {
  bootstrap(): Promise<{ profile: Profile; referenceImage: ImageAsset | null; version: string; settings?: Record<string, unknown> }>;
  detect(): Promise<Detection>;
  controllerState(controller: number): Promise<ControllerInput>;
  validateProfile(profile: Profile): Promise<Profile>;
  start(params: { profile: Profile; controller: number; mode: 'simulate' | 'live'; udid: string; calibrated: boolean; stick_settle_ms?: number }): Promise<SessionStatus>;
  stop(): Promise<SessionStatus>;
  getStatus(): Promise<SessionStatus>;
  capture(udid: string): Promise<ImageAsset>;
  saveProfile(profile: Profile): Promise<{ profile: Profile; path: string }>;
  loadProfile(): Promise<{ profile: Profile; path?: string } | Profile | null>;
  importImage(): Promise<ImageAsset | null>;
  exportLogs(text: string): Promise<{ path: string } | null>;
  onEvent(callback: (event: BackendEvent) => void): () => void;
  mirrorStart?(params: MirrorStartOptions): Promise<MirrorStatus>;
  mirrorStop?(): Promise<MirrorStatus>;
  mirrorRestartAirPlay?(): Promise<MirrorStatus>;
  mirrorStatus?(): Promise<MirrorStatus>;
  mirrorSelectDevice?(id: string): Promise<MirrorStatus>;
  mirrorFrame?(afterSequence: number, deviceId?: string): Promise<MirrorFrame | null>;
  mirrorAudio?(afterSequence: number, deviceId?: string): Promise<MirrorAudioChunk[]>;
  saveReferenceImage?(image: ImageAsset): Promise<ImageAsset>;
  openMirrorWindow?(): void;
  openBroadcastWindow?(): void;
  openFloatWindow?(): void;
  toggleAlwaysOnTop?(): Promise<boolean>;
  getAlwaysOnTop?(): Promise<boolean>;
  streamSourceStart?(): Promise<StreamSourceStatus>;
  streamSourceStop?(): Promise<StreamSourceStatus>;
  streamSourceStatus?(): Promise<StreamSourceStatus>;
  copyText?(value: string): Promise<boolean>;
  toggleFullscreen?(): Promise<boolean>;
  exitFullscreen?(): Promise<boolean>;
  getFullscreen?(): Promise<boolean>;
  resetTouches?(): Promise<{ requested: boolean }>;
  minimize(): void; toggleMaximize(): void; close(): void;
}
declare global { interface Window { mapper?: MapperAPI } }
export const neutralInput: ControllerInput = { connected: false, buttons: [], lx: 0, ly: 0, rx: 0, ry: 0, lt: 0, rt: 0 };
