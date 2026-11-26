import { forwardRef, useEffect, useImperativeHandle, useRef, useState, type ReactNode, type Ref } from 'react';
import type { ImageAsset, MapperAPI, MirrorSource, MirrorStatus } from '../types';
import { activeMirrorSource, mirrorSourceIdleMessage, mirrorSourceName } from '../mirror-source';
import { videoMetrics } from '../video-metrics';

export interface MirrorVideoHandle { captureCurrentFrame: () => ImageAsset | null }
interface Props {
  api: MapperAPI; status: MirrorStatus; deviceId: string | null; frozen: boolean;
  onFrameSize?: (size: [number, number]) => void; onLiveFresh?: (fresh: boolean) => void; className?: string;
  clean?: boolean; onDoubleClick?: () => void;
  unavailableContent?: ReactNode;
}

function statusLabel(status: MirrorStatus, hasFrame: boolean, fresh: boolean, source: MirrorSource) {
  const sourceName = mirrorSourceName(source);
  if (status.phase === 'starting') return status.message || `正在启动 ${sourceName} 投屏…`;
  if (status.phase === 'waiting') return status.message || (hasFrame ? '等待新帧 · 暂时保留上一帧' : source === 'usb' ? 'USB 投屏已启动，等待画面首帧' : '等待 iPad 通过 AirPlay 投屏');
  if (status.phase === 'streaming' && status.frameAgeMs !== null && status.frameAgeMs > 1500) return `画面中断 · 超过 1.5 秒未收到新帧`;
  if (status.phase === 'streaming') return hasFrame ? (fresh ? '' : '画面中断 · 等待新帧') : '通道已建立，等待真实画面首帧';
  if (status.phase === 'error') return status.error || status.message || `${sourceName} 投屏启动失败`;
  return mirrorSourceIdleMessage(source);
}

const MirrorVideo = forwardRef(function MirrorVideo({ api, status, deviceId, frozen, onFrameSize, onLiveFresh, className = '', clean = false, onDoubleClick, unavailableContent }: Props, ref: Ref<MirrorVideoHandle>) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const sequence = useRef(0);
  const inFlight = useRef(false);
  const hasFrame = useRef(false);
  const knownSize = useRef<[number, number]>([0, 0]);
  const [decodeError, setDecodeError] = useState('');
  const [frameVisible, setFrameVisible] = useState(false);
  const [fresh, setFresh] = useState(false);
  const freshRef = useRef(false);
  const lastLocalFrameAt = useRef(0);
  const statusRef = useRef(status);
  statusRef.current = status;
  const source = activeMirrorSource(status);

  function updateFresh(value: boolean) {
    if (freshRef.current === value) return;
    freshRef.current = value; setFresh(value); onLiveFresh?.(value);
  }

  useImperativeHandle(ref, () => ({
    captureCurrentFrame() {
      const canvas = canvasRef.current;
      if (!canvas || !hasFrame.current || !canvas.width || !canvas.height) return null;
      try { return { dataUrl: canvas.toDataURL('image/png'), width: canvas.width, height: canvas.height }; }
      catch { return null; }
    },
  }), []);

  useEffect(() => {
    sequence.current = 0;
    hasFrame.current = false;
    setFrameVisible(false);
    knownSize.current = [0, 0]; lastLocalFrameAt.current = 0; updateFresh(false);
    setDecodeError('');
    videoMetrics.reset();
    const canvas = canvasRef.current;
    if (canvas) canvas.getContext('2d')?.clearRect(0, 0, canvas.width, canvas.height);
  }, [deviceId, onLiveFresh, source, status.quality, status.running]);

  useEffect(() => {
    const checkFreshness = () => {
      const serverFresh = status.frameAgeMs !== null && status.frameAgeMs <= 1500;
      const localFresh = frozen || performance.now() - lastLocalFrameAt.current <= 1500;
      updateFresh(status.phase === 'streaming' && hasFrame.current && !decodeError && serverFresh && localFresh);
    };
    checkFreshness();
    const timer = window.setInterval(checkFreshness, 250);
    return () => window.clearInterval(timer);
  }, [decodeError, frozen, onLiveFresh, status.frameAgeMs, status.phase]);

  useEffect(() => {
    const getFrame = api.mirrorFrame;
    if (!getFrame || status.phase !== 'streaming' || frozen || decodeError) return;
    let raf = 0, lastRequest = -Infinity, disposed = false;
    const drawFrame = async () => {
      raf = requestAnimationFrame(tick);
      if (disposed || inFlight.current) return;
      const now = performance.now();
      const targetFps = status.quality === 'balanced' ? 30 : 60;
      if (now - lastRequest < 1000 / targetFps - 1) return;
      lastRequest = now;
      inFlight.current = true;
      videoMetrics.recordRequest();
      const requestStarted = performance.now();
      try {
        const frame = await getFrame.call(api, sequence.current, deviceId ?? undefined);
        const ipcMs = performance.now() - requestStarted;
        if (!frame) { if (!disposed) videoMetrics.recordEmpty(); return; }
        if (disposed) return;
        const producedAtMs = typeof frame.producedAtMs === 'number' && frame.producedAtMs > 0 ? frame.producedAtMs : null;
        const pipelineMs = producedAtMs === null ? 0 : Date.now() - producedAtMs;
        sequence.current = Math.max(sequence.current, frame.sequence);
        if (deviceId && frame.deviceId !== deviceId) return;
        if (!Number.isInteger(frame.width) || !Number.isInteger(frame.height) || frame.width < 2 || frame.height < 2 || frame.strides.some(value => value <= 0) || frame.planeSizes.some(value => value <= 0)) throw new Error('I420 画面参数无效。');
        const offsets: [number, number, number] = [0, frame.planeSizes[0], frame.planeSizes[0] + frame.planeSizes[1]];
        if (offsets[2] + frame.planeSizes[2] > frame.data.byteLength) throw new Error('I420 画面数据不完整。');
        if (typeof VideoFrame === 'undefined') throw new Error('当前 Chromium 不支持 I420 VideoFrame，无法显示实时投屏。');
        const videoFrameStarted = performance.now();
        const videoFrame = new VideoFrame(frame.data, {
          format: 'I420', codedWidth: frame.width, codedHeight: frame.height,
          timestamp: Math.round(performance.now() * 1000),
          layout: frame.strides.map((stride, index) => ({ offset: offsets[index], stride })),
          colorSpace: { primaries: 'bt709', transfer: 'bt709', matrix: 'bt709', fullRange: frame.fullRange ?? true },
        });
        const videoFrameMs = performance.now() - videoFrameStarted;
        let drawMs = 0;
        try {
          const canvas = canvasRef.current;
          const context = canvas?.getContext('2d', { alpha: false });
          if (!canvas || !context || disposed) return;
          if (canvas.width !== frame.width || canvas.height !== frame.height) {
            canvas.width = frame.width; canvas.height = frame.height;
          }
          const drawStarted = performance.now();
          context.drawImage(videoFrame, 0, 0, frame.width, frame.height);
          drawMs = performance.now() - drawStarted;
          if (!hasFrame.current) { hasFrame.current = true; setFrameVisible(true); }
          lastLocalFrameAt.current = performance.now();
          updateFresh(statusRef.current.frameAgeMs !== null && statusRef.current.frameAgeMs <= 1500);
          if (knownSize.current[0] !== frame.width || knownSize.current[1] !== frame.height) {
            knownSize.current = [frame.width, frame.height];
            onFrameSize?.([frame.width, frame.height]);
          }
          if (producedAtMs !== null) videoMetrics.recordFrame({
            ipcMs, pipelineMs, endToEndMs: Date.now() - producedAtMs, videoFrameMs, drawMs,
            receivedAt: frame.receivedAt, servedAt: frame.servedAt, producedAtMs,
          });
        } finally { videoFrame.close(); }
      } catch (error) {
        if (!disposed) { updateFresh(false); setDecodeError(current => current || (error instanceof Error ? error.message : String(error))); }
      } finally { inFlight.current = false; }
    };
    const tick = () => { void drawFrame(); };
    raf = requestAnimationFrame(tick);
    return () => { disposed = true; cancelAnimationFrame(raf); };
  }, [api, decodeError, deviceId, frozen, onFrameSize, source, status.phase, status.quality]);

  const label = decodeError || statusLabel(status, frameVisible, fresh, source);
  const disconnected = !fresh || status.phase !== 'streaming' || !!decodeError;
  return <div className={`mirror-feed ${disconnected ? 'disconnected' : ''} ${className}`} aria-label={`${mirrorSourceName(source)} 实时投屏画面`} onDoubleClick={onDoubleClick}>
    <canvas ref={canvasRef} style={disconnected ? { visibility: 'hidden' } : undefined} />
    {!clean && disconnected && unavailableContent ? <div className="mirror-feed-empty">{unavailableContent}{decodeError && <p className="mirror-decode-error" role="alert">{decodeError}</p>}</div> : !clean && label && <div className={`mirror-feed-state ${decodeError || status.phase === 'error' ? 'error' : ''}`} role="status"><i className={`status-dot ${fresh && status.phase === 'streaming' && !decodeError ? 'on' : ''}`} /><span>{frozen && fresh && status.phase === 'streaming' && !decodeError ? '画面已冻结' : label}</span></div>}
    {!clean && status.phase === 'streaming' && fresh && !frozen && <div className="mirror-feed-live"><i className="status-dot on" />LIVE</div>}
    {!clean && frozen && frameVisible && fresh && status.phase === 'streaming' && <div className="mirror-feed-frozen">画面已冻结</div>}
  </div>;
});

export default MirrorVideo;
