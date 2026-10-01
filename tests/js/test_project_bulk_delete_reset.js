/**
 * Bulk-delete reset behavior for the active project.
 *
 * Executes the production deleteProjectBatch handler with stubbed browser and
 * server dependencies, including a newProject spy.
 * Run: node tests/js/test_project_bulk_delete_reset.js
 */
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const sourcePath = path.resolve(__dirname, "../../static/js/project-manager.js");
const source = fs.readFileSync(sourcePath, "utf8");
const handlerStart = source.indexOf("function shouldResetActiveProjectAfterBulkDelete");
const handlerEnd = source.indexOf("\n    function wireDeleteButtons", handlerStart);

if (handlerStart === -1 || handlerEnd === -1) {
    throw new Error("Could not locate the bulk-delete handler in project-manager.js");
}

const activeProject = {
    filename: "Bengaluru_Coverage_Run_2",
    name: "Bengaluru Coverage Run #2",
};
const otherProject = { filename: "Other_Project", name: "Other Project" };
const projects = [activeProject, otherProject];
let failures = 0;

function createHandler(response) {
    const newProjectCalls = [];
    const sandbox = {
        JSON,
        Set,
        Array,
        Promise,
        currentProjectName: activeProject.name,
        isDeleting: false,
        document: { querySelectorAll: () => [] },
        showConfirm: async () => true,
        fetchJson: () => Promise.resolve({ json: () => Promise.resolve(response) }),
        pmSelectedProjects: { delete: () => {} },
        updateBulkSelectionUi: () => {},
        showProjectMessage: () => {},
        refreshProjectList: () => {},
        loadProjects: () => {},
        newProject: skipUnsavedWarning => newProjectCalls.push(skipUnsavedWarning),
        console: { error: () => {} },
    };
    vm.runInNewContext(source.slice(handlerStart, handlerEnd), sandbox);
    return { deleteProjectBatch: sandbox.deleteProjectBatch, newProjectCalls };
}

async function check(name, response, expectedCalls) {
    const { deleteProjectBatch, newProjectCalls } = createHandler(response);
    await deleteProjectBatch(projects);
    await new Promise(resolve => setImmediate(resolve));

    const passed = newProjectCalls.length === expectedCalls
        && newProjectCalls.every(argument => argument === true);
    console.log(`  ${passed ? "PASS" : "FAIL"}  ${name}`);
    if (!passed) failures++;
}

(async () => {
    await check(
        "failed active-project deletion does not reset unsaved state",
        { success: false, deleted: [], failed: [{ name: activeProject.filename, status: 500 }] },
        0
    );
    await check(
        "mixed response does not reset when the active project is among failures",
        { success: false, deleted: [{ name: otherProject.filename }], failed: [{ name: activeProject.filename, status: 500 }] },
        0
    );
    await check(
        "successful sanitized folder deletion resets the active display-name project once",
        { success: true, deleted: [{ name: activeProject.filename }], failed: [] },
        1
    );

    console.log(failures ? `\n${failures} FAILED` : "\nall bulk-delete reset checks passed");
    process.exit(failures ? 1 : 0);
})();
