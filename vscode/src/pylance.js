// @ts-check
"use strict";

// Forward Python language features (definition, hover, semantic tokens) from a .i file to Pylance.
//
// For each open .i document, `swigpylint shadow --editor` builds a shadow Python module from the buffer.
// It is written to .swigpylint/<name>_i_lsp.py and opened (not shown) so Pylance analyses it. Positions are
// translated with the shadow's line map: shadow line k comes from .i line linemap[k][0], with columns
// shifted by linemap[k][1] (the same mapping the CLI uses for diagnostics).

const vscode = require("vscode");

/**
 * @typedef {{
 *   version: number,
 *   uri: vscode.Uri,
 *   text: string,
 *   lines: string[],
 *   linemap: ([number, number] | null)[],
 *   toShadow: Map<number, [number, number]>,
 * }} ShadowState
 */

/** @type {Map<string, ShadowState>} keyed by .i URI */
const shadows = new Map();
/** @type {Map<string, Promise<ShadowState | undefined>>} in-flight syncs */
const pending = new Map();
/** @type {Map<string, NodeJS.Timeout>} */
const timers = new Map();
const tokensChanged = new vscode.EventEmitter();

/** @type {(doc: vscode.TextDocument, args: string[], stdin?: string) => Promise<{ code: number | null, stdout: string, stderr: string }>} */
let run;
/** @type {vscode.OutputChannel} */
let output;

/** @param {vscode.TextDocument} doc */
function enabled(doc) {
  return (
    doc.languageId === "swig" &&
    doc.uri.scheme === "file" &&
    vscode.workspace.getConfiguration("swigpylint", doc.uri).get("languageFeatures", true)
  );
}

/** Resolve once the open shadow document shows `text` (VS Code reloads it from disk asynchronously). */
function waitForText(uri, text, ms) {
  return new Promise((resolve) => {
    const done = (/** @type {boolean} */ ok) => {
      sub.dispose();
      clearTimeout(timer);
      resolve(ok);
    };
    const sub = vscode.workspace.onDidChangeTextDocument((e) => {
      if (e.document.uri.toString() === uri.toString() && e.document.getText() === text) done(true);
    });
    const timer = setTimeout(() => done(false), ms);
  });
}

/** @param {vscode.TextDocument} doc @returns {Promise<ShadowState | undefined>} */
async function sync(doc) {
  const version = doc.version;
  const result = await run(doc, ["shadow", "--stdin-filename", doc.uri.fsPath, "--editor", "--output-format", "json"], doc.getText());
  if (result.code !== 0) {
    output.appendLine(`swigpylint shadow: ${result.stderr || result.stdout}`);
    return undefined;
  }
  const data = JSON.parse(result.stdout);
  const uri = vscode.Uri.file(data.path);
  /** @type {Map<number, [number, number]>} */
  const toShadow = new Map();
  const rewritten = new Set(data.rewritten);
  data.linemap.forEach((/** @type {[number, number] | null} */ o, /** @type {number} */ k) => {
    if (o && !rewritten.has(k) && !toShadow.has(o[0])) toShadow.set(o[0], [k, o[1]]);
  });
  // Rewritten (absolutized import) lines still map, but only after the unrelated ones.
  data.linemap.forEach((/** @type {[number, number] | null} */ o, /** @type {number} */ k) => {
    if (o && !toShadow.has(o[0])) toShadow.set(o[0], [k, o[1]]);
  });

  const shadowDoc = await vscode.workspace.openTextDocument(uri).then(
    (d) => d,
    () => undefined,
  );
  if (!shadowDoc || shadowDoc.getText() !== data.text) {
    const arrived = shadowDoc ? waitForText(uri, data.text, 2000) : Promise.resolve(true);
    await vscode.workspace.fs.writeFile(uri, Buffer.from(data.text, "utf8"));
    if (!shadowDoc) await vscode.workspace.openTextDocument(uri);
    await arrived;
  }
  /** @type {ShadowState} */
  const state = { version, uri, text: data.text, lines: data.text.split("\n"), linemap: data.linemap, toShadow };
  shadows.set(doc.uri.toString(), state);
  tokensChanged.fire(undefined);
  return state;
}

/** The shadow for the document's current version, syncing now if it is stale. */
async function ready(doc) {
  if (!enabled(doc)) return undefined;
  const k = doc.uri.toString();
  const known = shadows.get(k);
  if (known && known.version === doc.version) return known;
  clearTimeout(timers.get(k));
  let p = pending.get(k);
  if (!p) {
    p = sync(doc)
      .catch((err) => {
        output.appendLine(`swigpylint shadow failed: ${err}`);
        return undefined;
      })
      .finally(() => pending.delete(k));
    pending.set(k, p);
  }
  const state = await p;
  return state && state.version === doc.version ? state : undefined;
}

/** Debounced sync after edits, so semantic tokens follow typing. */
function schedule(doc) {
  if (!enabled(doc)) return;
  const k = doc.uri.toString();
  clearTimeout(timers.get(k));
  timers.set(
    k,
    setTimeout(() => ready(doc), 300),
  );
}

/** @param {ShadowState} st @param {vscode.Position} pos */
function toShadowPos(st, pos) {
  const hit = st.toShadow.get(pos.line + 1);
  if (!hit) return undefined;
  return new vscode.Position(hit[0], Math.max(0, pos.character - hit[1]));
}

/** @param {ShadowState} st @param {vscode.Position} pos */
function fromShadowPos(st, pos) {
  const o = st.linemap[pos.line];
  if (!o) return undefined;
  return new vscode.Position(o[0] - 1, Math.max(0, pos.character + o[1]));
}

/** @param {ShadowState} st @param {vscode.Range} r */
function fromShadowRange(st, r) {
  const start = fromShadowPos(st, r.start);
  const end = fromShadowPos(st, r.end);
  return start && end ? new vscode.Range(start, end) : undefined;
}

/**
 * Map a definition result back to the .i where it points into the shadow; other files pass through.
 * Always returns a LocationLink: VS Code does not accept a mix of Location and LocationLink.
 * @param {vscode.TextDocument} doc @param {ShadowState} st @param {vscode.Location | vscode.LocationLink} loc
 * @returns {vscode.LocationLink | undefined}
 */
function mapLocation(doc, st, loc) {
  /** @type {vscode.LocationLink} */
  const link = "targetUri" in loc ? { ...loc } : { targetUri: loc.uri, targetRange: loc.range };
  if (link.originSelectionRange) link.originSelectionRange = fromShadowRange(st, link.originSelectionRange);
  if (link.targetUri.toString() !== st.uri.toString()) return link;
  const range = fromShadowRange(st, link.targetRange);
  if (!range) return undefined;
  link.targetUri = doc.uri;
  link.targetRange = range;
  link.targetSelectionRange = link.targetSelectionRange && fromShadowRange(st, link.targetSelectionRange);
  return link;
}

/** @type {vscode.DefinitionProvider} */
const definitions = {
  async provideDefinition(doc, pos) {
    const st = await ready(doc);
    const sp = st && toShadowPos(st, pos);
    if (!st || !sp) return undefined;
    /** @type {(vscode.Location | vscode.LocationLink)[] | undefined} */
    const res = await vscode.commands.executeCommand("vscode.executeDefinitionProvider", st.uri, sp);
    /** @type {vscode.LocationLink[]} */
    const links = [];
    for (const l of res || []) {
      const mapped = mapLocation(doc, st, l);
      if (mapped) links.push(mapped);
    }
    return links;
  },
};

/** @type {vscode.HoverProvider} */
const hovers = {
  async provideHover(doc, pos) {
    const st = await ready(doc);
    const sp = st && toShadowPos(st, pos);
    if (!st || !sp) return undefined;
    /** @type {vscode.Hover[] | undefined} */
    const res = await vscode.commands.executeCommand("vscode.executeHoverProvider", st.uri, sp);
    if (!res || res.length === 0) return undefined;
    const range = res.find((h) => h.range)?.range;
    return new vscode.Hover(
      res.flatMap((h) => h.contents),
      range && fromShadowRange(st, range),
    );
  },
};

/** @param {vscode.SemanticTokensLegend} legend @returns {vscode.DocumentSemanticTokensProvider} */
function semanticTokens(legend) {
  return {
    onDidChangeSemanticTokens: tokensChanged.event,
    async provideDocumentSemanticTokens(doc) {
      const st = await ready(doc);
      if (!st) return undefined;
      /** @type {vscode.SemanticTokens | undefined} */
      const res = await vscode.commands.executeCommand("vscode.provideDocumentSemanticTokens", st.uri);
      if (!res || st.version !== doc.version) return undefined;
      /** @type {[number, number, number, number, number][]} */
      const out = [];
      const d = res.data;
      let line = 0;
      let char = 0;
      for (let i = 0; i + 4 < d.length; i += 5) {
        line += d[i];
        char = d[i] === 0 ? char + d[i + 1] : d[i + 1];
        const len = d[i + 2];
        const pos = fromShadowPos(st, new vscode.Position(line, char));
        if (!pos || pos.line >= doc.lineCount) continue;
        // Only keep tokens whose text is the same in both files (drops rewritten import prefixes).
        const text = st.lines[line]?.substr(char, len);
        if (!text || doc.lineAt(pos.line).text.substr(pos.character, len) !== text) continue;
        out.push([pos.line, pos.character, len, d[i + 3], d[i + 4]]);
      }
      out.sort((a, b) => a[0] - b[0] || a[1] - b[1]);
      const builder = new vscode.SemanticTokensBuilder(legend);
      for (const [l, c, n, type, mods] of out) builder.push(l, c, n, type, mods);
      return builder.build();
    },
  };
}

/**
 * @param {vscode.ExtensionContext} context
 * @param {typeof run} runSwigpylint
 * @param {vscode.OutputChannel} channel
 */
function activatePylance(context, runSwigpylint, channel) {
  run = runSwigpylint;
  output = channel;
  const selector = { language: "swig", scheme: "file" };
  let tokensRegistered = false;

  // Pylance's legend is only available once it is running: register the provider on the first sync that has one.
  let retries = 0;
  /** @type {NodeJS.Timeout | undefined} */
  let retry;
  const registerTokens = async () => {
    if (tokensRegistered) return;
    const st = shadows.values().next().value;
    if (!st) return;
    /** @type {vscode.SemanticTokensLegend | undefined} */
    const legend = await vscode.commands.executeCommand("vscode.provideDocumentSemanticTokensLegend", st.uri);
    if (tokensRegistered) return;
    if (!legend) {
      // Pylance is still starting up.
      clearTimeout(retry);
      if (retries++ < 30) retry = setTimeout(registerTokens, 2000);
      return;
    }
    tokensRegistered = true;
    context.subscriptions.push(vscode.languages.registerDocumentSemanticTokensProvider(selector, semanticTokens(legend), legend));
  };

  context.subscriptions.push(
    new vscode.Disposable(() => clearTimeout(retry)),
    tokensChanged,
    tokensChanged.event(() => registerTokens()),
    vscode.languages.registerDefinitionProvider(selector, definitions),
    vscode.languages.registerHoverProvider(selector, hovers),
    vscode.workspace.onDidOpenTextDocument((doc) => schedule(doc)),
    vscode.workspace.onDidChangeTextDocument((e) => schedule(e.document)),
    vscode.workspace.onDidCloseTextDocument((doc) => {
      const k = doc.uri.toString();
      clearTimeout(timers.get(k));
      shadows.delete(k);
    }),
  );
  vscode.workspace.textDocuments.forEach((doc) => schedule(doc));
}

module.exports = { activatePylance };
