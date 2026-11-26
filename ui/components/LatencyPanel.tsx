import type { SessionStatus } from '../types';
import Select from './Select';

const ms = (value: number | null | undefined) => typeof value === 'number' && Number.isFinite(value) ? `${value.toFixed(2)} ms` : '等待采样';
export default function LatencyPanel({ status, stableStart, onStableStart, pollHz, onPollHz, locked }: { status: SessionStatus; stableStart: boolean; onStableStart: (value: boolean) => void; pollHz: number; onPollHz: (value: number) => void; locked: boolean }) {
  const value = status.latency;
  return <section className="latency-panel" aria-label="输入延迟诊断">
    <div className="latency-heading"><div><h3>输入延迟</h3><p>{status.running ? status.mode === 'simulate' ? '模拟模式 · 电脑处理统计，不含实际设备发送' : '真实输出 · 电脑处理统计' : value?.samples ? '已停止 · 上次会话统计' : '实时观察电脑这一段的处理情况'}</p></div><span>{value?.samples ? `${value.samples} 个采样间隔` : '映射启动后统计'}</span></div>
    <div className="latency-metrics"><div><span>采样等待 · 估算</span><strong>{ms(value?.sample_wait_estimate_ms)}</strong></div><div><span>主机处理 · 中位数</span><strong>{ms(value?.host_processing_ms.p50)}</strong></div><div><span>发送耗时 · P95</span><strong>{ms(value?.send_ms.p95)}</strong></div><div><span>实测采样率</span><strong>{value?.sample_hz ? `${value.sample_hz.toFixed(1)} Hz` : '等待采样'}</strong></div></div>
    <div className="sampling-settings"><label><span>映射采样频率</span><Select label="映射采样频率" value={String(pollHz)} disabled={locked} onChange={value => onPollHz(Number(value))} options={[
      ...(![60, 120, 240, 500].includes(pollHz) ? [{ value: String(pollHz), label: `${pollHz} Hz` }] : []),
      { value: '60', label: '60 Hz', description: '16.67 ms' },
      { value: '120', label: '120 Hz', description: '8.33 ms' },
      { value: '240', label: '240 Hz', description: '4.17 ms' },
      { value: '500', label: '500 Hz', description: '2 ms · 实验' },
    ]} /></label><span>采样间隔 P95 <b>{ms(value?.sample_interval_ms.p95)}</b><br />最长采样间隔 <b>{ms(value?.sample_interval_ms.max)}</b></span></div>
    <p>实测采样率接近目标但最长间隔偏大，说明存在间歇停顿；发送耗时偏高时，提高目标频率也无法消除发送瓶颈。停止映射后可切换频率做对比，保存配置后下次继续使用。</p>
    <p>主机处理包含发送耗时，两者不能相加。手柄无线传输、iPad 接收和游戏渲染尚未包含，因此这些数值不能当作手柄到 iPad 的完整延迟。60 FPS 画面的单帧间隔约为 16.7 ms。</p>
    <p>手柄回报率决定电脑多久能收到新输入，映射采样频率决定程序多久读取一次。更高的采样频率不会提高手柄本身的回报率；死区内不产生摇杆触摸，若小幅移动不响应，可在键位属性中逐步调低死区并检查漂移。</p>
    <details><summary>怎样测真实设备响应时间？</summary><p>用高速摄像同时拍到手柄按键和 iPad 屏幕，统计按下到画面响应之间的帧数：240 FPS 录像每帧约 4.17 ms。电脑上的实时投屏还含采集与回传延迟，应观察 iPad 本机屏幕。</p></details>
    <details><summary>摇杆触点恢复 · 实验选项</summary><p>偶发不移动时，可按 F7 或点击“重建触点”，释放全部触点后按当前输入重新建立。</p><label className="stable-start-option"><input type="checkbox" checked={stableStart} disabled={!!status.running} onChange={event => onStableStart(event.target.checked)} />新摇杆触点先在中心保持至少 25 ms（仅本次会话）</label><p>此项默认关闭，保留原起始时序。开启后可能增加首次移动等待；对 LB 与左摇杆故障的改善尚未经过真机验证，停止映射后才能修改。</p></details>
  </section>;
}
