'use strict';

const { EventEmitter } = require('node:events');
const { StringDecoder } = require('node:string_decoder');

const DEFAULT_MAX_LINE_BYTES = 32 * 1024 * 1024;
const DEFAULT_MAX_LOG_BYTES = 256 * 1024;

class BackendRpcError extends Error {
  constructor(message, code = 'BACKEND_RPC_ERROR') {
    super(message);
    this.name = 'BackendRpcError';
    this.code = code;
  }
}

class BackendClient extends EventEmitter {
  constructor(child, { maxLineBytes = DEFAULT_MAX_LINE_BYTES, maxLogBytes = DEFAULT_MAX_LOG_BYTES } = {}) {
    super();
    if (!child || !child.stdin || !child.stdout || !child.stderr || typeof child.on !== 'function') {
      throw new TypeError('BackendClient requires a child process with piped stdin, stdout, and stderr.');
    }

    this.child = child;
    this.maxLineBytes = maxLineBytes;
    this.maxLogBytes = maxLogBytes;
    this.pending = new Map();
    this.nextId = 1;
    this.stdoutBuffer = '';
    this.stdoutDecoder = new StringDecoder('utf8');
    this.discardingOversizedLine = false;
    this.stderrLog = '';
    this.dead = false;
    this.closed = false;
    this.closing = false;
    this.shutdownPromise = null;
    this.stopPromise = null;
    this.exitEmitted = false;

    child.stdout.on('data', (chunk) => this._onStdout(chunk));
    child.stdout.on('end', () => {
      const remaining = this.stdoutDecoder.end();
      if (remaining) this._onStdout(remaining);
      this._markUnavailable('stdout_eof');
    });
    child.stdout.on('error', (error) => this._onProcessError(error));
    child.stderr.on('data', (chunk) => this._onStderr(chunk));
    child.stderr.on('error', (error) => this._onProcessError(error));
    child.on('error', (error) => this._onProcessError(error));
    child.on('exit', (code, signal) => this._onProcessExit(code, signal, 'exit'));
    child.on('close', (code, signal) => this._onProcessExit(code, signal, 'close'));
  }

  request(method, params = {}, { timeoutMs = 5000 } = {}) {
    if (this.closing) return Promise.reject(new BackendRpcError('Backend is shutting down.', 'BACKEND_CLOSING'));
    return this._request(method, params, timeoutMs);
  }

  stop({ timeoutMs = 8000 } = {}) {
    if (this.stopPromise) return this.stopPromise;
    const request = this.request('stop', {}, { timeoutMs });
    let shared;
    shared = request.finally(() => {
      if (this.stopPromise === shared) this.stopPromise = null;
    });
    this.stopPromise = shared;
    return shared;
  }

  _request(method, params, timeoutMs) {
    if (this.dead || this.closed) {
      return Promise.reject(new BackendRpcError('Backend process is unavailable.', 'BACKEND_EXITED'));
    }
    if (typeof method !== 'string' || !method || !params || typeof params !== 'object' || Array.isArray(params)) {
      return Promise.reject(new TypeError('RPC method must be a string and params must be an object.'));
    }
    if (!Number.isFinite(timeoutMs) || timeoutMs <= 0) {
      return Promise.reject(new TypeError('RPC timeout must be a positive finite number.'));
    }

    const id = this._nextRequestId();
    const message = JSON.stringify({ id, method, params });
    const line = `${message}\n`;

    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this._settle(id, new BackendRpcError(`Backend request '${method}' timed out after ${timeoutMs} ms.`, 'BACKEND_TIMEOUT'));
      }, timeoutMs);
      this.pending.set(id, { resolve, reject, timer, method });

      try {
        this.child.stdin.write(line, (error) => {
          if (error) this._settle(id, new BackendRpcError(`Could not write to backend: ${error.message}`, 'BACKEND_STDIN_ERROR'));
        });
      } catch (error) {
        this._settle(id, new BackendRpcError(`Could not write to backend: ${error.message}`, 'BACKEND_STDIN_ERROR'));
      }
    });
  }

  _nextRequestId() {
    while (this.pending.has(this.nextId)) this.nextId += 1;
    const id = this.nextId;
    this.nextId = this.nextId >= Number.MAX_SAFE_INTEGER ? 1 : this.nextId + 1;
    return id;
  }

  _onStdout(chunk) {
    this.stdoutBuffer += Buffer.isBuffer(chunk) ? this.stdoutDecoder.write(chunk) : String(chunk);
    while (true) {
      const newline = this.stdoutBuffer.indexOf('\n');
      if (newline < 0) {
        if (Buffer.byteLength(this.stdoutBuffer, 'utf8') > this.maxLineBytes) {
          this.stdoutBuffer = '';
          this.discardingOversizedLine = true;
          this._emitBackendError(new BackendRpcError('Backend emitted a JSON line larger than the configured limit.', 'BACKEND_LINE_TOO_LARGE'));
        }
        return;
      }

      const line = this.stdoutBuffer.slice(0, newline);
      this.stdoutBuffer = this.stdoutBuffer.slice(newline + 1);
      if (this.discardingOversizedLine) {
        this.discardingOversizedLine = false;
        continue;
      }
      if (Buffer.byteLength(line, 'utf8') > this.maxLineBytes) {
        this._emitBackendError(new BackendRpcError('Backend emitted a JSON line larger than the configured limit.', 'BACKEND_LINE_TOO_LARGE'));
        continue;
      }
      if (!line.trim()) continue;
      this._handleLine(line);
    }
  }

  _handleLine(line) {
    let message;
    try {
      message = JSON.parse(line);
    } catch (error) {
      this._emitBackendError(new BackendRpcError(`Backend stdout contained invalid JSON: ${error.message}`, 'BACKEND_INVALID_JSON'));
      return;
    }

    if (!message || typeof message !== 'object' || Array.isArray(message)) {
      this._emitBackendError(new BackendRpcError('Backend stdout contained a non-object protocol message.', 'BACKEND_INVALID_MESSAGE'));
      return;
    }
    if (typeof message.event === 'string') {
      this.emit('notification', { event: message.event, data: message.data });
      return;
    }
    if (!Number.isSafeInteger(message.id)) {
      this._emitBackendError(new BackendRpcError('Backend response did not contain a valid request id.', 'BACKEND_INVALID_MESSAGE'));
      return;
    }

    const pending = this.pending.get(message.id);
    if (!pending) return;
    if (message.error && typeof message.error === 'object') {
      const error = new BackendRpcError(
        typeof message.error.message === 'string' ? message.error.message : 'Backend request failed.',
        typeof message.error.code === 'string' ? message.error.code : 'BACKEND_RPC_ERROR',
      );
      this._settle(message.id, error);
      return;
    }
    if (!Object.prototype.hasOwnProperty.call(message, 'result')) {
      this._settle(message.id, new BackendRpcError('Backend response contained neither result nor error.', 'BACKEND_INVALID_MESSAGE'));
      return;
    }
    this._settle(message.id, null, message.result);
  }

  _onStderr(chunk) {
    const text = Buffer.isBuffer(chunk) ? chunk.toString('utf8') : String(chunk);
    const retained = (value) => {
      const bytes = Buffer.from(value, 'utf8');
      return bytes.length > this.maxLogBytes ? bytes.subarray(bytes.length - this.maxLogBytes).toString('utf8') : value;
    };
    this.stderrLog = retained(this.stderrLog + text);
    this.emit('log', { stream: 'stderr', text: retained(text) });
  }

  _onProcessError(error) {
    const wrapped = new BackendRpcError(`Backend process error: ${error.message}`, 'BACKEND_PROCESS_ERROR');
    this._emitBackendError(wrapped);
    this._markUnavailable('process_error', { message: error.message, code: wrapped.code });
  }

  _onProcessExit(code, signal, reason) {
    this.closed = true;
    this._markUnavailable(reason, { code, signal });
  }

  _markUnavailable(reason, details = {}) {
    if (this.dead) return;
    this.dead = true;
    const error = new BackendRpcError('Backend process exited before completing the request.', 'BACKEND_EXITED');
    for (const id of this.pending.keys()) this._settle(id, error);
    if (!this.exitEmitted) {
      this.exitEmitted = true;
      this.emit('backend-exit', { reason, ...details });
    }
  }

  _emitBackendError(error) {
    this.emit('backend-error', { message: error.message, code: error.code || 'BACKEND_ERROR' });
  }

  _settle(id, error, result) {
    const pending = this.pending.get(id);
    if (!pending) return;
    this.pending.delete(id);
    clearTimeout(pending.timer);
    if (error) pending.reject(error);
    else pending.resolve(result);
  }

  _failAll(error) {
    for (const id of this.pending.keys()) this._settle(id, error);
  }

  shutdown({ deadlineMs = 5000, stopTimeoutMs = 8000 } = {}) {
    if (this.shutdownPromise) return this.shutdownPromise;
    const budget = Math.max(1, Math.min(5000, Number.isFinite(deadlineMs) ? deadlineMs : 5000));
    const stopBudget = Math.max(1, Math.min(stopTimeoutMs, budget - Math.min(1000, Math.floor(budget / 3))));
    const stopPromise = !this.closed && !this.dead && this.child.stdin.writable !== false
      ? this.stop({ timeoutMs: stopBudget })
      : Promise.resolve();
    this.closing = true;
    this.shutdownPromise = this._shutdown(budget, stopPromise);
    return this.shutdownPromise;
  }

  async _shutdown(budget, stopPromise) {
    const deadline = Date.now() + budget;
    const stopWait = Math.max(1, budget - Math.min(1000, Math.floor(budget / 3)));
    await Promise.race([
      Promise.resolve(stopPromise).catch(() => undefined),
      new Promise((resolve) => setTimeout(resolve, stopWait)),
    ]);

    this._failAll(new BackendRpcError('Backend is shutting down.', 'BACKEND_CLOSING'));
    try {
      if (!this.child.stdin.destroyed && !this.child.stdin.writableEnded) this.child.stdin.end();
    } catch {
      // Continue to the bounded process wait and kill fallback.
    }

    if (!this.closed) {
      const remaining = Math.max(0, deadline - Date.now());
      const exited = await this._waitForClose(remaining);
      if (!exited && typeof this.child.kill === 'function') {
        try { this.child.kill(); } catch { /* The process may have exited concurrently. */ }
        await this._waitForClose(Math.max(0, deadline - Date.now()));
      }
    }
    return { closed: this.closed };
  }

  _waitForClose(timeoutMs) {
    if (this.closed) return Promise.resolve(true);
    if (timeoutMs <= 0) return Promise.resolve(false);
    return new Promise((resolve) => {
      let settled = false;
      const finish = (closed) => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        this.child.removeListener('close', onClose);
        resolve(closed);
      };
      const onClose = () => finish(true);
      const timer = setTimeout(() => finish(this.closed), timeoutMs);
      this.child.once('close', onClose);
    });
  }
}

module.exports = { BackendClient, BackendRpcError };
