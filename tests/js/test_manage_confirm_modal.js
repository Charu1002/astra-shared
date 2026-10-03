/**
 * Confirmation callbacks must execute after the modal clears its pending state.
 * Run: node tests/js/test_manage_confirm_modal.js
 */
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const source = fs.readFileSync(
  path.resolve(__dirname, '../../manage/static/manage/manage.js'),
  'utf8',
);

function extractFunction(name) {
  const start = source.indexOf(`function ${name}(`);
  if (start === -1) throw new Error(`Could not locate ${name}`);

  const bodyStart = source.indexOf('{', start);
  let depth = 0;
  for (let index = bodyStart; index < source.length; index++) {
    if (source[index] === '{') depth++;
    if (source[index] === '}' && --depth === 0) return source.slice(start, index + 1);
  }
  throw new Error(`Could not extract ${name}`);
}

const visible = new Set();
const elements = new Map([
  ['modal-overlay', { classList: { add: value => visible.add(value), remove: value => visible.delete(value) } }],
  ['modal-title', {}],
  ['modal-body', {}],
  ['btn-modal-confirm', {}],
]);
const sandbox = { el: id => elements.get(id) };
const setup = [
  'let _confirmCallback = null;',
  extractFunction('openConfirmModal'),
  extractFunction('closeModal'),
  extractFunction('confirmOk'),
].join('\n');
vm.runInNewContext(setup, sandbox);

let callbackCalls = 0;
sandbox.openConfirmModal('Confirm action', 'body', 'Yes', () => { callbackCalls++; });
sandbox.confirmOk();

const passed = callbackCalls === 1 && !visible.has('visible');
console.log(`  ${passed ? 'PASS' : 'FAIL'}  confirmed action runs once after the modal closes`);
process.exit(passed ? 0 : 1);
