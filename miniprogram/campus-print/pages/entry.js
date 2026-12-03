function scanPoint(options) {
  const value = options && (options.device || options.scene);
  if (!value) return '';
  try {
    const decoded = decodeURIComponent(String(value));
    if (options.device) return decoded;
    const match = /^(?:device|d)=(.+)$/.exec(decoded);
    return match ? match[1] : decoded;
  } catch {
    return String(value);
  }
}

const printRoute = 'campus-print/pages/print/index';
let previousEntry = '';
let scanEvent = '';
let listeningOn;
// WeChat ordinary QR and mini-program code entries: camera, long press, album.
const scanScenes = new Set([1011, 1012, 1013, 1047, 1048, 1049]);

function printEntry(options) {
  if (!options || String(options.path || '').replace(/^\//, '') !== printRoute) return '';
  return scanPoint(options.query);
}

function currentEntry() {
  try {
    return typeof wx.getEnterOptionsSync === 'function' ? printEntry(wx.getEnterOptionsSync()) : '';
  } catch (error) {
    // The onLoad query still identifies the point if the foreground bridge is unavailable.
    return previousEntry;
  }
}

// A page explicitly opened by the host owns its onLoad options. Ignore an older
// launch source until WeChat reports a new print entry on return to foreground.
function markEntry() {
  previousEntry = currentEntry();
  scanEvent = '';
  if (typeof wx.onAppShow === 'function' && listeningOn !== wx) {
    try {
      wx.onAppShow(options => {
        scanEvent = options && scanScenes.has(options.scene) ? printEntry(options) : '';
      });
      listeningOn = wx;
    } catch (error) {
      // onShow also checks the latest entry without this optional listener.
    }
  }
}

function consumeScan() {
  if (scanEvent) {
    previousEntry = scanEvent;
    scanEvent = '';
    return previousEntry;
  }
  const id = currentEntry();
  if (id === previousEntry) return '';
  previousEntry = id;
  return id;
}

function openScannedPoint(id, fail) {
  wx.redirectTo({ url: '/' + printRoute + '?device=' + encodeURIComponent(id), fail });
}

module.exports = { scanPoint, markEntry, consumeScan, openScannedPoint };
