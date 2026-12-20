import { initialize, predict } from "./inference.js";

const pythonURL = "https://cdn.jsdelivr.net/pyodide/v314.0.8/full/";
const progress = (label) => postMessage({progress: label});

async function readFile(path) {
  const response = await fetch(path);
  if (!response.ok) throw new Error(`Could not load ${path}`);
  return new Uint8Array(await response.arrayBuffer());
}

async function loadBackend() {
  const {loadPyodide} = await import(pythonURL + "pyodide.mjs");
  const [py, chess, engine, serve] = await Promise.all([
    loadPyodide({indexURL: pythonURL}),
    readFile("./chess-2.0.0-py3-none-any.whl"),
    readFile("./engine.py"),
    readFile("./serve.py"),
  ]);
  py.unpackArchive(chess, "zip");
  py.FS.writeFile("engine.py", engine);
  py.FS.writeFile("serve.py", serve);
  py.registerJsModule("inference", {
    predict,
    report: (depth, nodes, ms) => postMessage({stats: {depth, nodes, ms}}),
  });
  return py.runPython(`
from serve import ChessApp, model
from inference import report
ChessApp(model, report).handle
  `.trim());
}

let handle;
async function request({id, path, body}) {
  try {
    handle ??= loadBackend();
    // PGN review needs the rules library but never downloads the network.
    const [dispatch] = await Promise.all([
      handle,
      path === "/api/new" ? initialize(progress) : null,
    ]);
    const payload = JSON.parse(await dispatch(path, JSON.stringify(body)));
    postMessage({id, payload});
  } catch (error) {
    console.error("Whisker worker", error);
    postMessage({id, failed: true});
  }
}

// One worker per tab. A resign or refresh cannot interrupt a board push/pop pair.
let queue = Promise.resolve();
self.onmessage = ({data}) => {
  queue = queue.then(() => request(data));
};
