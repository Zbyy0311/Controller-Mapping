import type { SessionStatus } from './types';

export function mergeStatus(previous: SessionStatus, update: SessionStatus): SessionStatus {
  const { lastStatus, ...summary } = update;
  const next = { ...previous, ...lastStatus, ...summary };
  // The service summary is authoritative; lastStatus may describe an older running frame.
  if (next.phase === 'idle' && next.running === false) {
    next.active = [];
    next.message = '';
    next.error = summary.error ?? null;
  }
  return next;
}

export function statusError(status: SessionStatus): string {
  if (status.error) return typeof status.error === 'string' ? status.error : status.error.message;
  if (status.releaseSucceeded === false) return '映射已停止，但触点释放失败，请检查 iPad。';
  if (status.phase === 'unavailable') return '后端连接中断，无法确认 iPad 触点是否已释放。';
  return '';
}

export function stopMessage(status: SessionStatus): { text: string; error: boolean } {
  if (status.running || status.phase === 'stopping' || status.phase === 'connecting') {
    return { text: '停止请求已发送，正在等待后端确认。', error: false };
  }
  const error = statusError(status);
  if (error) return { text: error, error: true };
  return { text: status.releaseSucceeded === true ? '映射已停止，触点已释放。' : '映射已停止。', error: false };
}
