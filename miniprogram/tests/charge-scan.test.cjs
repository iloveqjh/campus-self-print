const assert = require('node:assert/strict');
const { test } = require('node:test');
const { parseEntry, parseScan } = require('../campus-ev/pages/charge/scan');

const route = 'campus-ev/pages/charge/index';
const invalid = { connectorId: null, invalid: true };
const noEntry = { connectorId: null, invalid: false };
const accepted = (connectorId) => ({ connectorId, invalid: false });

test('opening the page without a charging parameter is a normal entry', () => {
  for (const input of [undefined, null, {}, { from: 'campus' }]) {
    assert.deepEqual(parseEntry(input), noEntry);
  }
});

test('entry accepts the explicit connector and once-decoded scene formats', () => {
  assert.deepEqual(parseEntry({ connector: 'A-01' }), accepted('A-01'));
  assert.deepEqual(parseEntry({ connector: 'campus_2-A-001' }), accepted('campus_2-A-001'));
  assert.deepEqual(parseEntry({ scene: 'c%3DA-01' }), accepted('A-01'));
  assert.deepEqual(parseEntry({ scene: 'c=A-02' }), accepted('A-02'));
});

test('entry rejects ambiguous, malformed and external QR parameters', () => {
  const inputs = [
    { connector: 'A-01', scene: 'c=A-01' },
    { q: 'https://vendor.example/connector/A-01' },
    { connector: 'A-01', q: 'https://vendor.example/connector/A-01' },
    { connector: undefined },
    { connector: ['A-01'] },
    { connector: 'A-01\n' },
    { connector: ' A-01' },
    { connector: 'Ａ-01' },
    { connector: '-A-01' },
    { connector: 'A'.repeat(65) },
    { scene: 'c%253DA-01' },
    { scene: 'c%3D%A' },
    { scene: 'c%3DA-01%26x%3D1' },
    { scene: 'connector=A-01' },
    { scene: 'https://vendor.example/?c=A-01' },
  ];
  for (const input of inputs) assert.deepEqual(parseEntry(input), invalid, JSON.stringify(input));
});

test('scanning recognizes only the explicit local text format when no path is supplied', () => {
  assert.deepEqual(parseScan({ result: 'ev:A-01' }), accepted('A-01'));
  assert.deepEqual(parseScan({ path: '', result: 'ev:A-02' }), accepted('A-02'));
  assert.deepEqual(parseScan({ result: 'ev:a-001' }), accepted('a-001'));
  const inputs = [
    undefined,
    {},
    { result: 'A-01' },
    { result: 'ev:' },
    { result: 'EV:A-01' },
    { result: 'ev:A-01\r\n' },
    { result: 'ev:A-01;123' },
    { result: 'vendor:ev:A-01' },
    { result: 'https://vendor.example/?connector=A-01' },
    { result: `/${route}?connector=A-01` },
  ];
  for (const input of inputs) assert.deepEqual(parseScan(input), invalid, JSON.stringify(input));
});

test('scanning recognizes a single selector on the exact owned mini-program page', () => {
  assert.deepEqual(parseScan({ path: `${route}?connector=A-01` }), accepted('A-01'));
  assert.deepEqual(parseScan({ path: `/${route}?scene=c%3DA-02`, result: 'opaque-code' }), accepted('A-02'));
});

test('scanning rejects other paths, duplicate selectors and external URLs without raw fallback', () => {
  const paths = [
    `https://vendor.example/${route}?connector=A-01`,
    `//${route}?connector=A-01`,
    `/${route}/?connector=A-01`,
    `/prefix/${route}?connector=A-01`,
    `/campus-print/pages/print/index?connector=A-01`,
    `/${route}`,
    `/${route}?connector=A-01&connector=A-02`,
    `/${route}?connector=A-01&scene=c%3DA-02`,
    `/${route}?scene=c%3DA-01&extra=1`,
    `/${route}?connector=A-01#fragment`,
    `/${route}?scene=c%253DA-01`,
    `/${route}?other=A-01`,
    null,
  ];
  for (const path of paths) assert.deepEqual(parseScan({ path, result: 'ev:A-01' }), invalid, String(path));
});
