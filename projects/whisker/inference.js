// Loaded by the game worker only when the first game starts.
const runtime = "https://cdn.jsdelivr.net/npm/onnxruntime-web@1.31.1/dist/";
const modelURL = new URL("../../assets/models/whisker/whisker-v1.onnx", import.meta.url);
const modelSize = 18890781;
let ort, session, backend;

async function downloadWeights(progress) {
  const response = await fetch(modelURL);
  if (!response.ok) throw new Error("Model download failed");
  const weights = new Uint8Array(modelSize);
  const reader = response.body.getReader();
  let offset = 0, lastPercent = -1;
  while (true) {
    const {done, value} = await reader.read();
    if (done) break;
    if (offset + value.byteLength > modelSize) throw new Error("Unexpected model size");
    weights.set(value, offset);
    offset += value.byteLength;
    const percent = Math.floor(offset * 100 / modelSize);
    if (percent !== lastPercent) progress(`Model · ${percent}%`);
    lastPercent = percent;
  }
  if (offset !== modelSize) throw new Error("Incomplete model download");
  return weights;
}

async function start(weights, provider) {
  ort.env.wasm.numThreads = 1;
  ort.env.wasm.wasmPaths = runtime;
  // Preserve the original channel order throughout Whisker's residual blocks.
  const executionProvider = provider === "webgpu"
    ? { name: provider, preferredLayout: "NCHW" }
    : provider;
  const next = await ort.InferenceSession.create(weights, { executionProviders: [executionProvider] });
  // Compile kernels and test an inference before starting either player's clock.
  try {
    const [policy, value] = await evaluate(next, new Float32Array(18 * 64));
    // Reference outputs for this export on an all-zero input. Reject a broken
    // provider even if it returns plausible-looking moves without throwing.
    if (!(Math.abs(policy[3104] + 1.68733) < 0.005 && Math.abs(value - 0.0644414) < 0.001)) {
      throw new Error("Whisker model self-test failed");
    }
  } catch (error) {
    await next.release();
    throw error;
  }
  session = next;
  backend = provider === "webgpu" ? "WebGPU" : "CPU";
  postMessage({backend});
}

async function startCPU(weights) {
  ort = await import(runtime + "ort.wasm.bundle.min.mjs");
  await start(weights, "wasm");
}

async function startProvider(weights, progress) {
  const adapter = await navigator.gpu?.requestAdapter().catch(() => null);
  if (adapter && !adapter.info?.isFallbackAdapter) {
    try {
      progress("Starting WebGPU…");
      ort = await import(runtime + "ort.webgpu.bundle.min.mjs");
      ort.env.webgpu.adapter = adapter;
      await start(weights, "webgpu");
      return;
    } catch (error) {
      console.warn("WebGPU unavailable, switching to CPU.", error);
    }
  }
  progress("Starting CPU…");
  await startCPU(weights);
}

async function loadModel(startSession, progress) {
  // Storage may be disabled in private browsing. A fresh download still works.
  let cache;
  try {
    cache = await self.caches?.open("whisker-models");
    const cached = await cache?.match(modelURL);
    if (cached) {
      const bytes = await cached.arrayBuffer();
      if (bytes.byteLength === modelSize) {
        await startSession(new Uint8Array(bytes), progress);
        return;
      }
    }
  } catch (error) {
    console.warn("Could not use cached Whisker model.", error);
  }
  const weights = await downloadWeights(progress);
  await startSession(weights, progress);
  // Only store weights after the model has passed the reference check.
  await cache?.put(modelURL, new Response(weights)).catch(() => {});
}

export async function initialize(progress) {
  if (!session) await loadModel(startProvider, progress);
}

async function evaluate(active, data) {
  const board = new ort.Tensor("float32", data, [1, 18, 8, 8]);
  const { policy, value } = await active.run({board});
  return [policy.data, value.data[0]];
}

export async function predict(planes) {
  // Copy before awaiting so Python can release its view of the WASM heap.
  const buffer = planes.getBuffer("f32");
  const input = buffer.data.slice();
  buffer.release();
  try {
    return await evaluate(session, input);
  } catch (error) {
    if (backend !== "WebGPU") throw error;
    await session.release().catch(() => {});
    session = null;
    await loadModel(startCPU, () => {});
    return evaluate(session, input);
  }
}
