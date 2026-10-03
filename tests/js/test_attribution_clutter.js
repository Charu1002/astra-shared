const assert = require('assert');
const fs = require('fs');
const vm = require('vm');
const path = require('path');

const source = fs.readFileSync(
  path.join(__dirname, '..', '..', 'static', 'js', 'attribution-modal.js'),
  'utf8',
);
const context = {
  window: {},
  document: { addEventListener() {} },
};
vm.runInNewContext(source, context);

const disabled = context.window.NetSimAttribution.buildCredits({
  clutterModel: 'disabled',
  showCesiumCredit: false,
});
assert.strictEqual(disabled.length, 0);

const enabled = context.window.NetSimAttribution.buildCredits({
  clutterModel: 'worldcover_p2108_p833',
  showCesiumCredit: false,
});
assert.deepStrictEqual(
  Array.from(enabled, (credit) => credit.heading),
  ['Land cover:', 'Built-up clutter model:', 'Vegetation clutter model:'],
);
assert.match(enabled[1].text, /P\.2108-1/);
assert.match(enabled[2].text, /P\.833-10/);

console.log('clutter attribution: ok');
