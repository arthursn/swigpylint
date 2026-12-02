// @ts-check
"use strict";

// The Python interpreter selected in the Python extension (the one Pylance uses), for ty and the status bar.

const cp = require("child_process");
const path = require("path");
const vscode = require("vscode");

/** @typedef {{ path: string, version: string | undefined, name: string | undefined }} PythonEnv */

/** @type {Map<string, Promise<PythonEnv | undefined>>} keyed by workspace folder (or file dir) */
const cache = new Map();
const changed = new vscode.EventEmitter();

/** @returns {Promise<any | undefined>} the ms-python.python API, if installed */
async function pythonApi() {
  const ext = vscode.extensions.getExtension("ms-python.python");
  if (!ext) return undefined;
  try {
    return ext.isActive ? ext.exports : await ext.activate();
  } catch {
    return undefined;
  }
}

/** @param {string} exe @returns {Promise<string | undefined>} */
function askVersion(exe) {
  return new Promise((resolve) => {
    cp.execFile(exe, ["-c", "import sys; print(sys.version.split()[0])"], { timeout: 5000 }, (err, stdout) =>
      resolve(err ? undefined : stdout.trim() || undefined),
    );
  });
}

/** @param {vscode.Uri} uri @returns {Promise<PythonEnv | undefined>} */
async function resolve(uri) {
  const api = await pythonApi();
  const active = api?.environments?.getActiveEnvironmentPath?.(uri);
  if (!active?.path) return undefined;
  let env;
  try {
    env = await api.environments.resolveEnvironment(active);
  } catch {
    env = undefined;
  }
  const exe = env?.executable?.uri?.fsPath || active.path;
  const v = env?.version;
  const version =
    v && v.major !== undefined && v.minor !== undefined && v.micro !== undefined && v.micro >= 0
      ? `${v.major}.${v.minor}.${v.micro}`
      : await askVersion(exe);
  const folder = env?.environment?.folderUri?.fsPath;
  const name = env?.environment?.name || (folder ? path.basename(folder) : undefined);
  return { path: exe, version, name };
}

/** @param {vscode.Uri} uri */
function key(uri) {
  const folder = vscode.workspace.getWorkspaceFolder(uri);
  return folder ? folder.uri.toString() : path.dirname(uri.fsPath);
}

/**
 * The active interpreter for a document, or undefined without the Python extension.
 * @param {vscode.Uri} uri
 */
function getPython(uri) {
  const k = key(uri);
  let p = cache.get(k);
  if (!p) {
    p = resolve(uri);
    cache.set(k, p);
  }
  return p;
}

/** Watch interpreter changes; `changed` fires after the cache is cleared. */
async function watchPython() {
  const api = await pythonApi();
  const event = api?.environments?.onDidChangeActiveEnvironmentPath;
  if (!event) return new vscode.Disposable(() => {});
  return event(() => {
    cache.clear();
    changed.fire(undefined);
  });
}

module.exports = { getPython, watchPython, onDidChangePython: changed.event };
