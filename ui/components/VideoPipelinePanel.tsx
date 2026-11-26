import { useEffect, useState } from 'react';
import type { MirrorStatus, VideoDistribution } from '../types';
import { videoMetrics, type DisplayPipelineSnapshot } from '../video-metrics';

function ms(value: number | null | undefined) {
  return value === null || value === undefined ? '—' : `${value.toFixed(1)} ms`;
}

function dist(value: VideoDistribution | undefined, field: 'p50' | 'p95' = 'p95') {
  return ms(value?.[field]);
}

function hz(value: number | null | undefined) {
  return value === null || value === undefined ? '—' : value.toFixed(1);
}

export default function VideoPipelinePanel({ status }: { status: MirrorStatus }) {
  const [display, setDisplay] = useState<DisplayPipelineSnapshot>(() => videoMetrics.snapshot());
  useEffect(() => {
    const timer = window.setInterval(() => setDisplay(videoMetrics.snapshot()), 500);
    return () => window.clearInterval(timer);
  }, []);
  const pipeline = status.pipeline;
  const rtp = pipeline?.rtp;
  return <section className="latency-panel" aria-label="USB 画面链路诊断">
    <div className="latency-heading">
      <div><h3>USB 画面链路</h3><p>分段统计电脑这一侧的画面处理；显示阶段仅在键位页可见实时画面时更新。</p></div>
      <span>{pipeline?.samples ? `${pipeline.samples} 帧解码样本` : 'USB 投屏启动后统计'}</span>
    </div>
    <div className="latency-metrics">
      <div><span>接收 / 解码 / 显示</span><strong>{hz(pipeline?.receive_hz)} / {hz(pipeline?.decode_hz)} / {hz(display.displayHz)} Hz</strong></div>
      <div><span>编码帧队列 · 等待 P95 / 最大深度</span><strong>{dist(pipeline?.queue_ms)} / {pipeline?.queue_depth_max ?? '—'}</strong></div>
      <div><span>HEVC 解码 · P95 / 初始化 P95</span><strong>{dist(pipeline?.decode_ms)} / {dist(pipeline?.init_ms)}</strong></div>
      <div><span>缩放 + 色彩转换 · P95</span><strong>{dist(pipeline?.reformat_ms)}{pipeline?.scaled ? ' · 含缩放' : ' · 不缩放'}</strong></div>
      <div><span>旋转 · P95</span><strong>{dist(pipeline?.rotate_ms)}</strong></div>
      <div><span>像素拷贝 · P95</span><strong>{dist(pipeline?.copy_ms)}</strong></div>
      <div><span>主进程持有 P95 / IPC 往返 P95</span><strong>{dist(display.mainAgeMs)} / {dist(display.ipcMs)}</strong></div>
      <div><span>绘制 P95 / 产出到绘制 P95</span><strong>{dist(display.drawMs)} / {dist(display.endToEndMs)}</strong></div>
    </div>
    <div className="latency-metrics">
      <div><span>RTP 丢包估算</span><strong>{rtp?.loss_pct === null || rtp?.loss_pct === undefined ? '—' : `${rtp.loss_pct.toFixed(2)}%`}</strong></div>
      <div><span>丢包 / 期望包（自首个观测包）</span><strong>{rtp ? `${rtp.loss_packets} / ${rtp.expected}` : '—'}</strong></div>
      <div><span>解码错误 / 未读替换帧</span><strong>{pipeline?.decode_errors ?? '—'} / {status.droppedFrames}</strong></div>
      <div><span>解码路径 / 显示帧间隔 P95</span><strong>{pipeline?.hwaccel ? `硬解 ${pipeline.hwaccel}` : '软件'} / {dist(display.frameIntervalMs)}</strong></div>
    </div>
    <p>“编码帧队列”保存的是有参考关系的 HEVC 帧，不能像显示队列那样只保留最新一帧；这里统计的是解码前的等待时间。显示端本来只绘制最新画面。清晰优先不缩放，reformat 的 P95 即色彩转换；流畅优先的同一数值含缩放，swscale 单次完成、无法拆成两项。“产出到绘制”是电脑内从 Python 产出帧到 canvas 绘制的耗时，不含 iPad 采集、USB 设备侧编码和游戏渲染，也不等于玻璃到玻璃延迟。RTP 丢包为接收计数器估算，不能与 `drop_fps` 混为一谈。</p>
  </section>;
}
