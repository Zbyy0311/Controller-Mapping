import type { Profile } from '../types';
import Icon from './Icon';
import Select from './Select';
import { inputLabels, mappingKeys } from './MappingCanvas';

interface Props { profile: Profile; selected: string; onSelect: (key: string) => void; onChange: (profile: Profile) => void; running: boolean; imageSize: [number, number]; onReset: () => void }
function NumberField({ label, value, min = 0, max = 100, step = .1, suffix = '%', disabled, onChange }: { label: string; value: number; min?: number; max?: number; step?: number; suffix?: string; disabled: boolean; onChange: (value: number) => void }) {
  return <label className="number-field"><span>{label}</span><span className="number-box"><input aria-label={label} type="number" min={min} max={max} step={step} value={Number(value.toFixed(3))} disabled={disabled} onChange={event => { const value = Number(event.target.value); if (Number.isFinite(value)) onChange(Math.min(max, Math.max(min, value))); }} /><small>{suffix}</small></span></label>;
}
export default function Inspector({ profile, selected, onSelect, onChange, running, imageSize, onReset }: Props) {
  const stickKey = selected === 'left_stick' || selected === 'right_stick' ? selected : null;
  const stick = stickKey ? profile[stickKey] : null;
  const position = stick?.center ?? profile.buttons[selected] ?? [.5, .5];
  const keys = mappingKeys(profile);
  function updatePosition(axis: number, value: number) {
    const copy = structuredClone(profile);
    if (stickKey && copy[stickKey]) {
      const target = copy[stickKey]!;
      const radius = target.radius[axis];
      target.center[axis] = Math.max(radius, Math.min(1 - radius, value / 100));
    } else if (copy.buttons[selected]) copy.buttons[selected][axis] = value / 100;
    onChange(copy);
  }
  function updateRadius(percent: number) {
    if (!stickKey || !stick) return;
    const copy = structuredClone(profile), target = copy[stickKey]!;
    const ratio = imageSize[0] / imageSize[1];
    const maximum = Math.min(target.center[0], 1-target.center[0], target.center[1]/ratio, (1-target.center[1])/ratio);
    const rx = Math.min(maximum, Math.max(.005, percent / 100));
    target.radius = [rx, rx * ratio]; onChange(copy);
  }
  return <aside className="inspector">
    <div className="inspector-title"><h2>键位属性</h2><span>{keys.length} 个映射</span></div>
    <div className="selection-summary"><span className="selection-icon">{stick ? <Icon name="gamepad" size={24} /> : <b>{inputLabels[selected]}</b>}</span><div><h3>{inputLabels[selected] ?? selected}</h3><p>{stick ? '模拟摇杆 → 持续触摸' : '手柄按键 → 触屏按键'}</p></div></div>
    <div className="inspector-section"><h4>输入映射</h4><div className="key-grid">{keys.map(key => <button key={key} className={key === selected ? 'selected' : ''} onClick={() => onSelect(key)}>{key === 'left_stick' ? 'L' : key === 'right_stick' ? 'R' : inputLabels[key] ?? key.toUpperCase()}</button>)}</div></div>
    <div className="inspector-section"><h4>屏幕位置<span>相对坐标</span></h4><div className="coordinate-fields"><NumberField label="X" value={position[0] * 100} disabled={running} onChange={value => updatePosition(0, value)} /><NumberField label="Y" value={position[1] * 100} disabled={running} onChange={value => updatePosition(1, value)} /></div></div>
    {stick ? <div className="inspector-section"><h4>活动范围<Icon name="link" size={13} /></h4><div className="range-value"><span>摇杆半径</span><strong>{(stick.radius[0] * imageSize[0]).toFixed(0)}<small> px</small></strong></div><input className="range" aria-label="摇杆半径" type="range" min="0.5" max={Math.min(stick.center[0], 1-stick.center[0],stick.center[1]/(imageSize[0]/imageSize[1]),(1-stick.center[1])/(imageSize[0]/imageSize[1]))*100} step="0.05" value={stick.radius[0] * 100} disabled={running} onChange={event => updateRadius(Number(event.target.value))} /><p className="field-note">{selected === 'left_stick' ? '满推到达游戏最外层加速圈' : '拨动时持续拖动，回中时释放触点'}<br />横纵半径同步，保持圆形范围。</p></div> : <div className="inspector-section behavior-note"><Icon name="pointer" size={17} /><div><strong>{selected === 'rs' ? 'RS · 右摇杆按下 / 辅助防守' : '按下与松开一一对应'}</strong><p>{selected === 'rs' ? '按住时保持触摸并跟随右摇杆方向；回中继续按住，松开且回中才释放。' : '按住手柄按键时保持触摸，松开时释放。'}</p></div></div>}
    <div className="inspector-section"><h4>摇杆死区<span>{Math.round(profile.deadzone * 100)}%</span></h4><input className="range" aria-label="摇杆死区" type="range" min="0" max="40" value={profile.deadzone * 100} disabled={running} onChange={event => onChange({ ...profile, deadzone: Number(event.target.value) / 100 })} /><div className="range-ticks"><span>0%</span><span>避免回中漂移</span><span>40%</span></div></div>
    <div className="inspector-section orientation-section"><h4>画面方向</h4><Select label="画面方向" value={profile.orientation} disabled={running} onChange={value => onChange({ ...profile, orientation: value as Profile['orientation'] })} options={[
      { value: 'landscape-left', label: '横屏 · Landscape Left' },
      { value: 'landscape-right', label: '横屏 · Landscape Right' },
      { value: 'portrait', label: '竖屏 · Portrait' },
    ]} /></div>
    <div className="inspector-bottom"><button className="subtle-button" disabled={running} onClick={onReset}><Icon name="reset" size={14} />还原为已保存配置</button></div>
  </aside>;
}
