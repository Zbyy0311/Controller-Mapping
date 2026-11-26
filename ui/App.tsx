import { useCallback, useEffect, useRef, useState } from 'react';
import Sidebar, { Titlebar, type Page } from './components/Sidebar';
import MappingCanvas from './components/MappingCanvas';
import Inspector from './components/Inspector';
import InputMonitor from './components/InputMonitor';
import DevicePage from './components/DevicePage';
import Icon from './components/Icon';
import LatencyPanel from './components/LatencyPanel';
import VideoPipelinePanel from './components/VideoPipelinePanel';
import ActionMenu from './components/ActionMenu';
import AppIcon from './components/AppIcon';
import { videoMetrics } from './video-metrics';
import { previewAPI } from './preview-api';
import { idleMirrorStatus, neutralInput, type ControllerInput, type Detection, type MirrorStatus, type Profile, type SessionStatus } from './types';
import { mergeStatus, statusError, stopMessage } from './session-status';
import { activeMirrorSource, hasFreshMirrorFrame, mirrorSourceName } from './mirror-source';

const api = window.mapper ?? previewAPI();
const isPreview = !window.mapper;
const titles = { mapping: '键位映射', devices: '设备连接', logs: '诊断记录' };
function message(error: unknown) { return error instanceof Error ? error.message.replace(/^Error invoking remote method '[^']+': Error: /, '') : String(error); }
function timeLabel() { return new Date().toLocaleTimeString('zh-CN', { hour12: false }); }
function keepUnchangedInput(current: ControllerInput, next: ControllerInput) {
  return current.connected === next.connected && current.lx === next.lx && current.ly === next.ly && current.rx === next.rx && current.ry === next.ry && current.lt === next.lt && current.rt === next.rt && current.buttons.length === next.buttons.length && current.buttons.every((button, index) => button === next.buttons[index]) ? current : next;
}
export default function App() {
  const [page, setPage] = useState<Page>('mapping');
  const [profile, setProfile] = useState<Profile | null>(null);
  const [savedProfile, setSavedProfile] = useState<Profile | null>(null);
  const [selected, setSelected] = useState('left_stick');
  const [detection, setDetection] = useState<Detection | null>(null);
  const [udid, setUdid] = useState('');
  const [slot, setSlot] = useState(0);
  const [detecting, setDetecting] = useState(false);
  const [saving, setSaving] = useState(false);
  const [stoppingRequest, setStoppingRequest] = useState(false);
  const [mode, setMode] = useState<'simulate' | 'live'>('simulate');
  const [stableStickStart, setStableStickStart] = useState(false);
  const [status, setStatus] = useState<SessionStatus>({ running: false, phase: 'idle', active: [], frames: 0 });
  const [mirrorStatus, setMirrorStatus] = useState<MirrorStatus>(idleMirrorStatus);
  const [floatWindowOpen, setFloatWindowOpen] = useState(false);
  const [mirrorDimensions, setMirrorDimensions] = useState<[number, number]>([0, 0]);
  const [input, setInput] = useState<ControllerInput>(neutralInput);
  const [version, setVersion] = useState('0.5.19');
  const [toast, setToast] = useState<{ text: string; error: boolean } | null>(null);
  const [logs, setLogs] = useState<{ time: string; text: string; error?: boolean }[]>([{ time: timeLabel(), text: '工作台已打开，等待连接设备。' }]);
  const [showMarkers, setShowMarkers] = useState(true);
  const [advanced, setAdvanced] = useState(false);
  const [jsonText, setJsonText] = useState('');
  const toastTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const running = !!status.running || status.phase === 'connecting' || status.phase === 'stopping';
  const dirty = JSON.stringify(profile) !== JSON.stringify(savedProfile);
  const addLog = useCallback((text: string, error = false) => setLogs(old => [...old.slice(-199), { time: timeLabel(), text, error }]), []);
  const notify = useCallback((text: string, error = false) => {
    setToast({ text, error }); if (toastTimer.current) clearTimeout(toastTimer.current);
    toastTimer.current = setTimeout(() => setToast(null), 5500); addLog(text, error);
  }, [addLog]);
  const updateMirrorDimensions = useCallback((size: [number, number]) => {
    if (!size[0] || !size[1]) return;
    setMirrorDimensions(previous => previous[0] === size[0] && previous[1] === size[1] ? previous : size);
  }, []);
  const applyMirrorStatus = useCallback((value: MirrorStatus) => {
    setMirrorStatus(value);
    if (value.phase === 'streaming' && value.width > 0 && value.height > 0) updateMirrorDimensions([value.width, value.height]);
  }, [updateMirrorDimensions]);
  const openConnectionSettings = useCallback(() => { setPage('devices'); }, []);
  const detect = useCallback(async () => {
    setDetecting(true);
    try {
      const value = await api.detect(); setDetection(value);
      if (value.devices.length) setUdid(current => value.devices.some(device => device.udid === current) ? current : value.devices[0].udid);
      else setUdid('');
      if (value.controllers.length) setSlot(current => value.controllers.some(controller => controller.index === current) ? current : value.controllers[0].index);
      const errors = [value.backend_error, value.device_error, value.controller_error].filter(Boolean);
      if (errors.length) notify(errors.join('；'), true);
      else addLog(`检测完成：${value.devices.length} 台 iPad，${value.controllers.length} 个手柄。`);
      const session = await api.getStatus(); setStatus(old => mergeStatus(old, session));
    } catch (error) { notify(message(error), true); }
    finally { setDetecting(false); }
  }, [addLog, notify]);
  useEffect(() => {
    let alive = true;
    api.bootstrap().then(value => { if (!alive) return; setProfile(value.profile); setSavedProfile(value.profile); setVersion(value.version); setFloatWindowOpen(value.settings?.floatWindowOpen === true); return api.getStatus().then(value => { if (alive) setStatus(old => mergeStatus(old, value)); }); }).catch(error => notify(message(error), true));
    api.mirrorStatus?.().then(value => { if (alive) applyMirrorStatus(value); }).catch(error => { if (alive) notify(`读取投屏状态失败：${message(error)}`, true); });
    const off = api.onEvent(event => {
      const data = event.data && typeof event.data === 'object' ? event.data as Record<string, unknown> : {};
      if (event.event === 'float-window-state') {
        setFloatWindowOpen(data.open === true);
      } else if (event.event === 'mirror-status') {
        applyMirrorStatus(data as unknown as MirrorStatus);
      } else if (event.event === 'status' || event.event === 'state') {
        setStatus(old => mergeStatus(old, data as SessionStatus));
        if (data.input) setInput(current => keepUnchangedInput(current, data.input as ControllerInput));
      } else if (event.event === 'backend-exit') {
        setStatus(old => ({ ...old, running: false, phase: 'unavailable', releaseSucceeded: null, error: null }));
        setInput(neutralInput);
        notify('后端连接中断，无法确认 iPad 触点是否已释放。请检查设备并重新检测。', true);
      } else if (event.event === 'error' || event.event === 'backend-error') {
        notify(String(data.message || statusError(data as SessionStatus) || '后端发生错误，请查看诊断记录。'), true);
      } else if (event.event === 'toast') {
        notify(String(data.message ?? ''), !!data.error);
      }
    });
    void detect();
    return () => { alive = false; off(); };
  }, [applyMirrorStatus, detect, notify]);
  useEffect(() => {
    if (isPreview) return;
    let cancelled = false, pending = false;
    const timer = setInterval(() => {
      if (pending) return; pending = true;
      api.controllerState(slot).then(value => { if (!cancelled) setInput(current => keepUnchangedInput(current, value)); }).catch(() => { if (!cancelled) setInput(neutralInput); }).finally(() => { pending = false; });
    }, 1000 / 60);
    return () => { cancelled = true; clearInterval(timer); };
  }, [slot, running]);
  useEffect(() => {
    // Controllers can be plugged in after the startup device scan.
    setDetection(previous => {
      if (!previous) return previous;
      const known = previous.controllers.some(controller => controller.index === slot);
      if (known === input.connected) return previous;
      const controllers = previous.controllers.filter(controller => controller.index !== slot);
      if (input.connected) controllers.push({ index: slot, description: `XInput 手柄 #${slot}` });
      return { ...previous, controllers };
    });
  }, [input.connected, slot]);
  useEffect(() => {
    if (status.phase !== 'stopping') return;
    let alive = true, pending = false;
    const timer = setInterval(() => {
      if (pending) return; pending = true;
      api.getStatus().then(value => { if (alive) setStatus(old => mergeStatus(old, value)); }).catch(() => {}).finally(() => { pending = false; });
    }, 800);
    return () => { alive = false; clearInterval(timer); };
  }, [status.phase]);
  useEffect(() => {
    if (!mirrorStatus.running || !api.mirrorStatus) return;
    let alive = true, pending = false;
    const timer = setInterval(() => {
      if (pending) return; pending = true;
      api.mirrorStatus!().then(value => { if (alive) applyMirrorStatus(value); }).catch(() => {}).finally(() => { pending = false; });
    }, 500);
    return () => { alive = false; clearInterval(timer); };
  }, [applyMirrorStatus, mirrorStatus.phase, mirrorStatus.running]);
  useEffect(() => () => { if (toastTimer.current) clearTimeout(toastTimer.current); }, []);
  function changeProfile(next: Profile) {
    let value = next;
    const oldCenter = profile?.right_stick?.center, nextCenter = next.right_stick?.center;
    const oldRs = profile?.buttons.rs, nextRs = next.buttons.rs;
    const centerMoved = !!oldCenter && !!nextCenter && (oldCenter[0] !== nextCenter[0] || oldCenter[1] !== nextCenter[1]);
    const rsFollowedOldCenter = !!oldCenter && !!oldRs && Math.abs(oldRs[0] - oldCenter[0]) < 1e-6 && Math.abs(oldRs[1] - oldCenter[1]) < 1e-6;
    const rsWasNotMovedSeparately = !!oldRs && !!nextRs && Math.abs(nextRs[0] - oldRs[0]) < 1e-6 && Math.abs(nextRs[1] - oldRs[1]) < 1e-6;
    if (centerMoved && rsFollowedOldCenter && rsWasNotMovedSeparately && nextCenter && nextRs) {
      value = structuredClone(next); value.buttons.rs = [...nextCenter];
    }
    setProfile(value);
  }
  async function save() {
    if (!profile) return; setSaving(true);
    try { const result = await api.saveProfile(profile); setProfile(result.profile); setSavedProfile(result.profile); notify(isPreview ? '已保存在浏览器预览会话中。' : '配置已保存，下次打开会自动载入。'); }
    catch (error) { notify(message(error), true); } finally { setSaving(false); }
  }
  async function load() {
    try { const result = await api.loadProfile(); if (!result) return; const value = 'profile' in result ? result.profile : result; changeProfile(value); setSelected('left_stick'); notify('已导入配置，保存后作为默认配置。'); }
    catch (error) { notify(message(error), true); }
  }
  async function exportDiagnostics() {
    const diagnostics = {
      version, poll_hz: profile?.poll_hz, deadzone: profile?.deadzone,
      stick_settle_ms: stableStickStart ? 25 : 0, session: status,
      mirror: {
        source: activeMirrorSource(mirrorStatus), phase: mirrorStatus.phase, fps: mirrorStatus.fps,
        frameAgeMs: mirrorStatus.frameAgeMs, width: mirrorStatus.width, height: mirrorStatus.height,
        receivedFrames: mirrorStatus.receivedFrames, droppedFrames: mirrorStatus.droppedFrames,
        pipeline: mirrorStatus.pipeline,
      },
      videoDisplay: videoMetrics.snapshot(),
    };
    const text = `${JSON.stringify(diagnostics, null, 2)}\n\n${logs.map(item => `${item.time} ${item.text}`).join('\n')}`;
    try { if (await api.exportLogs(text)) notify('诊断记录已导出，包含采样与发送统计。'); }
    catch (error) { notify(message(error), true); }
  }
  function movePoint(key: string, point: [number, number]) {
    if (!profile || running) return;
    const copy = structuredClone(profile);
    if (key === 'left_stick' || key === 'right_stick') {
      const stick = copy[key]; if (!stick) return;
      stick.center = point.map((value, index) => Math.max(stick.radius[index], Math.min(1 - stick.radius[index], value))) as [number, number];
    } else copy.buttons[key] = point;
    changeProfile(copy);
  }
  const liveWidth = mirrorStatus.width || mirrorDimensions[0];
  const liveHeight = mirrorStatus.height || mirrorDimensions[1];
  const currentMirrorSource = activeMirrorSource(mirrorStatus);
  const currentMirrorSourceName = mirrorSourceName(currentMirrorSource);
  const liveOrientationMismatch = hasFreshMirrorFrame(mirrorStatus) && liveWidth > 0 && liveHeight > 0 && ((profile?.orientation === 'portrait') !== (liveHeight > liveWidth));
  const calibrationBlocked = liveOrientationMismatch;
  const calibrationNotice = liveOrientationMismatch
    ? `${currentMirrorSourceName} 画面为${liveHeight > liveWidth ? '竖屏' : '横屏'}，配置为${profile?.orientation === 'portrait' ? '竖屏' : '横屏'}；请调整画面方向后开始真实映射。`
    : '';
  async function toggleRun() {
    if (running) {
      setStoppingRequest(true);
      setStatus(old => ({ ...old, phase: 'stopping' }));
      try { const result = await api.stop(); setStatus(old => mergeStatus(old, result)); const notice = stopMessage(result); notify(notice.text, notice.error); }
      catch (error) { notify(`停止尚未确认：${message(error)}。可按 F8 重试。`, true); }
      finally { setStoppingRequest(false); }
      return;
    }
    if (!profile) return;
    if (mode === 'live' && calibrationBlocked) { notify(calibrationNotice, true); return; }
    if (mode === 'live' && !udid) { notify('请先连接 iPad 并检测设备。', true); return; }
    setStatus({ running: true, phase: 'connecting', mode, active: [], frames: 0 });
    try {
      const currentInput = await api.controllerState(slot);
      setInput(currentInput);
      if (!currentInput.connected) throw new Error('当前手柄已断开，请检查 PC / XInput 连接。');
      const value = await api.start({ profile, controller: slot, mode, udid, calibrated: true, stick_settle_ms: stableStickStart ? 25 : 0 }); setStatus(old => mergeStatus(old, value)); addLog(mode === 'live' ? '真实映射正在连接。F8 或 Back+Start 可以停止。' : '模拟模式已启动，不会向 iPad 发送触摸。');
    }
    catch (error) {
      notify(message(error), true);
      try { setStatus(await api.getStatus()); }
      catch { setStatus({ running: false, phase: 'unavailable', releaseSucceeded: null }); }
    }
  }
  if (!profile) return <div className="loading-screen"><AppIcon size={56} /><h1>Controller Mapping</h1><p>{toast?.text ?? '正在打开你的映射空间…'}</p>{toast?.error && <button className="button secondary" onClick={() => location.reload()}>重试</button>}</div>;
  const keyCount = 1 + (profile.right_stick ? 1 : 0) + Object.keys(profile.buttons).length;
  const sessionWarning = statusError(status);
  const calibrationImageSize: [number, number] = liveWidth > 0 && liveHeight > 0 ? [liveWidth, liveHeight] : profile.orientation === 'portrait' ? [1488, 2266] : [2266, 1488];
  return <div className="app-shell"><Titlebar api={api} preview={isPreview} /><div className="app-body"><Sidebar page={page} setPage={setPage} detection={detection} detecting={detecting} onDetect={detect} udid={udid} slot={slot} version={version} connected={input.connected} mirrorStatus={mirrorStatus} mappingRunning={running} />
    <main className="main-area">
      <header className="page-header"><div><h1>{titles[page]}</h1><p className="page-description">{page === 'mapping' ? '在实时画面上拖动键位，调整你的操作布局。' : page === 'devices' ? '连接 iPad 和手柄，在这里开启投屏。' : '查看连接状态与运行表现。'}</p></div>
        <div className="header-actions">{page === 'mapping' ? <>
          <div className="mode-switch" role="group" aria-label="映射模式"><button disabled={running} aria-pressed={mode === 'simulate'} className={mode === 'simulate' ? 'selected' : ''} onClick={() => setMode('simulate')}>模拟</button><button disabled={running} aria-pressed={mode === 'live'} className={mode === 'live' ? 'selected' : ''} onClick={() => setMode('live')}>真实输出</button></div>
          <button className={`button ${running ? 'danger' : 'primary'} start-button`} disabled={stoppingRequest} onClick={toggleRun}><Icon name={running ? 'stop' : 'play'} size={17} />{status.phase === 'connecting' ? '取消连接' : status.phase === 'stopping' ? '重试停止' : running ? '停止映射' : '开始映射'}</button>
        </> : <button className="button secondary" disabled={page === 'devices' && (detecting || running)} onClick={page === 'devices' ? detect : exportDiagnostics}><Icon name={page === 'devices' ? 'refresh' : 'download'} className={page === 'devices' && detecting ? 'spin' : ''} size={16} />{page === 'devices' ? detecting ? '正在检测…' : '检测设备' : '导出记录'}</button>}</div>
      </header>
      {sessionWarning && <div className="session-warning" role="alert"><Icon name="help" size={16} /><span>{sessionWarning}</span></div>}
      {page === 'mapping' ? <div className="mapping-layout"><div className="mapping-main">
        <div className="profile-heading"><div className="profile-identity"><span className="profile-app-icon"><Icon name="gamepad" size={23} /></span><div><h2>{profile.name.split('·')[0].trim() || '当前配置'}</h2><span>{keyCount} 个键位 · {profile.orientation === 'portrait' ? '竖屏布局' : '横屏布局'}</span></div></div><div className="profile-heading-tools">
          <button className="text-tool save-profile" disabled={!dirty || saving || running} onClick={save}><Icon name={dirty ? 'save' : 'check'} size={15} />{saving ? '保存中…' : dirty ? '保存修改' : '已保存'}</button>
          <ActionMenu label="配置与更多操作"><button disabled={running} onClick={load}><Icon name="upload" size={16} />导入配置</button><button disabled={running} onClick={() => { setJsonText(JSON.stringify(profile, null, 2)); setAdvanced(true); }}><Icon name="settings" size={16} />高级配置</button><button onClick={openConnectionSettings}><Icon name="link" size={16} />连接设置</button>{running && <button disabled={!status.running || status.phase !== 'running'} onClick={async () => { try { const value = await api.resetTouches?.(); if (value?.requested) notify('已请求重建触点，保持当前摇杆输入即可。'); } catch (error) { notify(message(error), true); } }}><Icon name="refresh" size={16} />重建触点<span>F7</span></button>}</ActionMenu>
        </div></div>
        <MappingCanvas profile={profile} selected={selected} onSelect={setSelected} onPoint={movePoint} active={status.active ?? []} running={running} showMarkers={showMarkers} onToggleMarkers={() => setShowMarkers(value => !value)} onConnect={openConnectionSettings} api={api} mirrorStatus={mirrorStatus} floatWindowOpen={floatWindowOpen} />
        <div className={`calibration-line ${calibrationBlocked ? 'calibration-warning' : ''}`}><Icon name="shield" size={16} /><span>{calibrationNotice || (mode === 'simulate' ? '模拟模式仅显示输入，不会控制 iPad。' : '真实输出会控制 iPad 当前前台画面。')}</span></div>
        <InputMonitor input={input} status={status} />
        <div className="mapping-help"><Icon name="help" size={14} /><p><kbd>F8</kbd> 或 <kbd>Back + Start</kbd> 停止映射 · 切换 App 前先停止</p></div>
      </div><Inspector profile={profile} selected={selected} onSelect={setSelected} onChange={changeProfile} running={running} imageSize={calibrationImageSize} onReset={() => { if (savedProfile) { changeProfile(structuredClone(savedProfile)); notify('已还原为上次保存的配置。'); } }} /></div> : page === 'devices' ? <DevicePage detection={detection} detecting={detecting} onDetect={detect} udid={udid} setUdid={setUdid} slot={slot} setSlot={setSlot} running={running} api={api} mirrorStatus={mirrorStatus} onMirrorStatus={applyMirrorStatus} /> : <section className="logs-page"><div className="section-intro"><h2>运行与连接记录</h2><p>记录只保存在当前会话中。这里的发送耗时是主机提交耗时，并非游戏端到端延迟。</p></div><VideoPipelinePanel status={mirrorStatus} /><LatencyPanel status={status} stableStart={stableStickStart} onStableStart={setStableStickStart} pollHz={profile.poll_hz} onPollHz={poll_hz => changeProfile({ ...profile, poll_hz })} locked={running} /><div className="logs-heading"><span>本次会话</span><span>{logs.length} 条记录</span></div><div className="log-table">{logs.map((item, index) => <div className={`log-row ${item.error ? 'error' : ''}`} key={index}><time>{item.time}</time><span>{item.error ? '错误' : '信息'}</span><p>{item.text}</p></div>)}</div><div className="known-issue"><Icon name="help" size={18} /><p>操作异常时先停止映射，再导出本次记录。记录会包含检测结果和错误提示，方便后续排查。</p></div></section>}
      <footer className="status-bar"><span><i className={`status-dot ${running ? 'on' : ''}`} />{status.phase === 'connecting' ? '正在连接设备' : status.phase === 'stopping' ? '正在停止映射' : running ? mode === 'live' ? '真实映射运行中' : '模拟模式运行中' : sessionWarning ? '状态需要检查' : '映射未启动'}</span><span>{status.message && running ? status.message : dirty ? '有未保存的修改' : '配置已保存'}</span><span className="status-metrics">触点 {sessionWarning ? '—' : status.active?.length ?? 0}/5<i />{status.send_ms === undefined ? '—' : status.send_ms.toFixed(2)} ms 主机发送<i />目标 {profile.poll_hz} Hz</span></footer>
    </main></div>
    {toast && <div role="status" className={`toast ${toast.error ? 'error' : ''}`}><Icon name={toast.error ? 'help' : 'check'} size={18} /><span>{toast.text}</span><button className="icon-button" aria-label="关闭提示" onClick={() => setToast(null)}><Icon name="close" size={15} /></button></div>}
    {advanced && <div className="modal-backdrop"><div className="advanced-modal" role="dialog" aria-modal="true" aria-label="高级配置"><header><div><h2>高级配置</h2><p>修改原始参数，应用前会进行校验。</p></div><button className="icon-button" aria-label="关闭高级配置" onClick={() => setAdvanced(false)}><Icon name="close" /></button></header><textarea aria-label="JSON 配置" spellCheck={false} value={jsonText} onChange={event => setJsonText(event.target.value)} /><footer><button className="button secondary" onClick={() => setAdvanced(false)}>取消</button><button className="button primary" onClick={async () => { try { const validated = await api.validateProfile(JSON.parse(jsonText)); changeProfile(validated); setAdvanced(false); notify('高级配置已应用，请保存修改。'); } catch (error) { notify(message(error), true); } }}>应用配置</button></footer></div></div>}
  </div>;
}
