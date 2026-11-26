// Drives project-manager.js's save flow in a sandbox: a save stores a run's
// results with the settings that run was started with, asks when the form
// has changed since, and warns before an overwrite deletes saved results.
'use strict';

const assert = require('assert');
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const source = fs.readFileSync(path.join(__dirname, '..', '..', 'static', 'js', 'project-manager.js'), 'utf8');

function element() {
    const target = {
        classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } },
        style: {}, value: '', disabled: false, textContent: '', dataset: {},
        addEventListener() {}, removeEventListener() {}, appendChild() {}, setAttribute() {},
        removeAttribute() {}, focus() {}, querySelector() { return element(); }, querySelectorAll() { return []; },
    };
    return new Proxy(target, {
        get(t, key) { return key in t ? t[key] : () => element(); },
        set(t, key, value) { t[key] = value; return true; },
    });
}

const requests = [];
let responses = [];
const confirms = [];
let answers = [];

const context = {
    console: { log() {}, warn() {}, error() {} },
    setTimeout, clearTimeout, setInterval: () => 0, clearInterval() {},
    document: {
        getElementById: () => element(), querySelector: () => element(), querySelectorAll: () => [],
        addEventListener() {}, createElement: () => element(), body: element(),
    },
    Event: class { constructor(type) { this.type = type; } },
    CustomEvent: class { constructor(type) { this.type = type; } },
    URLSearchParams, URL,
    location: { search: '', href: 'http://localhost/' },
    history: { replaceState() {} },
    localStorage: { getItem() { return null; }, setItem() {} },
    fetch(url, options) {
        requests.push({ url, body: options && options.body ? JSON.parse(options.body) : null });
        const reply = responses.shift() || { status: 200, data: { started: true } };
        return Promise.resolve({ status: reply.status, ok: reply.status < 400, json: () => Promise.resolve(reply.data) });
    },
};
context.window = context;
context.addEventListener = () => {};
context.removeEventListener = () => {};
vm.createContext(context);
vm.runInContext(source, context);

let form = {};
context.__form = () => JSON.parse(JSON.stringify(form));
context.__confirm = (title, message) => {
    confirms.push({ title, message });
    return Promise.resolve(answers.length ? answers.shift() : true);
};
vm.runInContext(
    'collectFormData = () => globalThis.__form(); showConfirm = globalThis.__confirm;'
    + ' pollSaveProgress = () => {}; showSaveOverlay = () => {}; hideSaveOverlay = () => {};'
    + ' showProjectMessage = () => {}; handleSaveError = () => {};',
    context,
);

const settle = () => new Promise(resolve => setTimeout(resolve, 15));
async function save(name) {
    vm.runInContext('isSaving = false', context);
    context.__name = name;
    vm.runInContext('saveProject(globalThis.__name)', context);
    for (let i = 0; i < 6; i += 1) await settle();
}
function reset() {
    requests.length = 0;
    confirms.length = 0;
    responses = [];
    answers = [];
}
function settings(eirp, extra = {}) {
    return { analysis: { mode: 'point' }, rf: { eirp_dbw: eirp }, constellation: { mode: 'live', live: { source: 'category' } }, ...extra };
}

(async () => {
    // 1. A run started with settings A, then the form edited to B: the user is
    //    asked, and choosing the run's settings saves A with the run's id.
    form = settings(40);
    const tokenA = context.rememberRunConfig(context.collectFormData());
    context.storeCurrentRunId('runA', tokenA);
    form = settings(55);
    reset();
    answers = [true];
    await save('P1');
    assert.strictEqual(confirms.length, 1);
    assert.strictEqual(confirms[0].title, 'Settings Changed Since This Run');
    assert.strictEqual(requests.length, 1);
    assert.strictEqual(requests[0].body.rf.eirp_dbw, 40);
    assert.strictEqual(requests[0].body.run_id, 'runA');
    assert.strictEqual(requests[0].body.name, 'P1');

    // 2. Declining the run's settings offers the current settings without
    //    results: a configuration-only save of B, naming no run.
    reset();
    answers = [false, true];
    await save('P2');
    assert.deepStrictEqual(confirms.map(c => c.title), ['Settings Changed Since This Run', 'Save Without Results']);
    assert.strictEqual(requests.length, 1);
    assert.strictEqual(requests[0].body.rf.eirp_dbw, 55);
    assert.strictEqual(requests[0].body.config_only, true);
    assert.ok(!('run_id' in requests[0].body));

    // 3. Declining both sends nothing.
    reset();
    answers = [false, false];
    await save('P3');
    assert.strictEqual(requests.length, 0);

    // 4. An unchanged form saves without asking. The live TLEs captured while
    //    the run played are not a changed setting, and are saved with it.
    form = settings(40);
    form.constellation.live.saved_tles = { satellites: ['TLE'] };
    reset();
    await save('P4');
    assert.strictEqual(confirms.length, 0);
    assert.strictEqual(requests[0].body.run_id, 'runA');
    assert.deepStrictEqual(requests[0].body.constellation.live.saved_tles, { satellites: ['TLE'] });

    // 5. A slower viewer of an earlier run reporting late does not replace the
    //    run this page started last.
    form = settings(60);
    const tokenB = context.rememberRunConfig(context.collectFormData());
    assert.strictEqual(context.currentProjectRunId, null);
    context.storeCurrentRunId('runB', tokenB);
    context.storeCurrentRunId('runA', tokenA);
    assert.strictEqual(context.currentProjectRunId, 'runB');
    reset();
    await save('P5');
    assert.strictEqual(requests[0].body.run_id, 'runB');
    assert.strictEqual(requests[0].body.rf.eirp_dbw, 60);

    // 6. A viewer without a token (not started by this page) is saved as
    //    before, with the form's settings and no question.
    context.rememberRunConfig(context.collectFormData());
    vm.runInContext('latestRunToken = null', context);
    context.storeCurrentRunId('runC');
    form = settings(70);
    reset();
    await save('P6');
    assert.strictEqual(confirms.length, 0);
    assert.strictEqual(requests[0].body.run_id, 'runC');
    assert.strictEqual(requests[0].body.rf.eirp_dbw, 70);

    // 7. Overwriting a project that has results with a save that has none
    //    warns that they will be deleted; with the run's results it does not.
    vm.runInContext('window.currentProjectRunId = null; window.currentProjectRunConfig = null;', context);
    reset();
    responses = [{ status: 409, data: { error: 'duplicate', existing: { has_results: true } } }];
    await save('P7');
    assert.ok(confirms[0].message.includes("saved results will be deleted"), confirms[0].message);
    assert.strictEqual(requests[1].body.overwrite, true);

    context.storeCurrentRunId('runD');
    reset();
    responses = [{ status: 409, data: { error: 'duplicate', existing: { has_results: true } } }];
    await save('P8');
    assert.ok(!confirms[0].message.includes('will be deleted'), confirms[0].message);

    reset();
    responses = [{ status: 409, data: { error: 'duplicate', existing: { has_results: false } } }];
    vm.runInContext('window.currentProjectRunId = null;', context);
    await save('P9');
    assert.ok(!confirms[0].message.includes('will be deleted'), confirms[0].message);

    // 8. An overwrite whose run is then refused: the configuration-only retry
    //    warns that the existing project's results will be deleted.
    context.storeCurrentRunId('runE');
    reset();
    responses = [
        { status: 409, data: { error: 'duplicate', existing: { has_results: true } } },
        { status: 404, data: { error: 'gone', code: 'save_run_unavailable' } },
    ];
    await save('P10');
    assert.strictEqual(confirms[1].title, 'Save Without Results');
    assert.ok(confirms[1].message.includes('saved results will be deleted'), confirms[1].message);
    assert.strictEqual(requests[2].body.config_only, true);
    assert.strictEqual(requests[2].body.overwrite, true);

    // 9. The settings a run starts with are also sent to the server under the
    //    run's token, so a save does not depend on this page still holding them.
    reset();
    form = settings(80);
    const tokenF = context.rememberRunConfig(context.collectFormData());
    await settle();
    assert.strictEqual(requests.length, 1);
    assert.strictEqual(requests[0].url, '/remember_run_settings');
    assert.strictEqual(requests[0].body.run_token, tokenF);
    assert.strictEqual(requests[0].body.settings.rf.eirp_dbw, 80);

    // 10. The viewer is opened only once that POST has reached the server (or
    //     failed), so the run is reserved after its token is known; a server
    //     that never answers delays it by the bounded wait, not forever.
    const realFetch = context.fetch;
    let answer;
    context.fetch = () => new Promise(resolve => { answer = resolve; });
    const tokenG = context.rememberRunConfig(context.collectFormData());
    let recorded = false;
    context.whenRunSettingsRecorded(tokenG).then(() => { recorded = true; });
    await settle();
    assert.strictEqual(recorded, false);
    answer({ status: 200, json: () => Promise.resolve({}) });
    await settle();
    assert.strictEqual(recorded, true);

    context.fetch = () => new Promise(() => {});
    const tokenH = context.rememberRunConfig(context.collectFormData());
    let timedOut = false;
    context.whenRunSettingsRecorded(tokenH, 20).then(() => { timedOut = true; });
    await settle();
    assert.strictEqual(timedOut, false);
    await new Promise(resolve => setTimeout(resolve, 30));
    assert.strictEqual(timedOut, true);

    context.fetch = () => Promise.reject(new Error('offline'));
    const tokenI = context.rememberRunConfig(context.collectFormData());
    await context.whenRunSettingsRecorded(tokenI);  // a failed POST does not reject
    await context.whenRunSettingsRecorded('unknown-token');
    context.fetch = realFetch;

    // 11. New Project forgets the run opened before it: saving the new project
    //     under another name, without running, writes only its own settings,
    //     with no question and no run id.
    form = settings(40);
    const tokenJ = context.rememberRunConfig(context.collectFormData());
    context.storeCurrentRunId('runJ', tokenJ);
    assert.strictEqual(context.currentProjectRunId, 'runJ');
    vm.runInContext('isSaving = false', context);  // an earlier save in this script left it set
    vm.runInContext('newProject(true)', context);
    await settle();
    assert.strictEqual(context.currentProjectRunId, null);
    assert.strictEqual(context.currentProjectRunConfig, null);
    form = settings(55);
    reset();
    await save('NewProject1');
    assert.strictEqual(confirms.length, 0);
    assert.strictEqual(requests.length, 1);
    assert.strictEqual(requests[0].body.rf.eirp_dbw, 55);
    assert.ok(!('run_id' in requests[0].body));
    assert.ok(!('config_only' in requests[0].body));

    // 12. A viewer of the old run that is still open (or reloaded) reports its
    //     id after New Project: it does not bind that run to the new project.
    context.storeCurrentRunId('runJ', tokenJ);
    assert.strictEqual(context.currentProjectRunId, null);
    reset();
    await save('NewProject2');
    assert.strictEqual(confirms.length, 0);
    assert.ok(!('run_id' in requests[0].body));

    // 13. A run started after New Project binds as usual, and a change to the
    //     form after that run is still asked about.
    form = settings(61);
    const tokenK = context.rememberRunConfig(context.collectFormData());
    context.storeCurrentRunId('runK', tokenK);
    assert.strictEqual(context.currentProjectRunId, 'runK');
    form = settings(62);
    reset();
    answers = [true];
    await save('NewProject3');
    assert.strictEqual(confirms[0].title, 'Settings Changed Since This Run');
    assert.strictEqual(requests[0].body.run_id, 'runK');
    assert.strictEqual(requests[0].body.rf.eirp_dbw, 61);

    // 14. The overwrite question is one line with the project's name, without
    //     project details; the data-loss warning stays when the save has no
    //     results and the existing project has some.
    vm.runInContext('isSaving = false', context);  // an earlier save in this script left it set
    vm.runInContext('newProject(true)', context);
    await settle();
    reset();
    responses = [{ status: 409, data: { error: 'duplicate', existing: {
        has_results: true, analysis_mode: 'point', constellation_mode: 'synthetic',
        antenna_model: 'gaussian', country: 'India', modified_at: '2026-11-02T15:12:00Z',
    } } }];
    await save('Point-analysis-case1');
    assert.strictEqual(confirms[0].title, 'Overwrite Project');
    const overwriteText = confirms[0].message;
    assert.ok(!overwriteText.includes('\n'), overwriteText);
    assert.ok(!overwriteText.includes('Existing project'), overwriteText);
    assert.ok(!overwriteText.includes('Analysis mode'), overwriteText);
    assert.strictEqual(
        overwriteText,
        "Project 'Point-analysis-case1' already exists. This save has no run results, "
        + "so the existing project's saved results will be deleted. Do you want to overwrite it?",
    );

    reset();
    responses = [{ status: 409, data: { error: 'duplicate', existing: { has_results: false } } }];
    await save('Point-analysis-case1');
    assert.strictEqual(confirms[0].message, "Project 'Point-analysis-case1' already exists. Do you want to overwrite it?");

    // 15. Load Project forgets the run opened for the previous project: run A,
    //     load B, save B writes only B's settings, with no question and no run
    //     id, and a later report from A's viewer does not bind A's run to B.
    vm.runInContext('populateForm = () => {}; updateProjectDisplay = () => {};', context);
    form = settings(40);
    const tokenP = context.rememberRunConfig(context.collectFormData());
    context.storeCurrentRunId('runP', tokenP);
    assert.strictEqual(context.currentProjectRunId, 'runP');
    reset();
    responses = [{ status: 200, data: { name: 'B' } }];
    await vm.runInContext('loadProject("B")', context);
    assert.strictEqual(context.currentProjectRunId, null);
    assert.strictEqual(context.currentProjectRunConfig, null);
    form = settings(55);
    reset();
    await save('B');
    assert.strictEqual(confirms.length, 0);
    assert.strictEqual(requests.length, 1);
    assert.strictEqual(requests[0].body.rf.eirp_dbw, 55);
    assert.ok(!('run_id' in requests[0].body));
    context.storeCurrentRunId('runP', tokenP);
    assert.strictEqual(context.currentProjectRunId, null);

    // 16. Deleting the loaded project resets the page once the delete is done:
    //     its name and run are cleared and the backend's active project too.
    //     Deleting a different project leaves the page as it was.
    form = settings(40);
    const tokenQ = context.rememberRunConfig(context.collectFormData());
    context.storeCurrentRunId('runQ', tokenQ);
    vm.runInContext('isSaving = false; isDeleting = false; currentProjectName = "Q";', context);
    reset();
    responses = [{ status: 200, data: { success: true, deleted_files: [] } }];
    await vm.runInContext('deleteProject("Other.json", "Other")', context);
    for (let i = 0; i < 6; i += 1) await settle();
    assert.strictEqual(vm.runInContext('currentProjectName', context), 'Q');
    assert.strictEqual(context.currentProjectRunId, 'runQ');
    assert.ok(!requests.some(r => r.url === '/clear_active_project'));

    reset();
    responses = [{ status: 200, data: { success: true, deleted_files: [] } }];
    await vm.runInContext('deleteProject("Q.json", "Q")', context);
    for (let i = 0; i < 6; i += 1) await settle();
    assert.strictEqual(vm.runInContext('currentProjectName', context), null);
    assert.strictEqual(context.currentProjectRunId, null);
    assert.ok(requests.some(r => r.url === '/clear_active_project'));
    context.storeCurrentRunId('runQ', tokenQ);
    assert.strictEqual(context.currentProjectRunId, null);

    // Issue #142: New Project resets the Earth-fixed ID ledger and empties the
    // target list through resetFormToDefaults().
    const targetCalls = [];
    context.resetEarthFixedTargetIdLedger = () => targetCalls.push('reset');
    context.setEarthFixedTargets = targets => targetCalls.push(targets);
    vm.runInContext('isSaving = false; isDeleting = false', context);
    vm.runInContext('newProject(true)', context);
    await settle();
    assert.strictEqual(JSON.stringify(targetCalls), '["reset",[]]');

    console.log('ok');
})().catch(err => {
    console.error(err);
    process.exit(1);
});
