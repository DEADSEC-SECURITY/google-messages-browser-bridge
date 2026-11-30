'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {test} = require('node:test');
const vm = require('node:vm');

const observer = fs.readFileSync(path.resolve(__dirname, '../bridge/inbox.js'), 'utf8');

function varint(input) {
  let remaining = BigInt(input);
  const bytes = [];
  while (remaining >= 128n) {
    bytes.push(Number(remaining & 127n) | 128);
    remaining >>= 7n;
  }
  return Buffer.from([...bytes, Number(remaining)]);
}

function integer(field, value) {
  return Buffer.concat([varint(field * 8), varint(value)]);
}

function blob(field, value) {
  const bytes = Buffer.from(value);
  return Buffer.concat([varint(field * 8 + 2), varint(bytes.length), bytes]);
}

function update(type, status, text) {
  return blob(2, Buffer.concat([
    blob(4, integer(2, status)), integer(5, 1796043420000000n),
    blob(10, blob(2, blob(1, text))), integer(11, type),
    blob(23, blob(1, `chat-${type}`)), blob(24, blob(2, `message-${type}`)),
  ]));
}

test('forwards complete incoming SMS and RCS through the paired page without modifying the data', async () => {
  let decrypted;
  class SubtleCrypto {
    async decrypt() { return decrypted; }
  }
  const forwarded = [];
  const window = {__apolloGoogleMessagesReceive: async (kind, rows) => forwarded.push({kind, rows})};
  window.top = window;
  const page = vm.createContext({SubtleCrypto, TextDecoder, Uint8Array, setTimeout, window,
    location: {origin: 'https://messages.google.com', pathname: '/web/u/0/conversations'}});
  vm.runInContext(observer, page);
  const installed = SubtleCrypto.prototype.decrypt;
  vm.runInContext(observer, page);
  assert.equal(SubtleCrypto.prototype.decrypt, installed);
  const sms = 'Plain SMS. '.repeat(13) + 'Last word.';
  const rcs = 'RCS résume 📩. '.repeat(40) + 'End of message.';
  decrypted = blob(3, Buffer.concat([
    update(1, 100, sms), update(2, 2, 'Outgoing'), update(4, 100, rcs),
  ]));
  const crypto = new SubtleCrypto();
  assert.equal(await crypto.decrypt({name: 'AES-CTR'}, {}, Buffer.alloc(0)), decrypted);
  assert.equal(forwarded.length, 1);
  assert.equal(forwarded[0].kind, 'messages');
  assert.deepEqual(Array.from(forwarded[0].rows, row => [row.id, row.chat, row.text]), [
    ['message-1', 'chat-1', sms], ['message-4', 'chat-4', rcs],
  ]);
});

test('the browser observer skips Google sign-in and pairing pages', () => {
  class SubtleCrypto { decrypt() {} }
  const native = SubtleCrypto.prototype.decrypt;
  const window = {__apolloGoogleMessagesReceive: () => assert.fail('unexpected data')};
  window.top = window;
  for (const location of [
    {origin: 'https://accounts.google.com', pathname: '/web/conversations'},
    {origin: 'https://messages.google.com', pathname: '/web/u/0/pair'},
  ]) vm.runInNewContext(observer, {SubtleCrypto, window, location});
  assert.equal(SubtleCrypto.prototype.decrypt, native);
});
