const encoder = new TextEncoder();
const unpairedSurrogate = /[\uD800-\uDFFF]/u;

function failure(code) {
  return Object.freeze({ state: 'failed', code });
}

function messageSize(text, limit) {
  if (typeof text !== 'string') return failure('decode-failure');
  if (text.length > limit) return failure('resource-limit');
  if (unpairedSurrogate.test(text)) return failure('decode-failure');
  const size = encoder.encode(text).byteLength;
  return size > limit ? failure('resource-limit') : { size };
}

export function openChannel(openSocket, url, {
  signal, ownerSignal, maxMessageBytes, maxQueueBytes, maxQueueEntries, release,
}) {
  const signals = ownerSignal === undefined ? [signal] : [signal, ownerSignal];
  return new Promise((resolve) => {
    if (signals.some((source) => source.aborted)) {
      release();
      resolve({ code: 'cancelled' });
      return;
    }

    let socket;
    try {
      // The host factory enforces both options before the handshake.
      socket = openSocket(url, { credentials: 'omit', redirect: 'error' });
    } catch {
      release();
      resolve({ code: 'transport-error' });
      return;
    }
    if (!socket || typeof socket.addEventListener !== 'function' ||
        typeof socket.removeEventListener !== 'function' || typeof socket.close !== 'function' ||
        typeof socket.send !== 'function' || ![0, 1, 2, 3].includes(socket.readyState)) {
      release();
      resolve({ code: 'transport-error' });
      return;
    }

    const queue = [];
    let receivedBytes = 0;
    let terminal;

    function finish(code, closeCode) {
      if (terminal) return terminal;
      terminal = Object.freeze({ state: 'closed', code, closeCode });
      queue.length = 0;
      receivedBytes = 0;
      for (const source of signals) source.removeEventListener('abort', onAbort);
      socket.removeEventListener('open', onOpen);
      socket.removeEventListener('error', onError);
      socket.removeEventListener('message', onMessage);
      if (socket.readyState === 3) {
        socket.removeEventListener('close', onClose);
        release();
      } else if (socket.readyState < 2) {
        try {
          socket.close();
        } catch {
          // The socket keeps its quota until a close event confirms cleanup.
        }
      }
      resolve({ code });
      return terminal;
    }

    function onAbort() {
      finish('cancelled');
    }

    function onOpen() {
      resolve({ channel });
    }

    function onClose(event) {
      if (terminal) {
        release();
        return;
      }
      finish('disconnected', event.code);
    }

    function onError() {
      finish('transport-error');
    }

    function onMessage(event) {
      const text = event.data;
      const { size, code } = messageSize(text, maxMessageBytes);
      if (code) {
        finish(code);
        return;
      }
      if (queue.length >= maxQueueEntries || size > maxQueueBytes - receivedBytes) {
        finish('resource-limit');
        return;
      }
      queue.push({ text, size });
      receivedBytes += size;
    }

    function send(text) {
      if (terminal) return terminal;
      if (socket.readyState !== 1) return finish('disconnected');
      if (text === '') return failure('invalid-request');
      const { size, code } = messageSize(text, maxMessageBytes);
      if (code) return failure(code);
      const buffered = socket.bufferedAmount;
      if (!Number.isSafeInteger(buffered) || buffered < 0) return finish('transport-error');
      if (size > maxQueueBytes - buffered) return failure('backpressure');
      try {
        socket.send(text);
        return Object.freeze({ state: 'sent' });
      } catch {
        return finish('transport-error');
      }
    }

    function receive() {
      if (terminal) return terminal;
      if (socket.readyState !== 1) return finish('disconnected');
      const message = queue.shift();
      if (!message) return Object.freeze({ state: 'empty' });
      receivedBytes -= message.size;
      return Object.freeze({ state: 'message', text: message.text });
    }

    const channel = Object.freeze({ send, receive, close: () => finish('closed') });
    socket.addEventListener('open', onOpen, { once: true });
    socket.addEventListener('close', onClose, { once: true });
    socket.addEventListener('error', onError, { once: true });
    socket.addEventListener('message', onMessage);
    for (const source of signals) source.addEventListener('abort', onAbort, { once: true });
    if (signals.some((source) => source.aborted)) onAbort();
    else if (socket.readyState === 1) onOpen();
    else if (socket.readyState === 3) finish('disconnected');
  });
}
