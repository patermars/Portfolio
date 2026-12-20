// The web app keeps Whisker's original API. Each tab has its own Python worker.
let worker;
let timeout;
let nextID = 0;
const pending = new Map();

// A slow download can keep going as long as the worker reports progress.
function watchWorker() {
  clearTimeout(timeout);
  if (pending.size) timeout = setTimeout(disconnect, 120000);
}

function disconnect() {
  clearTimeout(timeout);
  worker?.terminate();
  worker = null;
  for (const request of pending.values()) {
    request.reject(new Error("The engine stopped. Check your connection and try again."));
  }
  pending.clear();
}

export function request(path, body, onStatus) {
  if (!worker) {
    worker = new Worker(new URL("./worker.js", import.meta.url), {type: "module"});
    worker.onerror = disconnect;
    worker.onmessageerror = disconnect;
    worker.onmessage = ({data}) => {
      if (data.failed) return disconnect();
      if (!data.id) {
        watchWorker();
        return onStatus(data);
      }
      const request = pending.get(data.id);
      if (!request) return;
      pending.delete(data.id);
      watchWorker();
      if (data.payload.error) request.reject(new Error(data.payload.error));
      else request.resolve(data.payload);
    };
  }
  return new Promise((resolve, reject) => {
    const id = ++nextID;
    pending.set(id, {resolve, reject});
    watchWorker();
    worker.postMessage({id, path, body});
  });
}
