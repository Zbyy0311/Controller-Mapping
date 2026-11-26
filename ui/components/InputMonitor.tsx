import type { ControllerInput, SessionStatus } from '../types';
import Icon from './Icon';
import { inputLabels } from './MappingCanvas';

export default function InputMonitor({ input, status }: { input: ControllerInput; status: SessionStatus }) {
  const labelFor = (key: string) => inputLabels[key] ?? key.toUpperCase();
  const pressed = (key: string) => input.buttons.includes(key) || (key === 'rs' && input.buttons.includes('r3'));
  return <section className="input-monitor"><div className="monitor-heading"><h3><Icon name="activity" size={16} />实时输入</h3><span><i className={`status-dot ${input.connected ? 'on' : ''}`} />{input.connected ? '手柄已连接' : '等待手柄连接'}</span></div><div className="monitor-body">
    <Stick label="左摇杆" x={input.lx} y={input.ly} /><Stick label="右摇杆" x={input.rx} y={input.ry} />
    <div className="monitor-buttons"><div className="monitor-shoulders">{['lb', 'lt', 'rt', 'rb', 'rs'].map(key => <span key={key} className={`${key === 'rs' ? 'monitor-rs' : ''} ${pressed(key) || (key === 'lt' ? input.lt > .55 : key === 'rt' ? input.rt > .55 : false) ? 'pressed' : ''}`}>{labelFor(key)}</span>)}</div><div className="monitor-face">{['a', 'b', 'x', 'y'].map(key => <span key={key} className={`face-${key} ${pressed(key) ? 'pressed' : ''}`}>{labelFor(key)}</span>)}<small>{input.buttons.length ? input.buttons.map(labelFor).join(' + ') : '按下按键，查看输入反馈'}</small></div></div>
    <div className="touch-capacity"><span>活动触点</span><strong>{status.active?.length ?? 0}<small> / 5</small></strong><div>{Array.from({ length: 5 }, (_, i) => <i key={i} className={i < (status.active?.length ?? 0) ? 'used' : ''} />)}</div></div>
  </div></section>;
}
function Stick({ label, x, y }: { label: string; x: number; y: number }) {
  return <div className="monitor-stick"><div className="mini-stick"><span className="mini-cross horizontal" /><span className="mini-cross vertical" /><i style={{ transform: `translate(calc(-50% + ${x * 15}px),calc(-50% + ${y * 15}px))` }} /></div><div><span>{label}</span><code>X {x.toFixed(2)} <i /> Y {y.toFixed(2)}</code></div></div>;
}
