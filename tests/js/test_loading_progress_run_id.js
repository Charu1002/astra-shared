const fs = require('fs');
const vm = require('vm');
const source = fs.readFileSync('static/js/loading-progress.js', 'utf8');

function response(data) {
    return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(data) });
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
        targetUrl: '/view?run_id=run-B&x=1',
        progressEndpoint: '/view_progress?run_id=run-B',
        runId: 'run-B',
    });
    await tick();
    if (!context.window.location.href.includes('run_id=run-B')) throw new Error('prepare-first lost run B id');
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

(async () => {
    await testProgressFirstRecoversWithItsOwnId();
    await testPrepareFirstRedirectsWithItsOwnId();
    await testLostPrepareResponseRecoversFromProgressStatus();
    await testOtherTabCannotRedirectThisPreparation();
    await testOtherTabProgressCannotRedirectThisPreparation();
    await testPrepareReadyWithoutRunIdKeepsLegacyRedirect();
    await testPrepareReadyWithoutPreallocatedRunIdAdoptsResponseRunId();
    await testProgressCompleteWithoutRunIdKeepsLegacyRedirect();
    console.log('loading progress run-id checks passed');
})().catch(error => {
    console.error(error);
    process.exit(1);
});
