// @ts-check
"use strict";

const cp = require("child_process");
const fs = require("fs");
const path = require("path");
const vscode = require("vscode");
const { activatePylance } = require("./pylance");
const { getPython, watchPython, onDidChangePython } = require("./python");

/** @type {vscode.OutputChannel} */
let output;
/** @type {vscode.DiagnosticCollection} */
let diagnostics;
/**
 * Ruff fixes per document, valid only while the document is at `version`.
 * @type {Map<string, { version: number, entries: { diag: vscode.Diagnostic, fix: any }[] }>}
 */
const fixes = new Map();

/**
 * Resolve the swigpylint command for a document: setting > workspace venv > PATH.
 * @param {vscode.TextDocument} doc
 * @returns {{ cmd: string, args: string[], cwd: string }}
 */
function resolveCommand(doc) {
  const folder = vscode.workspace.getWorkspaceFolder(doc.uri);
  const cwd = folder ? folder.uri.fsPath : path.dirname(doc.uri.fsPath);
  const configured = vscode.workspace.getConfiguration("swigpylint", doc.uri).get("command", []);
  if (Array.isArray(configured) && configured.length > 0) {
    return { cmd: configured[0], args: configured.slice(1), cwd };
  }
  const venvBin =
    process.platform === "win32"
      ? path.join(cwd, ".venv", "Scripts", "swigpylint.exe")
      : path.join(cwd, ".venv", "bin", "swigpylint");
  return { cmd: fs.existsSync(venvBin) ? venvBin : "swigpylint", args: [], cwd };
}

/**
 * @param {vscode.TextDocument} doc
 * @param {string[]} args
 * @param {string} [stdin]
 * @param {vscode.CancellationToken} [token]
 * @returns {Promise<{ code: number | null, stdout: string, stderr: string }>}
 */
function runSwigpylint(doc, args, stdin, token) {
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
  // check reads the file on disk: fixes only line up with an unmodified buffer.
  const version = doc.isDirty ? -1 : doc.version;
  const python = await getPython(doc.uri);
  const args = ["check", "--output-format", "json", ...(python ? ["--python", python.path] : []), doc.uri.fsPath];
  let result;
  try {
    result = await runSwigpylint(doc, args);
  } catch (err) {
    output.appendLine(`swigpylint check failed to start: ${err}`);
    return;
  }
  if (result.code !== 0 && result.code !== 1) {
    output.appendLine(result.stderr || result.stdout);
    vscode.window.setStatusBarMessage("swigpylint check failed (see Output > swigpylint)", 5000);
    return;
  }
  /** @type {any[]} */
  let items = [];
  try {
    items = JSON.parse(result.stdout || "[]");
  } catch (err) {
    output.appendLine(`swigpylint: cannot parse check output: ${err}\n${result.stdout}`);
    return;
  }
  /** @type {{ diag: vscode.Diagnostic, fix: any }[]} */
  const entries = [];
  const diags = items.map((d) => {
    const range = toRange(d.line, d.column, d.end_line, d.end_column);
    const diag = new vscode.Diagnostic(
      range,
      d.message,
      d.severity === "warning" ? vscode.DiagnosticSeverity.Warning : vscode.DiagnosticSeverity.Error,
    );
    diag.source = d.source;
    diag.code = d.code;
    if (d.source === "ruff" && d.code !== "syntax-error" && d.code !== "invalid-syntax") {
      entries.push({ diag, fix: d.fix ?? null });
    }
    return diag;
  });
  diagnostics.set(doc.uri, diags);
  fixes.set(doc.uri.toString(), { version, entries });
}

/** 1-based (line, column) pairs from swigpylint to a vscode.Range. */
function toRange(line, column, endLine, endColumn) {
  return new vscode.Range(
    Math.max(0, line - 1),
    Math.max(0, column - 1),
    Math.max(0, endLine - 1),
    Math.max(0, endColumn - 1),
  );
}

/** @param {vscode.Diagnostic} a @param {vscode.Diagnostic} b */
function sameDiagnostic(a, b) {
  return a.range.isEqual(b.range) && a.message === b.message && String(a.code) === String(b.code);
}

/** @type {vscode.CodeActionProvider} */
const quickFixes = {
  provideCodeActions(doc, _range, context) {
    const known = fixes.get(doc.uri.toString());
    if (!known || known.version !== doc.version) return [];
    /** @type {vscode.CodeAction[]} */
    const actions = [];
    for (const diag of context.diagnostics) {
      const entry = known.entries.find((e) => sameDiagnostic(e.diag, diag));
      if (!entry) continue;
      const { fix } = entry;
      if (fix) {
        const unsafe = fix.applicability !== "safe";
        const action = new vscode.CodeAction(
          `Ruff (${diag.code}): ${fix.message}${unsafe ? " (unsafe)" : ""}`,
          vscode.CodeActionKind.QuickFix,
        );
        action.edit = new vscode.WorkspaceEdit();
        for (const e of fix.edits) {
          action.edit.replace(doc.uri, toRange(e.line, e.column, e.end_line, e.end_column), e.content);
        }
        action.diagnostics = [diag];
        action.isPreferred = !unsafe;
        actions.push(action);
      }
      actions.push(noqaAction(doc, diag));
    }
    return actions;
  },
};

/** Append `# noqa: CODE` to the diagnostic's line (or extend an existing noqa list). */
function noqaAction(doc, diag) {
  const line = doc.lineAt(diag.range.start.line);
  const code = String(diag.code);
  const existing = /#\s*noqa:\s*([A-Z]+[0-9]+(?:\s*,\s*[A-Z]+[0-9]+)*)/.exec(line.text);
  const action = new vscode.CodeAction(`Ruff (${code}): Disable for this line`, vscode.CodeActionKind.QuickFix);
  action.edit = new vscode.WorkspaceEdit();
  if (existing) {
    const end = new vscode.Position(line.lineNumber, existing.index + existing[0].length);
    action.edit.insert(doc.uri, end, `, ${code}`);
  } else {
    const trimmed = line.text.trimEnd();
    action.edit.replace(
      doc.uri,
      new vscode.Range(line.lineNumber, trimmed.length, line.lineNumber, line.text.length),
      `  # noqa: ${code}`,
    );
  }
  action.diagnostics = [diag];
  return action;
}

/** @type {vscode.DocumentFormattingEditProvider} */
const formatter = {
  async provideDocumentFormattingEdits(doc, _options, token) {
    const args = ["format", "--stdin-filename", doc.uri.fsPath];
    const cpp = vscode.workspace.getConfiguration("swigpylint", doc.uri).get("formatCpp", null);
    if (cpp === true) args.push("--cpp");
    if (cpp === false) args.push("--no-cpp");
    const sortImports = vscode.workspace.getConfiguration("swigpylint", doc.uri).get("sortImports", null);
    if (sortImports === true) args.push("--sort-imports");
    if (sortImports === false) args.push("--no-sort-imports");
    let result;
    try {
      result = await runSwigpylint(doc, args, doc.getText(), token);
    } catch (err) {
      vscode.window.showErrorMessage(`swigpylint format failed to start: ${err}`);
      return [];
    }
    if (result.code !== 0) {
      output.appendLine(result.stderr);
      const first = result.stderr.split("\n").find((l) => l.trim()) || "unknown error";
      vscode.window.showWarningMessage(`swigpylint format: ${first}`);
      return [];
    }
    if (result.stdout === doc.getText()) return [];
    const full = new vscode.Range(doc.positionAt(0), doc.positionAt(doc.getText().length));
    return [vscode.TextEdit.replace(full, result.stdout)];
  },
};

/** @param {vscode.ExtensionContext} context */
function activate(context) {
  output = vscode.window.createOutputChannel("swigpylint");
  diagnostics = vscode.languages.createDiagnosticCollection("swigpylint");
  const onSave = () => vscode.workspace.getConfiguration("swigpylint").get("checkOnSave", true);

  context.subscriptions.push(
    output,
    diagnostics,
    vscode.languages.registerDocumentFormattingEditProvider({ language: "swig" }, formatter),
    vscode.workspace.onDidSaveTextDocument((doc) => onSave() && check(doc)),
    vscode.workspace.onDidOpenTextDocument((doc) => onSave() && check(doc)),
    vscode.languages.registerCodeActionsProvider({ language: "swig" }, quickFixes, {
      providedCodeActionKinds: [vscode.CodeActionKind.QuickFix],
    }),
    vscode.workspace.onDidCloseTextDocument((doc) => {
      diagnostics.delete(doc.uri);
      fixes.delete(doc.uri.toString());
    }),
    vscode.commands.registerCommand("swigpylint.check", () => {
      const doc = vscode.window.activeTextEditor?.document;
      if (doc) check(doc);
    }),
    vscode.commands.registerCommand("swigpylint.showShadow", async () => {
      const doc = vscode.window.activeTextEditor?.document;
      if (!doc || doc.languageId !== "swig") return;
      const result = await runSwigpylint(doc, ["shadow", doc.uri.fsPath]);
      if (result.code !== 0) {
        vscode.window.showErrorMessage(`swigpylint shadow: ${result.stderr}`);
        return;
      }
      const shadow = await vscode.workspace.openTextDocument({ language: "python", content: result.stdout });
      await vscode.window.showTextDocument(shadow, vscode.ViewColumn.Beside, true);
    }),
  );
  vscode.workspace.textDocuments.forEach((doc) => onSave() && check(doc));

  activatePylance(context, runSwigpylint, output);

  // "SWIG (Python 3.14.6)": sits right of the language indicator (priority 100.1).
  const status = vscode.window.createStatusBarItem("swigpylint.python", vscode.StatusBarAlignment.Right, 100.05);
  status.name = "SWIG Python Interpreter";
  status.command = "python.setInterpreter";
  const updateStatus = async () => {
    const doc = vscode.window.activeTextEditor?.document;
    if (!doc || doc.languageId !== "swig") return status.hide();
    const python = await getPython(doc.uri);
    if (vscode.window.activeTextEditor?.document !== doc) return;
    if (!python) return status.hide();
    status.text = `(Python ${python.version ?? "?"})`;
    status.tooltip = `${python.name ? `${python.name}: ` : ""}${python.path}\nUsed by ty and Pylance for this SWIG file. Click to change.`;
    status.show();
  };
  context.subscriptions.push(
    status,
    vscode.window.onDidChangeActiveTextEditor(updateStatus),
    onDidChangePython(() => {
      updateStatus();
      vscode.workspace.textDocuments.forEach((doc) => onSave() && check(doc));
    }),
  );
  watchPython().then((d) => context.subscriptions.push(d));
  updateStatus();
}

function deactivate() {}

module.exports = { activate, deactivate };
