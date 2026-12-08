import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const app = readFileSync(new URL('../ui/static/app.js', import.meta.url), 'utf8');
const html = readFileSync(new URL('../ui/static/index.html', import.meta.url), 'utf8');
class Element {
  constructor() { this.children = []; this.listeners = {}; this.style = { setProperty() {} }; this.dataset = {};
    this.textContent = ''; this.value = ''; this.classes = new Set(); this.attributes = {}; }
  get classList() { return { contains: name => this.classes.has(name), add: name => this.classes.add(name), remove: name => this.classes.delete(name),
    toggle: (name, on) => { if (on) this.classes.add(name); else this.classes.delete(name); } }; }
  get innerHTML() { return this.markup || ''; }
  set innerHTML(value) { this.markup = value; this.children = []; }
  appendChild(child) { this.children.push(child); }
  replaceChildren() { this.children = []; this.markup = ""; }
  addEventListener(name, fn) { this.listeners[name] = fn; }
  setAttribute(name, value) { this.attributes[name] = value; }
  querySelector() { return this.label || null; }
  querySelectorAll() { return []; }
}
function dashboard() {
  // Resolve only IDs actually shipped in the HTML, so absent controls cannot pass.
  const elements = new Map([...html.matchAll(/id="([^"]+)"/g)].map(match => [match[1], new Element()]));
  for (const match of html.matchAll(/<input[^>]*id="([^"]+)"[^>]*value="([^"]*)"/g)) {
    elements.get(match[1]).defaultValue = match[2];
    elements.get(match[1]).value = match[2];
  }
  const get = id => elements.get(id) || null;
  const sent = [];
  const context = vm.createContext({ document: { getElementById: get,
    createElement: () => new Element(), querySelectorAll: () => [] }, window: {}, console,
    currentCore: 'pru0', multiCoreMode: false, mcLastSourceKey: {},
    asmSource: get('asm-source'), sourceList: get('source-list'), btnLoad: get('btn-load'),
    coreSelect: get('core-select'), devicePanelCore: 'pru0', _lastSourceKey: '',
    availableCores:['pru0','pru1'], coreSelection:{used:['pru0'],shown:['pru0'],focus:'pru0'}, coreStates:{},
    persistCoreSelection() {}, renderCorePanes() {}, paintCoreState() {}, updateCoresControl() {}, mcFreshRegs:()=>Array(32).fill('0x00000000'),
    clientBreakpoints: new Set(), signalGraph: { recording: false, windowSize: 128, buf: [], head: 0, fill: 0 },
    stopRun() {}, stopSim() {}, clearErrors() {}, renderTabs() {},
    renderBpBar() {}, initSpadState() {}, syncDeviceCoreSelect() {}, updateCtableForCore() {},
    highlightAsm: text => text, escapeHtml: text => text,
    sendAction: action => sent.push(action),
  });
  const run = code => vm.runInContext(code, context);
  const section = (start, end) => run(app.slice(app.indexOf(start), app.indexOf(end, app.indexOf(start))));
  const loadFunction = name => {
    const start = app.indexOf(`function ${name}(`);
    const open = app.indexOf('{', start); let depth = 1, end = open + 1;
    while (depth) { if (app[end] === '{') depth++; if (app[end] === '}') depth--; end++; }
    run(app.slice(start, end));
  };
  run(readFileSync(new URL('../ui/static/cores.js', import.meta.url), 'utf8'));
  section('// ---- Editor tab state', '// ---- Signal graph state');
  for (const name of ['saveEditorDraft', 'selectEditorCore', 'syncEditorCoreSelect']) loadFunction(name);
  return { get, sent, context, run, section, loadFunction };
}

test('#53: reloading unchanged assembly restores the source listing every time', async () => {
  const d = dashboard();
  d.loadFunction('updateSource');
  d.section('btnLoad.addEventListener', '// ---- Signal graph controls');
  d.context.asmSource.value = 'ldi r0, 1\nhalt';
  const instructions = [{ addr: 0, text: 'ldi r0, 1' }, { addr: 1, text: 'halt' }];
  for (let load = 0; load < 3; load++) {
    await d.get('btn-load').listeners.click();
    assert.equal(d.sent.at(-1).action, 'load');
    d.context.updateSource(instructions, 0, {});
    assert.equal(d.get('source-list').children.length, 2);
  }
});

test('#53: switching cores with identical assembly keeps the source visible', () => {
  const d = dashboard();
  d.loadFunction('updateSource');
  d.run(readFileSync(new URL('../ui/static/cores.js', import.meta.url), 'utf8'));
  d.loadFunction('syncGpioLoopback');
  d.loadFunction('applyCoreSelection');
  const instructions = [{ addr: 0, text: 'halt' }];
  d.context.updateSource(instructions, 0, {});
  d.context.applyCoreSelection({used:['pru1'],shown:['pru1'],focus:'pru1'});
  d.context.updateSource(instructions, 0, {});
  assert.equal(d.get('source-list').children.length, 1);
});

test('#55: UART Record and Signal Graph REC control the same capture state', () => {
  const d = dashboard();
  d.run(readFileSync(new URL('../ui/static/chrome.js', import.meta.url), 'utf8'));
  d.section('function graphSetRecording', 'document.getElementById("graph-clear-btn")');
  d.section('// ---- UART decoder controls', '/* ───────────── UART RX Inject');
  for (const name of ['graphPushSample', 'graphGetSamples', 'graphHandleCapture', 'decodeUARTBits', 'decodeUART']) d.loadFunction(name);
  const uart = d.get('uart-record-btn');
  assert.ok(uart, 'Record must be available next to UART Decode');
  uart.listeners.click();
  assert.equal(d.context.signalGraph.recording, true);
  assert.equal(d.get('graph-rec-btn').classes.has('rec-on'), true);
  assert.equal(uart.attributes['aria-pressed'], 'true');
  // Idle, START, 0x55 LSB first, STOP: four samples per bit.
  const bits = [1, 0, 1, 0, 1, 0, 1, 0, 1, 0, 1, 1].flatMap(bit => [bit, bit, bit, bit]);
  d.context.graphHandleCapture({ mode: 'gpio', core: 'pru0',
    samples: bits.map((bit, step) => [step, bit, 0, 0, 0, 0]) });
  assert.deepEqual(Array.from(d.context.decodeUART(d.context.graphGetSamples()).bytes), [85]);
  d.get('graph-rec-btn').listeners.click();
  assert.equal(d.context.signalGraph.recording, false);
  assert.equal(uart.attributes['aria-pressed'], 'false');
  uart.listeners.click();
  // A full single-shot peripheral capture automatically releases both buttons.
  Object.assign(d.context.signalGraph, { windowSize: 2, buf: [], head: 0, fill: 0 });
  d.context.graphHandleCapture({ mode: 'perif', core: 'pru0', samples: [
    [0, 0, 0, 0, 0, 0], [1, 0, 0, 1, 1, 1], [2, 0, 0, 0, 1, 0],
  ] });
  assert.equal(uart.attributes['aria-pressed'], 'false');
});

test('#56: UART Reset inputs restores the form and clears feedback without a server restart', () => {
  const d = dashboard();
  d.section('/* ───────────── UART RX Inject', '// ---- GP Mux mode selector');
  const reset = d.get('uart-inj-reset-btn');
  assert.ok(reset, 'the injection form must have a local reset control');
  d.get('uart-inj-mode-ascii').listeners.click();
  d.get('uart-inj-payload').value = 'bad draft';
  d.get('uart-inj-baud').value = 'invalid';
  d.get('uart-inj-frames').value = '99';
  d.get('uart-inj-pin').value = '3';
  d.get('uart-inj-btn').listeners.click();
  assert.notEqual(d.get('uart-inj-status').textContent, '');
  reset.listeners.click();
  assert.equal(d.get('uart-inj-status').textContent, '');
  assert.equal(d.get('uart-inj-status').style.display, 'none');
  assert.equal(d.get('uart-inj-baud').value, '4.00');
  assert.equal(d.get('uart-inj-frames').value, '1');
  assert.equal(d.get('uart-inj-pin').value, '0');
  assert.equal(d.get('uart-inj-mode-hex').classes.has('active'), true);
  assert.equal(d.get('uart-inj-byte-count').style.display, 'none');
  assert.deepEqual(Array.from(d.context.window._uartInjectGetBytes()), [72,101,108,108,111,87,111,114,108,100,33]);
  assert.equal(d.sent.length, 0, 'resetting a form must not reset or modify running firmware');
  // Reset also clears the success/arming feedback after a valid injection.
  d.get('uart-inj-btn').listeners.click();
  assert.equal(d.sent.at(-1).action, 'uart_inject');
  reset.listeners.click();
  assert.equal(d.get('uart-inj-status').textContent, '');
});

test('#66: focusing another core keeps breakpoints pending until fresh state arrives and guards toggles', () => {
  const d = dashboard();
  const docListeners = {};
  d.context.document.addEventListener = (name, fn) => { docListeners[name] = fn; };
  Object.assign(d.context, {
    cntCycles: d.get('cnt-cycles'),
    cntStalls: d.get('cnt-stalls'),
    cntInstrs: d.get('cnt-instrs'),
    cntIpc: d.get('cnt-ipc'),
    cntPc: d.get('cnt-pc'),
    pendingBreakpointCore: null,
    mcBreakpoints: { pru0: new Set(), pru1: new Set() },
    helpModal: { style: { display: 'none' } },
    closeHelp() {}, openHelp() {}, requestSelectedStep() {}, executionCores: () => ['pru1'],
    updateRegisters() {}, syncSpadBanks() {}, updateSpad() {},
    updateSDPanel() {}, updatePerifPanel() {}, updateI2CPanel() {},
    updateDevicePanel() {}, updatePins() {}, updateMCRegisters() {},
    updateMCSource() {}, graphSample() {}, drawGraph() {}, memAutoOnStateChange() {},
  });
  d.context.sourceList.querySelectorAll = sel =>
    sel.includes('src-line-')
      ? d.context.sourceList.children.filter(child => String(child.id || '').startsWith('src-line-'))
      : [];
  d.context.sourceList.querySelector = sel =>
    sel === 'li.current-pc' ? d.context.sourceList.children.find(child => child.id === 'src-line-0') || null : null;
  for (const name of [
    'syncGpioLoopback', 'renderBpBar', '_parseBpAddr', 'wireBpBar', 'updateSource',
    'updateUI', 'paintCoreState', 'updateCoreState', 'applyCoreSelection',
  ]) d.loadFunction(name);
  d.section('// Breakpoint toggle via double-click', '// ---- UART decoder controls');
  d.context.wireBpBar('', () => d.context.currentCore);

  const pru1State = {
    core: 'pru1',
    cycles: 5, stall_cycles: 0, instruction_count: 2, ipc: 0.4, pc: 0,
    carry: false, registers: Array(32).fill('0x00000000'), spad: {}, io: {}, labels: {},
    instructions: [{ addr: 0, text: 'nop' }, { addr: 1, text: 'halt' }],
    breakpoints: [1],
  };
  d.context.coreStates.pru1 = pru1State;
  d.context.clientBreakpoints = new Set([0]);

  d.context.applyCoreSelection({ used: ['pru0', 'pru1'], shown: ['pru0', 'pru1'], focus: 'pru1' });

  // Cached repaint must not restore stale destination breakpoints before fresh state arrives.
  assert.deepEqual([...d.context.clientBreakpoints], []);
  const chipList = d.get('bp-chip-list');
  assert.equal(chipList.children.length, 1);
  assert.equal(chipList.children[0].className, 'bp-empty');
  assert.equal(chipList.children[0].textContent, 'loading…');
  assert.equal(
    d.context.sourceList.children.some(child => child.classes.has('has-bp')),
    false,
    'cached repaint must not mark stale breakpoints in source view',
  );
  assert.ok(d.sent.some(msg => msg.action === 'get_state' && msg.core === 'pru1'));

  // Re-selecting the same focused core before fresh state arrives still suppresses cached breakpoints.
  d.context.applyCoreSelection({ used: ['pru0', 'pru1'], shown: ['pru0', 'pru1'], focus: 'pru1' });
  assert.deepEqual([...d.context.clientBreakpoints], []);
  assert.equal(chipList.children[0].textContent, 'loading…');
  assert.equal(d.context.sourceList.children.some(child => child.classes.has('has-bp')), false);

  // Double-click, Space, and Set must not send toggle_breakpoint while breakpoints are pending.
  d.sent.length = 0;
  const line1 = d.context.sourceList.children.find(child => child.id === 'src-line-1');
  d.context.sourceList.listeners.dblclick({ target: { closest: () => line1 } });
  docListeners.keydown({ key: ' ', target: { tagName: 'DIV', isContentEditable: false }, preventDefault() {} });
  d.get('bp-addr-input').value = '1';
  d.get('bp-add-btn').listeners.click();
  assert.equal(d.sent.length, 0, 'pending focused breakpoints must block toggle actions');

  // A fresh view_only get_state reply from the server restores authoritative breakpoints and re-enables toggles.
  d.context.updateCoreState({ ...pru1State, breakpoints: [1], view_only: true });
  assert.deepEqual([...d.context.clientBreakpoints], [1]);
  assert.equal(chipList.children.length, 1);
  assert.equal(chipList.children[0].className, 'bp-chip');
  assert.equal(line1.classes.has('has-bp'), true);

  d.sent.length = 0;
  d.context.sourceList.listeners.dblclick({ target: { closest: () => line1 } });
  assert.deepEqual(d.sent.map(msg => ({ ...msg })), [{ action: 'toggle_breakpoint', core: 'pru1', addr: 1 }]);

  // Clicking the chip remove button sends idempotent remove_breakpoint (never toggle_breakpoint).
  const removeBtn = chipList.children[0].children[1];
  d.sent.length = 0;
  removeBtn.listeners.click();
  removeBtn.listeners.click();
  assert.deepEqual(
    d.sent.map(msg => ({ ...msg })),
    [
      { action: 'remove_breakpoint', core: 'pru1', addr: 1 },
      { action: 'remove_breakpoint', core: 'pru1', addr: 1 },
    ],
  );

  // Fresh state after a program load clears breakpoints in the bar and source markers.
  d.context.updateCoreState({ ...pru1State, breakpoints: [], view_only: false });
  assert.deepEqual([...d.context.clientBreakpoints], []);
  assert.equal(chipList.children[0].className, 'bp-empty');
  assert.equal(chipList.children[0].textContent, 'none');
  assert.equal(line1.classes.has('has-bp'), false);
});

test('#66: offline ELF load preserves current source, breakpoints, and cached state', () => {
  const d = dashboard();
  const sentRaw = [];
  const errors = [];
  let wsOpen = false;
  let readerInstance = null;
  class FakeFileReader {
    constructor() { readerInstance = this; }
    readAsArrayBuffer() { this.onload({ target: { result: new Uint8Array([0x7f, 0x45, 0x4c, 0x46]).buffer } }); }
  }
  Object.assign(d.context, {
    fileInput: d.get('file-input'),
    mcBreakpoints: { pru0: new Set([3]), pru1: new Set() },
    pendingBreakpointCore: null,
    WebSocket: { OPEN: 1 },
    ws: { get readyState() { return wsOpen ? 1 : 3; }, send(payload) { sentRaw.push(JSON.parse(payload)); } },
    FileReader: FakeFileReader,
    Uint8Array,
    btoa: str => Buffer.from(str, 'binary').toString('base64'),
    showErrors: errs => errors.push(...errs),
  });
  d.loadFunction('sendAction');
  d.section('fileInput.addEventListener("change"', '// ---- Open Project');

  d.context.sourceList.innerHTML = '<li>existing</li>';
  d.context.clientBreakpoints = new Set([2]);
  d.context.coreStates.pru0 = { core: 'pru0', breakpoints: [2] };

  // Closed socket: load_elf is not sent, error is shown, and current state/UI stay intact.
  d.get('file-input').listeners.change({ target: { files: [{ name: 'prog.out' }] } });
  assert.ok(readerInstance);
  assert.equal(sentRaw.length, 0);
  assert.equal(errors.length, 1);
  assert.equal(d.context.sourceList.innerHTML, '<li>existing</li>');
  assert.deepEqual([...d.context.clientBreakpoints], [2]);
  assert.ok(d.context.coreStates.pru0);

  // Open socket: load_elf is sent and local caches/views are invalidated.
  wsOpen = true;
  d.get('file-input').listeners.change({ target: { files: [{ name: 'prog.out' }] } });
  assert.equal(sentRaw.length, 1);
  assert.equal(sentRaw[0].action, 'load_elf');
  assert.equal(d.context.sourceList.innerHTML, '');
  assert.deepEqual([...d.context.clientBreakpoints], []);
  assert.equal(d.context.pendingBreakpointCore, 'pru0');
  assert.equal(d.context.coreStates.pru0, undefined);
});
