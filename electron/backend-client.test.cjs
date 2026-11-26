'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const { EventEmitter } = require('node:events');
const { BackendClient } = require('./backend-client.cjs');

class FakeStream extends EventEmitter {
  constructor() {
    super();
    this.destroyed = false;
    this.writableEnded = false;
    this.writable = true;
    this.lines = [];
  }

  write(line, callback) {
    this.lines.push(line);
    if (callback) callback();
    return true;
  }

  end() {
    this.writableEnded = true;
  }
}

class FakeChild extends EventEmitter {
  constructor() {
    super();
    this.stdin = new FakeStream();
    this.stdout = new FakeStream();
    this.stderr = new FakeStream();
    this.killed = false;
    this.stdin.end = () => {
      this.stdin.writableEnded = true;
      this.stdout.emit('end');
      setImmediate(() => this.emit('close', 0, null));
    };
  }

  kill() {
    this.killed = true;
    this.emit('exit', null, 'SIGTERM');
    this.emit('close', null, 'SIGTERM');
    return true;
  }
}

function makeClient(options) {
  const child = new FakeChild();
  const client = new BackendClient(child, options);
  return { child, client };
}

test('correlates concurrent requests by id even when responses arrive out of order', async () => {
  const { child, client } = makeClient();
  const first = client.request('first', { value: 1 });
  const second = client.request('second', { value: 2 });
  const [firstRequest, secondRequest] = child.stdin.lines.map((line) => JSON.parse(line));

  child.stdout.emit('data', `${JSON.stringify({ id: secondRequest.id, result: 'two' })}\n`);
  child.stdout.emit('data', `${JSON.stringify({ id: firstRequest.id, result: 'one' })}\n`);

  assert.deepEqual(await Promise.all([first, second]), ['one', 'two']);
});

test('rejects pending requests when stdout reaches EOF', async () => {
  const { child, client } = makeClient();
  const pending = client.request('wait_for_response', {});
  child.stdout.emit('end');
  await assert.rejects(pending, { code: 'BACKEND_EXITED' });
});

test('rejects a request when its bounded timeout expires', async () => {
  const { client } = makeClient();
  await assert.rejects(client.request('slow', {}, { timeoutMs: 20 }), { code: 'BACKEND_TIMEOUT' });
});

test('parses chunked JSON lines and forwards notifications', async () => {
  const { child, client } = makeClient();
  const notifications = [];
  client.on('notification', (message) => notifications.push(message));
  const request = client.request('detect', {});
  const id = JSON.parse(child.stdin.lines[0]).id;
  const wire = `${JSON.stringify({ event: 'device', data: { connected: true } })}\n${JSON.stringify({ id, result: ['ipad'] })}\n`;

  child.stdout.emit('data', Buffer.from(wire.slice(0, 17)));
  child.stdout.emit('data', Buffer.from(wire.slice(17)));

  assert.deepEqual(notifications, [{ event: 'device', data: { connected: true } }]);
  assert.deepEqual(await request, ['ipad']);
});

test('shutdown ends stdin and completes without waiting indefinitely for stop RPC', async () => {
  const { child, client } = makeClient();
  const started = Date.now();
  const stop = client.stop({ timeoutMs: 1000 });
  const closing = client.shutdown({ deadlineMs: 120, stopTimeoutMs: 1000 });
  await assert.rejects(stop, { code: 'BACKEND_CLOSING' });
  const result = await closing;

  assert.equal(JSON.parse(child.stdin.lines[0]).method, 'stop');
  assert.equal(child.stdin.lines.length, 1);
  assert.equal(child.stdin.writableEnded, true);
  assert.deepEqual(result, { closed: true });
  assert.ok(Date.now() - started < 120);
  assert.equal(child.killed, false);
});
