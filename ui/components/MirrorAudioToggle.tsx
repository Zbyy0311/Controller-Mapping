import { useEffect, useRef, useState } from 'react';
import type { MapperAPI, MirrorSource, MirrorStatus } from '../types';
import Icon from './Icon';

interface Props { api: MapperAPI; status: MirrorStatus; deviceId: string | null; source?: MirrorSource; compact?: boolean }
export default function MirrorAudioToggle({ api, status, deviceId, source = status.source, compact = false }: Props) {
  const [enabled, setEnabled] = useState(false);
  const [error, setError] = useState('');
  const contextRef = useRef<AudioContext | null>(null);
  const sequence = useRef(0);
  const scheduledUntil = useRef(0);
  const audioUnavailable = source === 'usb' || (status.source === source && status.audioSupported === false);
  const buttonAvailable = !!api.mirrorAudio && !audioUnavailable;

  async function toggle() {
    if (enabled) {
      setEnabled(false); setError('');
      const context = contextRef.current; contextRef.current = null;
      if (context) await context.close().catch(() => {});
      return;
    }
    if (!buttonAvailable) return;
    try {
      const context = new AudioContext();
      await context.resume();
      contextRef.current = context;
      scheduledUntil.current = context.currentTime;
      sequence.current = 0;
      setError(''); setEnabled(true);
    } catch (reason) { setError(reason instanceof Error ? reason.message : String(reason)); }
  }

  useEffect(() => {
    const readAudio = api.mirrorAudio;
    const context = contextRef.current;
    if (!enabled || !readAudio || !context || status.phase !== 'streaming' || status.frameAgeMs === null || status.frameAgeMs > 1500) return;
    let alive = true, pending = false;
    const poll = async () => {
      if (pending || !alive) return;
      pending = true;
      try {
      const chunks = await readAudio.call(api, sequence.current, deviceId ?? undefined);
        if (!alive) return;
        for (const chunk of chunks) {
          sequence.current = Math.max(sequence.current, chunk.sequence);
          if ((deviceId && chunk.deviceId !== deviceId) || ![16, 32].includes(chunk.bitsPerSample) || chunk.channels < 1 || chunk.sampleRate < 8000) continue;
          const bytesPerSample = chunk.bitsPerSample / 8;
          const frameBytes = bytesPerSample * chunk.channels;
          const frameCount = Math.floor(chunk.data.byteLength / frameBytes);
          if (frameCount <= 0) continue;
          const duration = frameCount / chunk.sampleRate;
          const now = context.currentTime;
          const startAt = Math.max(now + 0.015, scheduledUntil.current);
          if (duration > 0.2 || startAt + duration - now > 0.2) continue;
          const buffer = context.createBuffer(chunk.channels, frameCount, chunk.sampleRate);
          const view = new DataView(chunk.data.buffer, chunk.data.byteOffset, chunk.data.byteLength);
          for (let channel = 0; channel < chunk.channels; channel++) {
            const output = buffer.getChannelData(channel);
            for (let frame = 0; frame < frameCount; frame++) {
              const offset = (frame * chunk.channels + channel) * bytesPerSample;
              output[frame] = chunk.bitsPerSample === 16 ? view.getInt16(offset, true) / 32768 : view.getInt32(offset, true) / 2147483648;
            }
          }
          const source = context.createBufferSource();
          source.buffer = buffer; source.connect(context.destination); source.start(startAt);
          source.onended = () => source.disconnect();
          scheduledUntil.current = startAt + duration;
        }
      } catch (reason) { if (alive) setError(reason instanceof Error ? reason.message : String(reason)); }
      finally { pending = false; }
    };
    const timer = window.setInterval(() => { void poll(); }, 45);
    void poll();
    return () => { alive = false; window.clearInterval(timer); };
  }, [api, deviceId, enabled, status.phase]);

  useEffect(() => {
    if (!audioUnavailable || !enabled) return;
    setEnabled(false); setError('');
    const context = contextRef.current; contextRef.current = null;
    if (context) void context.close().catch(() => {});
  }, [audioUnavailable, enabled]);

  useEffect(() => () => { void contextRef.current?.close().catch(() => {}); contextRef.current = null; }, []);
  const unavailableMessage = source === 'usb' ? 'USB 投屏音频尚未接入' : '此投屏来源未提供音频流';
  return <button className="text-tool mirror-audio-toggle" type="button" disabled={!buttonAvailable} aria-label={audioUnavailable ? unavailableMessage : enabled ? '静音投屏音频' : '开启投屏音频'} title={error || (buttonAvailable ? (enabled ? '音频已开启，点击静音' : '音频默认静音，点击开启') : unavailableMessage)} onClick={() => void toggle()}>
    <Icon name={enabled ? 'volume' : 'mute'} size={15} />{audioUnavailable ? (compact ? 'USB 音频未接入' : unavailableMessage) : compact ? (enabled ? '声音' : '静音') : (enabled ? '音频已开启' : '音频静音')}
  </button>;
}
