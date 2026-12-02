// @ts-check
"use strict";

const cp = require("child_process");
const fs = require("fs");
const path = require("path");
const vscode = require("vscode");

/** @type {vscode.OutputChannel} */
let output;
/** @type {vscode.DiagnosticCollection} */
let diagnostics;

/**
 * Resolve the swigfmt command for a document: setting > workspace venv > PATH.
 * @param {vscode.TextDocument} doc
 * @returns {{ cmd: string, args: string[], cwd: string }}
 */
function resolveCommand(doc) {
  const folder = vscode.workspace.getWorkspaceFolder(doc.uri);
  const cwd = folder ? folder.uri.fsPath : path.dirname(doc.uri.fsPath);
  const configured = vscode.workspace.getConfiguration("swigfmt", doc.uri).get("command", []);
  if (Array.isArray(configured) && configured.length > 0) {
    return { cmd: configured[0], args: configured.slice(1), cwd };
  }
  const venvBin =
    process.platform === "win32"
      ? path.join(cwd, ".venv", "Scripts", "swigfmt.exe")
      : path.join(cwd, ".venv", "bin", "swigfmt");
  return { cmd: fs.existsSync(venvBin) ? venvBin : "swigfmt", args: [], cwd };
}

/**
 * @param {vscode.TextDocument} doc
 * @param {string[]} args
 * @param {string} [stdin]
 * @param {vscode.CancellationToken} [token]
 * @returns {Promise<{ code: number | null, stdout: string, stderr: string }>}
 */
function runSwigfmt(doc, args, stdin, token) {
  const { cmd, args: prefix, cwd } = resolveCommand(doc);
  return new Promise((resolve, reject) => {
    const child = cp.spawn(cmd, [...prefix, ...args], { cwd, shell: process.platform === "win32" });
    let stdout = "";
    let stderr = "";
    child.stdout.setEncoding("utf8").on("data", (d) => (stdout += d));
    child.stderr.setEncoding("utf8").on("data", (d) => (stderr += d));
    child.on("error", reject);
    child.on("close", (code) => resolve({ code, stdout, stderr }));
    token?.onCancellationRequested(() => child.kill());
    if (stdin !== undefined) {
      child.stdin.end(stdin, "utf8");
    } else {
      child.stdin.end();
    }
  });
}

/** @param {vscode.TextDocument} doc */
async function check(doc) {
  if (doc.languageId !== "swig" || doc.uri.scheme !== "file") return;
  let result;
  try {
    result = await runSwigfmt(doc, ["check", "--output-format", "json", doc.uri.fsPath]);
  } catch (err) {
    output.appendLine(`swigfmt check failed to start: ${err}`);
    return;
  }
  if (result.code !== 0 && result.code !== 1) {
    output.appendLine(result.stderr || result.stdout);
    vscode.window.setStatusBarMessage("swigfmt check failed (see Output > swigfmt)", 5000);
    return;
  }
  /** @type {any[]} */
  let items = [];
  try {
    items = JSON.parse(result.stdout || "[]");
  } catch (err) {
    output.appendLine(`swigfmt: cannot parse check output: ${err}\n${result.stdout}`);
    return;
  }
  const diags = items.map((d) => {
    const range = new vscode.Range(
      Math.max(0, d.line - 1),
      Math.max(0, d.column - 1),
      Math.max(0, d.end_line - 1),
      Math.max(0, d.end_column - 1),
    );
    const diag = new vscode.Diagnostic(
      range,
      d.message,
      d.severity === "warning" ? vscode.DiagnosticSeverity.Warning : vscode.DiagnosticSeverity.Error,
    );
    diag.source = d.source;
    diag.code = d.code;
    return diag;
  });
  diagnostics.set(doc.uri, diags);
}

/** @type {vscode.DocumentFormattingEditProvider} */
const formatter = {
  async provideDocumentFormattingEdits(doc, _options, token) {
    const args = ["format", "--stdin-filename", doc.uri.fsPath];
    const cpp = vscode.workspace.getConfiguration("swigfmt", doc.uri).get("formatCpp", null);
    if (cpp === true) args.push("--cpp");
    if (cpp === false) args.push("--no-cpp");
    const sortImports = vscode.workspace.getConfiguration("swigfmt", doc.uri).get("sortImports", null);
    if (sortImports === true) args.push("--sort-imports");
    if (sortImports === false) args.push("--no-sort-imports");
    let result;
    try {
      result = await runSwigfmt(doc, args, doc.getText(), token);
    } catch (err) {
      vscode.window.showErrorMessage(`swigfmt format failed to start: ${err}`);
      return [];
    }
    if (result.code !== 0) {
      output.appendLine(result.stderr);
      const first = result.stderr.split("\n").find((l) => l.trim()) || "unknown error";
      vscode.window.showWarningMessage(`swigfmt format: ${first}`);
      return [];
    }
    if (result.stdout === doc.getText()) return [];
    const full = new vscode.Range(doc.positionAt(0), doc.positionAt(doc.getText().length));
    return [vscode.TextEdit.replace(full, result.stdout)];
  },
};

/** @param {vscode.ExtensionContext} context */
function activate(context) {
  output = vscode.window.createOutputChannel("swigfmt");
  diagnostics = vscode.languages.createDiagnosticCollection("swigfmt");
  const onSave = () => vscode.workspace.getConfiguration("swigfmt").get("checkOnSave", true);

  context.subscriptions.push(
    output,
    diagnostics,
    vscode.languages.registerDocumentFormattingEditProvider({ language: "swig" }, formatter),
    vscode.workspace.onDidSaveTextDocument((doc) => onSave() && check(doc)),
    vscode.workspace.onDidOpenTextDocument((doc) => onSave() && check(doc)),
    vscode.workspace.onDidCloseTextDocument((doc) => diagnostics.delete(doc.uri)),
    vscode.commands.registerCommand("swigfmt.check", () => {
      const doc = vscode.window.activeTextEditor?.document;
      if (doc) check(doc);
    }),
    vscode.commands.registerCommand("swigfmt.showShadow", async () => {
      const doc = vscode.window.activeTextEditor?.document;
      if (!doc || doc.languageId !== "swig") return;
      const result = await runSwigfmt(doc, ["shadow", doc.uri.fsPath]);
      if (result.code !== 0) {
        vscode.window.showErrorMessage(`swigfmt shadow: ${result.stderr}`);
        return;
      }
      const shadow = await vscode.workspace.openTextDocument({ language: "python", content: result.stdout });
      await vscode.window.showTextDocument(shadow, vscode.ViewColumn.Beside, true);
    }),
  );
  vscode.workspace.textDocuments.forEach((doc) => onSave() && check(doc));
}

function deactivate() {}

module.exports = { activate, deactivate };
