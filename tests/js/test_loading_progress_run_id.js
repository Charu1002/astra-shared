const fs = require('fs');
const vm = require('vm');
const source = fs.readFileSync('static/js/loading-progress.js', 'utf8');

function response(data) {
    return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(data) });
}

function redirectResponse() {
    return Promise.resolve({ ok: false, status: 302, type: 'basic', json: () => Promise.reject(new Error('redirect')) });
}

function opaqueRedirectResponse() {
    return Promise.resolve({ ok: false, status: 0, type: 'opaqueredirect' });
}

async function tick() {
    await new Promise(resolve => setImmediate(resolve));
    await new Promise(resolve => setImmediate(resolve));
}

function setup(fetchImpl) {
    const elements = {
        progress: { innerHTML: '', scrollTop: 0, scrollHeight: 0 },
        error: { textContent: '', style: {} },
        spinner: { style: {} },
    };
    const context = {
        fetch: fetchImpl,
        setTimeout: () => 0,
        console: { error() {} },
        URLSearchParams,
        window: { location: { href: '' } },
        document: { getElementById: id => elements[id] || null, createElement: () => ({}) },
    };
    vm.runInNewContext(`${source}\nthis.loading = LoadingProgress;`, context);
    return { loading: context.loading, context, elements };
}

async function testProgressFirstRecoversWithItsOwnId() {
    let resolvePrepare;
    const { loading, context } = setup(url => {
        if (url.includes('prepare=1')) return new Promise(resolve => { resolvePrepare = resolve; });
        return response({ messages: ['done'], complete: true, error: null, run_id: 'run-A' });
    });
    loading.init({
        targetUrl: '/view?run_id=run-A&x=1',
        progressEndpoint: '/view_progress?run_id=run-A',
        runId: 'run-A',
    });
    await tick();
    if (!context.window.location.href.includes('run_id=run-A')) throw new Error('progress-first lost run A id');
    resolvePrepare(response({ ready: true, run_id: 'run-A' }));
    await tick();
}

async function testPrepareFirstRedirectsWithItsOwnId() {
    const { loading, context } = setup(url => url.includes('prepare=1')
        ? response({ ready: true, run_id: 'run-B' })
        : response({ messages: [], complete: false, error: null }));
    loading.init({
        targetUrl: '/view?run_id=run-B&prepare=1&x=1',
        progressEndpoint: '/view_progress?run_id=run-B',
        runId: 'run-B',
    });
    await tick();
    if (context.window.location.href !== '/view?run_id=run-B&x=1&ready=1') {
        throw new Error('prepare-first ready URL did not strip prepare=1');
    }
}

async function testPrepareOpaqueRedirectDoesNotHangProgress() {
    const calls = [];
    const { loading, context, elements } = setup((url, options) => {
        calls.push({ url, options });
        if (url.includes('prepare=1')) return opaqueRedirectResponse();
        return response({ messages: [], complete: true, error: null, run_id: 'run-F' });
    });
    loading.init({
        targetUrl: '/footprint?run_id=run-F&prepare=1&x=1',
        progressEndpoint: '/footprint_progress?run_id=run-F',
        runId: 'run-F',
    });
    await tick();
    const prepareCall = calls.find(call => call.url.includes('prepare=1'));
    if (!prepareCall) throw new Error('prepare fetch was not called');
    if (!prepareCall.options || prepareCall.options.redirect !== 'manual') {
        throw new Error('prepare fetch did not use manual redirect handling');
    }
    if (!prepareCall.options.headers || prepareCall.options.headers['X-Astra-Loading-Prepare'] !== '1') {
        throw new Error('prepare fetch did not send the prepare header');
    }
    if (elements.error.textContent) throw new Error('opaqueredirect prepare response showed an error');
    if (context.window.location.href !== '/footprint?run_id=run-F&x=1&ready=1') {
        throw new Error('progress redirect kept prepare=1 in ready URL');
    }
}

async function testLostPrepareResponseRecoversFromProgressStatus() {
    const { loading, context } = setup(url => url.includes('prepare=1')
        ? new Promise(() => {})
        : response({ messages: [], complete: true, error: null, run_id: 'run-C' }));
    loading.init({
        targetUrl: '/view?run_id=run-C&x=1',
        progressEndpoint: '/view_progress?run_id=run-C',
        runId: 'run-C',
    });
    await tick();
    if (!context.window.location.href.includes('run_id=run-C')) throw new Error('lost prepare response did not recover');
}

async function testOtherTabCannotRedirectThisPreparation() {
    const { loading, context, elements } = setup(url => url.includes('prepare=1')
        ? response({ ready: true, run_id: 'run-other-tab' })
        : response({ messages: [], complete: false, error: null }));
    loading.init({
        targetUrl: '/view?run_id=run-D&x=1',
        progressEndpoint: '/view_progress?run_id=run-D',
        runId: 'run-D',
    });
    await tick();
    if (context.window.location.href) throw new Error('redirected to another tab run');
    if (!elements.error.textContent.includes('different run ID')) throw new Error('mismatch was not shown to the user');
}

async function testOtherTabProgressCannotRedirectThisPreparation() {
    const { loading, context, elements } = setup(url => url.includes('prepare=1')
        ? new Promise(() => {})
        : response({ messages: [], complete: true, error: null, run_id: 'run-other-tab' }));
    loading.init({
        targetUrl: '/view?run_id=run-E&x=1',
        progressEndpoint: '/view_progress?run_id=run-E',
        runId: 'run-E',
    });
    await tick();
    if (context.window.location.href) throw new Error('progress from another tab redirected this page');
    if (!elements.error.textContent.includes('matching run ID')) throw new Error('progress mismatch was not shown');
}

async function testPrepareReadyWithoutRunIdKeepsLegacyRedirect() {
    const { loading, context, elements } = setup(url => url.includes('prepare=1')
        ? response({ ready: true })
        : response({ messages: [], complete: false, error: null }));
    loading.init({
        targetUrl: '/globe?x=1',
        progressEndpoint: '/globe_progress',
        runId: '',
    });
    await tick();
    if (elements.error.textContent) throw new Error('legacy prepare-ready path showed a run-id error');
    if (context.window.location.href !== '/globe?x=1&ready=1') throw new Error('legacy prepare-ready path did not redirect');
}

async function testPrepareReadyWithoutPreallocatedRunIdAdoptsResponseRunId() {
    const { loading, context, elements } = setup(url => url.includes('prepare=1')
        ? response({ ready: true, run_id: 'coverage-run-1' })
        : response({ messages: [], complete: false, error: null }));
    loading.init({
        targetUrl: '/globe?x=1',
        progressEndpoint: '/globe_progress',
        runId: '',
    });
    await tick();
    if (elements.error.textContent) throw new Error('coverage prepare-ready path showed a run-id error');
    if (context.window.location.href !== '/globe?x=1&ready=1&run_id=coverage-run-1') {
        throw new Error('coverage prepare-ready path did not adopt response run_id');
    }
}

async function testProgressCompleteWithoutRunIdKeepsLegacyRedirect() {
    const { loading, context, elements } = setup(url => url.includes('prepare=1')
        ? new Promise(() => {})
        : response({ messages: [], complete: true, error: null }));
    loading.init({
        targetUrl: '/footprint?x=1',
        progressEndpoint: '/footprint_progress',
        runId: '',
    });
    await tick();
    if (elements.error.textContent) throw new Error('legacy progress-complete path showed a run-id error');
    if (context.window.location.href !== '/footprint?x=1&ready=1') throw new Error('legacy progress-complete path did not redirect');
}

async function testReadyRedirectDropsPrepareFlag() {
    const { loading, context, elements } = setup(url => url.includes('prepare=1')
        ? new Promise(() => {})
        : response({ messages: [], complete: true, error: null, run_id: 'footprint-run-1' }));
    loading.init({
        targetUrl: '/footprint?x=1&run_id=footprint-run-1&prepare=1',
        progressEndpoint: '/footprint_progress?run_id=footprint-run-1',
        runId: 'footprint-run-1',
    });
    await tick();
    if (elements.error.textContent) throw new Error('prepare cleanup path showed a run-id error');
    if (context.window.location.href !== '/footprint?x=1&run_id=footprint-run-1&ready=1') {
        throw new Error(`ready redirect kept prepare flag: ${context.window.location.href}`);
    }
}

async function testPrepareRedirectIsNotFollowedBeforeProgressCompletes() {
    const calls = [];
    const { loading, context, elements } = setup((url, options) => {
        calls.push({ url, options });
        if (url.includes('prepare=1')) return redirectResponse();
        return response({ messages: [], complete: true, error: null, run_id: 'footprint-run-2' });
    });
    loading.init({
        targetUrl: '/footprint?x=1&run_id=footprint-run-2&prepare=1',
        progressEndpoint: '/footprint_progress?run_id=footprint-run-2',
        runId: 'footprint-run-2',
    });
    await tick();
    if (elements.error.textContent) throw new Error('manual redirect prepare path showed an error');
    if (calls[0].options.redirect !== 'manual') throw new Error('prepare fetch did not disable redirect following');
    if (calls[0].options.headers['X-Astra-Loading-Prepare'] !== '1') {
        throw new Error('prepare fetch did not identify itself as a loading request');
    }
    if (context.window.location.href !== '/footprint?x=1&run_id=footprint-run-2&ready=1') {
        throw new Error(`progress redirect failed after prepare redirect: ${context.window.location.href}`);
    }
}

async function testProgressCompleteAdoptsRunIdBeforeRedirect() {
    const { loading, context } = setup(url => url.includes('prepare=1')
        ? new Promise(() => {})
        : response({ messages: [], complete: true, error: null, run_id: 'run-from-progress' }));
    loading.init({
        targetUrl: '/footprint?prepare=1&x=1',
        progressEndpoint: '/footprint_progress?run_id=run-from-progress',
        runId: '',
    });
    await tick();
    if (context.window.location.href !== '/footprint?x=1&ready=1&run_id=run-from-progress') {
        throw new Error('progress-complete path did not carry progress run_id into ready URL');
    }
}

async function testUrlBuildersPreserveFragmentsAndEncoding() {
    const { loading } = setup(() => response({ messages: [], complete: false, error: null }));
    loading.targetUrl = '/view?label=hello%20world&prepare=1#details';
    loading.completedRunId = 'run-fragment';

    if (loading.prepareUrl() !== '/view?label=hello%20world&prepare=1#details') {
        throw new Error('prepare URL did not preserve the fragment or percent encoding');
    }
    if (loading.readyUrl() !== '/view?label=hello%20world&ready=1&run_id=run-fragment#details') {
        throw new Error('ready URL did not preserve the fragment or percent encoding');
    }
}

async function testFailedPrepareShowsTypedErrorMessageAndCode() {
    const body = {
        error: 'earth_fixed_runtime_failed',
        errors: [{ code: 'coverage_propagation_failed', message: "Propagation omitted configured satellites: ['44741']" }],
    };
    const { loading, elements } = setup(url => url.includes('prepare=1')
        ? Promise.resolve({ ok: false, status: 500, type: 'basic', json: () => Promise.resolve(body) })
        : response({ messages: [], complete: false, error: null }));
    loading.init({ targetUrl: '/view?x=1', progressEndpoint: '/view_progress' });
    await tick();
    const shown = elements.error.textContent;
    if (!shown.includes('44741') || !shown.includes('coverage_propagation_failed')) {
        throw new Error('error line did not show errors[0].message and code: ' + shown);
    }
}

async function testFailedPrepareWithoutEnvelopeKeepsPlainError() {
    const { loading, elements } = setup(url => url.includes('prepare=1')
        ? Promise.resolve({ ok: false, status: 500, type: 'basic', json: () => Promise.resolve({ error: 'boom' }) })
        : response({ messages: [], complete: false, error: null }));
    loading.init({ targetUrl: '/view?x=1', progressEndpoint: '/view_progress' });
    await tick();
    if (elements.error.textContent !== 'boom') throw new Error('plain error changed: ' + elements.error.textContent);
}

(async () => {
    await testProgressFirstRecoversWithItsOwnId();
    await testPrepareFirstRedirectsWithItsOwnId();
    await testPrepareOpaqueRedirectDoesNotHangProgress();
    await testLostPrepareResponseRecoversFromProgressStatus();
    await testOtherTabCannotRedirectThisPreparation();
    await testOtherTabProgressCannotRedirectThisPreparation();
    await testPrepareReadyWithoutRunIdKeepsLegacyRedirect();
    await testPrepareReadyWithoutPreallocatedRunIdAdoptsResponseRunId();
    await testProgressCompleteWithoutRunIdKeepsLegacyRedirect();
    await testReadyRedirectDropsPrepareFlag();
    await testPrepareRedirectIsNotFollowedBeforeProgressCompletes();
    await testProgressCompleteAdoptsRunIdBeforeRedirect();
    await testUrlBuildersPreserveFragmentsAndEncoding();
    await testFailedPrepareShowsTypedErrorMessageAndCode();
    await testFailedPrepareWithoutEnvelopeKeepsPlainError();
    console.log('loading progress run-id checks passed');
})().catch(error => {
    console.error(error);
    process.exit(1);
});
