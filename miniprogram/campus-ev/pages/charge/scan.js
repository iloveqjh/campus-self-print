const chargeRoute = 'campus-ev/pages/charge/index';
const has = (object, key) => Object.prototype.hasOwnProperty.call(object, key);

function invalid() {
  return { connectorId: null, invalid: true };
}

function parseConnector(value) {
  if (typeof value !== 'string' || value.length > 64 || !/^[A-Za-z0-9]/.test(value) || /[^A-Za-z0-9_-]/.test(value)) {
    return invalid();
  }
  return { connectorId: value, invalid: false };
}

function parseScene(value) {
  if (typeof value !== 'string') return invalid();
  let scene;
  try {
    scene = decodeURIComponent(value);
  } catch {
    return invalid();
  }
  return scene.startsWith('c=') ? parseConnector(scene.slice(2)) : invalid();
}

function parseEntry(options) {
  if (options == null) return { connectorId: null, invalid: false };
  if (typeof options !== 'object' || Array.isArray(options)) return invalid();

  const connector = has(options, 'connector');
  const scene = has(options, 'scene');
  if (has(options, 'q') || (connector && scene)) return invalid();
  if (connector) return parseConnector(options.connector);
  if (scene) return parseScene(options.scene);
  return { connectorId: null, invalid: false };
}

function parseScanPath(path) {
  if (typeof path !== 'string') return invalid();
  const separator = path.indexOf('?');
  if (separator < 0) return invalid();
  const route = path.slice(0, separator);
  if (route !== chargeRoute && route !== `/${chargeRoute}`) return invalid();

  const query = path.slice(separator + 1);
  if (query.startsWith('connector=')) return parseConnector(query.slice('connector='.length));
  if (query.startsWith('scene=')) return parseScene(query.slice('scene='.length));
  return invalid();
}

function parseScan(response) {
  if (!response || typeof response !== 'object' || Array.isArray(response)) return invalid();
  const { path, result } = response;
  // Treat a supplied mini-program route as authoritative. Never fall back from a different route.
  if (path !== undefined && path !== '') return parseScanPath(path);
  if (typeof result !== 'string' || !result.startsWith('ev:')) return invalid();
  return parseConnector(result.slice(3));
}

function parsePreviewScan(response, exampleCode) {
  if (!response || response.result !== exampleCode || (response.path !== undefined && response.path !== '')) return invalid();
  return parseScan(response);
}

module.exports = { parseEntry, parseScan, parsePreviewScan };
