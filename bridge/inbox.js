(() => {
  // Observe Google Messages updates after the paired web client authenticates
  // and decodes them. Leave the browser's crypto inputs and outputs alone.
  const receive = window.__apolloGoogleMessagesReceive;
  const path = /^\/web\/(?:u\/[0-9]+\/)?conversations(?:\/|$)/;
  if (location.origin !== 'https://messages.google.com' || window.top !== window ||
      !path.test(location.pathname) || typeof receive !== 'function') return;

  const nativeDecrypt = SubtleCrypto.prototype.decrypt;
  if (nativeDecrypt.apolloInboxObserver) return;
  const pending = [];
  let draining = false;
  const decoder = new TextDecoder('utf-8', {fatal: true});

  function fieldsOf(bytes) {
    if (!(bytes instanceof Uint8Array)) throw Error('Invalid protobuf message');
    const output = new Map();
    let cursor = 0;
    function varint() {
      let value = 0n;
      for (let n = 0; n < 10 && cursor < bytes.length; n++) {
        const next = bytes[cursor++];
        value |= BigInt(next & 127) << BigInt(n * 7);
        if (next < 128) return value;
      }
      throw Error('Invalid protobuf varint');
    }
    while (cursor < bytes.length) {
      const tag = Number(varint());
      const wire = tag & 7;
      const number = tag >>> 3;
      if (!number) throw Error('Invalid protobuf field');
      let value;
      if (wire === 0) value = varint();
      else if (wire === 2) {
        const length = Number(varint());
        if (length > bytes.length - cursor) throw Error('Invalid protobuf length');
        value = bytes.subarray(cursor, cursor += length);
      } else if (wire === 1 || wire === 5) {
        cursor += wire === 1 ? 8 : 4;
        if (cursor > bytes.length) throw Error('Invalid protobuf fixed field');
        continue;
      } else throw Error('Invalid protobuf wire type');
      if (!output.has(number)) output.set(number, []);
      output.get(number).push(value);
    }
    return output;
  }

  const list = (fields, tag) => fields.get(tag) || [];
  const value = (fields, tag) => list(fields, tag)[0];
  const string = (fields, tag) => decoder.decode(value(fields, tag));
  const nested = (fields, tag) => fields.has(tag) ? fieldsOf(value(fields, tag)) : new Map();

  function message(raw) {
    const data = fieldsOf(raw);
    const status = Number(value(nested(data, 4), 2));
    if (!(status >= 100 && status <= 118) || status === 117) return null;
    const alternateId = nested(data, 24);
    const id = string(alternateId, 2) || string(data, 1) || string(alternateId, 1);
    const chat = string(data, 7) || string(nested(data, 23), 1);
    const stamp = Number(value(data, 5)) / 1000;
    const text = list(data, 10).map(fieldsOf).map(part => string(nested(part, 2), 1)).join('');
    const participant = nested(data, 25);
    const sender = string(participant, 3) || string(participant, 2);
    return id && chat && stamp > 0 && text ? {id, chat, stamp:Math.trunc(stamp), text, sender} : null;
  }

  function conversation(raw) {
    const data = fieldsOf(raw);
    const chat = string(data, 1) || string(nested(data, 31), 1);
    const title = string(data, 2);
    const participants = list(data, 20).map(fieldsOf).filter(person => value(person, 6) !== 1n);
    const group = value(data, 10) === 1n || participants.length > 1;
    const recipient = !group && participants.length === 1 ? string(nested(participants[0], 1), 2) : '';
    const stamp = Number(value(data, 5)) / 1000;
    return chat && stamp > 0 ? {chat, title, group, recipient, stamp:Math.trunc(stamp)} : null;
  }

  function emit(buffer) {
    const updates = fieldsOf(new Uint8Array(buffer));
    if (updates.size !== 1) return;
    const field = updates.has(3) ? 3 : 2;
    if (!updates.has(field)) return;
    const records = [];
    for (const raw of list(nested(updates, field), 2)) {
      try {
        const record = field === 3 ? message(raw) : conversation(raw);
        if (record) records.push(record);
      } catch (_) {
        // An unsupported record must not discard the rest of the batch.
      }
    }
    if (!records.length) return;
    pending.push([field === 3 ? 'messages' : 'conversations', records]);
    if (!draining) void drain();
  }

  async function drain() {
    draining = true;
    try {
      while (pending.length) {
        await receive(...pending[0]);
        pending.shift();
      }
    } catch (_) {
      // SQLite commits before acknowledging the batch, so retrying is safe.
      setTimeout(() => void drain(), 1000);
      return;
    }
    draining = false;
  }

  async function decrypt(algorithm, key, ciphertext) {
    const cleartext = await Reflect.apply(nativeDecrypt, this, [algorithm, key, ciphertext]);
    if (algorithm?.name === 'AES-CTR' && cleartext.byteLength <= 2 ** 20) {
      try { emit(cleartext); } catch (_) {
        // The client uses this same crypto primitive for non-message data.
      }
    }
    return cleartext;
  }
  decrypt.apolloInboxObserver = true;
  SubtleCrypto.prototype.decrypt = decrypt;
})();
