'use strict';

const { EventEmitter } = require('node:events');

const ACTIVE_PHASES = new Set(['starting', 'waiting', 'streaming']);

function assertClient(client, name) {
  if (!client || typeof client.start !== 'function' || typeof client.stop !== 'function'
    || typeof client.getStatus !== 'function' || typeof client.getFrame !== 'function'
    || typeof client.getAudio !== 'function' || typeof client.selectDevice !== 'function') {
    throw new TypeError(`MirrorRouter requires an ${name} client with the mirror client API.`);
  }
  if (name === 'AirPlay' && typeof client.restart !== 'function') {
    throw new TypeError('MirrorRouter requires an AirPlay client that supports restart.');
  }
}

function routeStatus(status, source) {
  const routed = status && typeof status === 'object' && !Array.isArray(status) ? { ...status } : {};
  routed.source = source;
  if (source === 'usb') routed.audioSupported = false;
  return routed;
}

class MirrorRouter extends EventEmitter {
  constructor({ airplay, usb } = {}) {
    super();
    assertClient(airplay, 'AirPlay');
    assertClient(usb, 'USB');
    this.airplay = airplay;
    this.usb = usb;
    this._source = 'usb';
    this._activeClient = usb;
    this._transition = Promise.resolve();
    this._routeVersion = 0;
    this._statusHandler = null;
    this._logHandler = null;
    this._airplayRestartPromise = null;
    this._shutdownPromise = null;
    this._closing = false;
    this._bindActive();
  }

  start(options = {}) {
    if (this._closing) return Promise.reject(new Error('MirrorRouter is shutting down.'));
    if (!options || typeof options !== 'object' || Array.isArray(options)) {
      throw new TypeError('MirrorRouter.start options must be an object.');
    }
    const source = options.source === undefined ? 'usb' : options.source;
    if (source !== 'usb' && source !== 'airplay') throw new TypeError("source must be either 'usb' or 'airplay'.");
    const requestedQuality = options.quality === undefined ? 'sharp' : options.quality;
    if (!['sharp', 'balanced', 'native'].includes(requestedQuality)) {
      throw new TypeError("quality must be 'sharp', 'balanced', or 'native'.");
    }
    const quality = source === 'airplay' && requestedQuality === 'native' ? 'sharp' : requestedQuality;
    if (source === 'usb' && (typeof options.udid !== 'string' || !options.udid.trim())) {
      throw new TypeError('USB mirror start requires a non-empty udid.');
    }

    return this._enqueue(() => this._startRoute({ source, quality, udid: options.udid, name: options.name }));
  }

  async _startRoute(options) {
    const previousClient = this._activeClient;
    const previousSource = this._source;
    const nextClient = options.source === 'usb' ? this.usb : this.airplay;
    const nextStatus = nextClient.getStatus();
    const reuseAirPlay = options.source === 'airplay'
      && nextClient !== previousClient
      && this._isRunning(nextClient)
      && this._matchesAirPlayOptions(nextStatus, options);
    this._unbindActive();
    if (this._isRunning(previousClient)) {
      try {
        const stopped = await previousClient.stop();
        if (stopped?.phase === 'error') throw new Error(stopped.error || stopped.message || `${previousSource} mirror did not stop cleanly.`);
      } catch (error) {
        this._bindActive();
        throw error;
      }
    }

    if (nextClient !== previousClient && !reuseAirPlay && this._isRunning(nextClient)) {
      try {
        const stopped = await nextClient.stop();
        if (stopped?.phase === 'error') throw new Error(stopped.error || stopped.message || `${options.source} mirror did not stop cleanly.`);
      } catch (error) {
        this._bindActive();
        throw error;
      }
    }

    this._source = options.source;
    this._activeClient = nextClient;
    this._bindActive();
    this.emit('status', this.getStatus());

    const startOptions = { quality: options.quality };
    if (options.source === 'usb') startOptions.udid = options.udid;
    else if (options.name !== undefined) startOptions.name = options.name;
    const result = reuseAirPlay ? this._activeClient.getStatus() : await this._activeClient.start(startOptions);
    return routeStatus(result, this._source);
  }

  stop() {
    if (this._closing) return Promise.reject(new Error('MirrorRouter is shutting down.'));
    return this._enqueue(async () => {
      const result = await this._activeClient.stop();
      return routeStatus(result || this._activeClient.getStatus(), this._source);
    });
  }

  restartAirPlay() {
    if (this._closing) return Promise.reject(new Error('MirrorRouter is shutting down.'));
    if (this._airplayRestartPromise) return this._airplayRestartPromise;
    let operation;
    operation = this._enqueue(async () => {
      await this.airplay.restart();
      return this.getStatus();
    }).finally(() => {
      if (this._airplayRestartPromise === operation) this._airplayRestartPromise = null;
    });
    this._airplayRestartPromise = operation;
    return operation;
  }

  stopAll() {
    if (this._shutdownPromise) return this._shutdownPromise;
    this._closing = true;
    this._shutdownPromise = this._enqueue(async () => {
      const clients = this._activeClient === this.usb ? [this.usb, this.airplay] : [this.airplay, this.usb];
      const errors = [];
      for (const client of clients) {
        try {
          const stopped = await client.stop();
          if (stopped?.phase === 'error') throw new Error(stopped.error || stopped.message || 'Mirror client did not stop cleanly.');
        } catch (error) {
          errors.push(error);
        }
      }
      if (errors.length) throw new AggregateError(errors, 'One or more mirror clients did not stop cleanly.');
      return routeStatus(this._activeClient.getStatus(), this._source);
    }).catch((error) => {
      // Keep a failed USB teardown retryable; the app must retain its backend
      // instead of terminating the process while the session still owns it.
      this._closing = false;
      this._shutdownPromise = null;
      throw error;
    });
    return this._shutdownPromise;
  }

  getStatus() {
    return routeStatus(this._activeClient.getStatus(), this._source);
  }

  getFrame(afterSequence = 0, deviceId) {
    return this._activeClient.getFrame(afterSequence, deviceId);
  }

  getAudio(afterSequence = 0, deviceId) {
    return this._activeClient.getAudio(afterSequence, deviceId);
  }

  selectDevice(id) {
    return routeStatus(this._activeClient.selectDevice(id), this._source);
  }

  _isRunning(client) {
    const status = client.getStatus();
    return Boolean(status?.running || ACTIVE_PHASES.has(status?.phase) || status?.phase === 'error');
  }

  _matchesAirPlayOptions(status, options) {
    return status?.phase !== 'error'
      && status?.quality === options.quality
      && (options.name === undefined || status?.receiverName === options.name);
  }

  _enqueue(operation) {
    const result = this._transition.then(operation, operation);
    this._transition = result.catch(() => {});
    return result;
  }

  _bindActive() {
    const client = this._activeClient;
    const source = this._source;
    const version = ++this._routeVersion;
    this._statusHandler = (status) => {
      if (this._routeVersion !== version || this._activeClient !== client) return;
      this.emit('status', routeStatus(status, source));
    };
    this._logHandler = (entry) => {
      if (this._routeVersion !== version || this._activeClient !== client) return;
      this.emit('log', entry);
    };
    client.on('status', this._statusHandler);
    client.on('log', this._logHandler);
  }

  _unbindActive() {
    this._routeVersion += 1;
    if (this._statusHandler) this._activeClient.removeListener('status', this._statusHandler);
    if (this._logHandler) this._activeClient.removeListener('log', this._logHandler);
    this._statusHandler = null;
    this._logHandler = null;
  }
}

module.exports = { MirrorRouter };
