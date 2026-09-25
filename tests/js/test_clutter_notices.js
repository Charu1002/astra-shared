const assert = require('assert');
const ClutterNotices = require('../../static/js/clutter-notices.js');
const ClutterThresholds = require('../../static/js/clutter-thresholds.js');

function makeContainer() {
  return {
    innerHTML: '',
    style: { display: 'unchanged' },
  };
}

const envelope = {
  notices: [
    {
      code: 'clutter.data_unavailable',
      message: 'WorldCover <data> unavailable',
    },
  ],
};

const coverageContainer = makeContainer();
ClutterNotices.updateContainer(coverageContainer, envelope, 'coords');
assert.match(coverageContainer.innerHTML, /class="coords"/);
assert.match(coverageContainer.innerHTML, /role="status"/);
assert.match(coverageContainer.innerHTML, /data-clutter-notice-code="clutter\.data_unavailable"/);
assert.match(coverageContainer.innerHTML, /WorldCover &lt;data&gt; unavailable/);
assert.strictEqual(coverageContainer.style.display, '');

const pointContainer = makeContainer();
ClutterNotices.updateContainer(pointContainer, envelope, 'info');
assert.match(pointContainer.innerHTML, /class="info"/);

ClutterNotices.updateContainer(pointContainer, { notices: [] }, 'info');
assert.strictEqual(pointContainer.innerHTML, '');
assert.strictEqual(pointContainer.style.display, 'none');

assert.strictEqual(
  ClutterThresholds.noticeCodeForFrequency(
    9.5,
    { min_model_ghz: 0.5, interim_max_ghz: 10.0, max_model_ghz: 100.0 },
  ),
  'clutter.interim_sub10ghz',
);
assert.strictEqual(
  ClutterThresholds.noticeCodeForFrequency(
    9.5,
    { min_model_ghz: 0.5, interim_max_ghz: 9.0, max_model_ghz: 100.0 },
  ),
  null,
);

console.log('clutter notices and thresholds: ok');
