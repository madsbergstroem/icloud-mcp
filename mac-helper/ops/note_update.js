// Change the text of one note: append text to it, or replace its text. Arguments: id, title (the note's current title),
// expected_hash (content_hash from note_read, so a note that changed since it was read is never overwritten), text, mode
// ("append", "replace" or "section"), format ("plain" or "markdown"). Refuses locked notes and notes in Recently Deleted.
// Mode "section" (Markdown only) takes heading and section_action ("replace" or "insert"): it rewrites or appends to
// only the body under that heading — the heading's own block and every block outside the section go back byte for
// byte as they were (see splitChunks below), so a section edit cannot reformat the rest of the note.
// Attachments are kept: an attachment that is not a table sits in the body as an <object> block, and those blocks are
// carried over byte for byte (see attachmentBlocks below) and counted again after the write, with the old body put
// back when the count falls short — so a rewrite can be refused, but it cannot silently lose an attachment. The helper
// checks the same thing against Notes' own attachment list (through its notes bridge) and hands this script the count
// it must account for as "attachments_expected" (added by the helper itself, never by a caller); without it the
// script's own count, attachments minus tables, has to match. A table is an attachment in Notes' data model too, but
// in markdown mode a table round-trips through its Markdown, so tables are carried that way, not as blocks. Before any change the old HTML is saved to
// ~/Library/Application Support/icloud-mac-helper/note-backups/.
// Text is escaped, never trusted as markup. "append" keeps the existing formatting; "replace" keeps the title as the heading
// and turns the rest into the new text. With format=markdown the text is Markdown (headings, lists, tables, bold/italic,
// links, code) and checklist lines ("- [ ]" / "- [x]") are real checklist items. Checklist state lives in Notes' private
// data model, not in the body, so the helper's notes bridge handles it around this script: the helper hands this script
// the note's current checklist items as the "checklist_current" argument (added by the helper itself, never by a
// caller), and this script hands bridge work back in its result — bridge_set (tick or untick these items) or
// bridge_apply (put these items back after a rewrite) — for the helper to carry out. The markdown content_hash covers
// the checklist state; a replace that only ticks or unticks items rewrites nothing, so formatting Markdown cannot
// show survives; and if the bridge cannot put a rewrite's items back, the helper restores the old body from the
// backup taken here and reports the change as not made. In plain mode a checklist note is refused, like a table:
// plain text cannot carry a checklist. In markdown mode the content_hash is over the stored HTML plus the checklist
// state (note_read's markdown hash); in plain mode the hash is over the plain text and tables are still refused,
// since plain text cannot carry one.
var RECENTLY_DELETED = ["recently deleted", "onlangs verwijderd", "zuletzt gelöscht", "récemment supprimées", "eliminadas recientemente"];
function norm(s) { return String(s || "").replace(/\s+/g, " ").trim().toLowerCase(); }
function esc(s) { return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;"); }

// escAttr is esc for a double-quoted attribute value: the quote itself is escaped too,
// so a value can never end the attribute early.
function escAttr(s) { return esc(s).replace(/"/g, "&quot;"); }

// FNV-1a: the same function note_read uses for content_hash.
function contentHash(text) {
  var h = 0x811c9dc5;
  for (var i = 0; i < text.length; i++) { h ^= text.charCodeAt(i); h = (h + ((h << 1) + (h << 4) + (h << 7) + (h << 8) + (h << 24))) >>> 0; }
  return ("00000000" + h.toString(16)).slice(-8);
}

function checklistHashPart(paras) {
  // Each checklist item's todo id and done state, in document order. Shared with the other
  // note ops: keep identical there.
  return paras.filter(function (p) { return p.checklist; }).map(function (p) { return (p.todo || "") + ":" + (p.done ? "1" : "0"); }).join(",");
}

function textHtml(text) { return "<div>" + String(text).split("\n").map(function (l) { return l ? esc(l) : "<br>"; }).join("</div><div>") + "</div>"; }

// ---- Markdown support. Shared block: keep identical in note_create.js and note_update.js. ----
var CHECKLIST_RE = /^(\s*)[-*]\s+\[([ xX])\](?:\s+(.*))?$/;

function mdInline(s) {
  // Escape first: raw HTML in the input is never passed through. The inline
  // patterns below only match * ` [ ] ( ) ~, none of which escaping touches.
  s = esc(String(s));
  var code = [];
  s = s.replace(/`([^`\n]+)`/g, function (m, c) { code.push("<code>" + c + "</code>"); return "\u0000" + (code.length - 1) + "\u0000"; });
  s = s.replace(/\[([^\]\n]+)\]\(([^)\s]+)\)/g, function (m, text, url) {
    if (!/^(https?:\/\/|mailto:)[^\s"'<>]+$/.test(url)) return m;
    return "<a href=\"" + escAttr(url) + "\">" + mdInlineInner(text) + "</a>";
  });
  s = mdInlineInner(s);
  s = s.replace(/\u0000(\d+)\u0000/g, function (m, i) { return code[+i]; });
  return s;
}
function mdInlineInner(s) {
  s = String(s).replace(/\*\*([^*]+)\*\*/g, "<b>$1</b>");
  s = s.replace(/~~([^~]+)~~/g, "<strike>$1</strike>");
  s = s.replace(/(^|[^\w*])\*([^*]+)\*/g, "$1<i>$2</i>");
  return s;
}

function mdPlainText(s) {
  // The text of a Markdown fragment the way Notes stores it: formatting removed, the words kept.
  // Mirrors mdInline (code spans first, then links, then the rest), but returns plain text.
  var code = [];
  s = String(s).replace(/`([^`\n]+)`/g, function (m, c) { code.push(c); return "\u0000" + (code.length - 1) + "\u0000"; });
  s = s.replace(/\[([^\]\n]+)\]\(([^)\s]+)\)/g, function (m, text, url) {
    if (!/^(https?:\/\/|mailto:)[^\s"'<>]+$/.test(url)) return m;
    return text;
  });
  s = s.replace(/\*\*([^*]+)\*\*/g, "$1");
  s = s.replace(/~~([^~]+)~~/g, "$1");
  s = s.replace(/(^|[^\w*])\*([^*]+)\*/g, "$1$2");
  s = s.replace(/\u0000(\d+)\u0000/g, function (m, i) { return code[+i]; });
  return s;
}

function markdownChecklistItems(text) {
  // The checklist lines of a Markdown text, in order: [{text, done}], the text as plain text.
  // Lines inside a code fence are code, not checklist items (the converter treats them the same).
  var items = [];
  var inFence = false;
  String(text).split("\n").forEach(function (line) {
    if (inFence) { if (/^```\s*$/.test(line)) inFence = false; return; }
    if (/^```(\w*)\s*$/.test(line)) { inFence = true; return; }
    var m = line.match(CHECKLIST_RE);
    if (m) items.push({ text: mdPlainText((m[3] || "").trim()), done: m[2].toLowerCase() === "x" });
  });
  return items;
}

function isTableSep(line) {
  var cells = line.trim().replace(/^\||\|$/g, "").split("|");
  return cells.length > 0 && cells.every(function (c) { return /^:?-{1,}:?$/.test(c.trim()); });
}
function splitRow(line) {
  return line.trim().replace(/^\||\|$/g, "").split("|").map(function (c) { return c.trim(); });
}

function markdownToHtml(text) {
  var lines = String(text).split("\n");
  var i, line;
  var out = [];
  var n = lines.length;
  var needSep = false; // a list or table block just ended: separate it from the next list/table block
  var listStack = []; // {ol, indent, items:[]}
  function popLevel() {
    var top = listStack.pop();
    var html = (top.ol ? "<ol>" : "<ul>") + top.items.join("") + (top.ol ? "</ol>" : "</ul>");
    var parent = listStack[listStack.length - 1];
    if (parent) parent.items[parent.items.length - 1] += html;
    else { out.push(html); needSep = true; }
  }
  function closeLists() { while (listStack.length) popLevel(); }
  function sepIfNeeded(nextIsListOrTable) {
    if (needSep && nextIsListOrTable) out.push("<div><br></div>");
    needSep = false;
  }
  function listItem(ol, indent, html) {
    while (listStack.length && listStack[listStack.length - 1].indent > indent) popLevel();
    var top = listStack[listStack.length - 1];
    if (!top || top.indent < indent) { listStack.push({ ol: ol, indent: indent, items: [] }); top = listStack[listStack.length - 1]; }
    else if (top.indent === indent && top.ol !== ol) {
      popLevel(); // the other kind at this level ends here; needSep is set by popLevel
      sepIfNeeded(true);
      listStack.push({ ol: ol, indent: indent, items: [] }); top = listStack[listStack.length - 1];
    }
    top.items.push("<li>" + html + "</li>");
  }
  var inFence = false, fenceLines = [];
  function emitFence() {
    fenceLines.forEach(function (l) { out.push("<div><font face=\"Courier\"><tt>" + esc(l) + "</tt></font></div>"); });
    fenceLines = [];
  }
  var pendingTable = null; // {rows: [line, ...]}
  function emitTable(t) {
    var html = "<table>" + t.rows.map(function (line) {
      return "<tr>" + splitRow(line).map(function (c) { return "<td><div>" + mdInline(c) + "</div></td>"; }).join("") + "</tr>";
    }).join("") + "</table>";
    out.push(html);
    needSep = true;
  }
  for (i = 0; i < n; i++) {
    line = lines[i];
    if (inFence) {
      if (/^```\s*$/.test(line)) { inFence = false; emitFence(); }
      else fenceLines.push(line);
      continue;
    }
    var fence = line.match(/^```(\w*)\s*$/);
    if (fence) { closeLists(); sepIfNeeded(false); inFence = true; fenceLines = []; continue; }
    if (/^\s*$/.test(line)) {
      closeLists();
      if (pendingTable) { emitTable(pendingTable); pendingTable = null; }
      continue;
    }
    var h = line.match(/^(#{1,6})\s+(.*)$/);
    if (h) {
      closeLists(); if (pendingTable) { emitTable(pendingTable); pendingTable = null; }
      sepIfNeeded(false);
      var level = Math.min(h[1].length, 3);
      out.push("<h" + level + ">" + mdInline(h[2].trim()) + "</h" + level + ">");
      continue;
    }
    if (/^(\*\*\*|---|___)\s*$/.test(line)) { closeLists(); if (pendingTable) { emitTable(pendingTable); pendingTable = null; } sepIfNeeded(false); out.push("<hr>"); continue; }
    var ck = line.match(CHECKLIST_RE);
    if (ck) {
      // A checklist line becomes a plain list item in the body; the notes bridge turns the
      // paragraph into a real checklist item afterwards (see below).
      if (pendingTable) { emitTable(pendingTable); pendingTable = null; }
      sepIfNeeded(true);
      listItem(false, Math.floor(ck[1].replace(/\t/g, "  ").length / 2), mdInline((ck[3] || "").trim()));
      continue;
    }
    var ul = line.match(/^(\s*)[-*]\s+(.*)$/);
    var ol = line.match(/^(\s*)\d+[.)]\s+(.*)$/);
    if (ul || ol) {
      if (pendingTable) { emitTable(pendingTable); pendingTable = null; }
      sepIfNeeded(true);
      var indent = Math.floor((ul ? ul[1] : ol[1]).replace(/\t/g, "  ").length / 2);
      listItem(!!ol, indent, mdInline((ul ? ul[2] : ol[2]).trim()));
      continue;
    }
    if (/^\|/.test(line.trim())) {
      closeLists();
      if (!pendingTable) {
        if (i + 1 < n && isTableSep(lines[i + 1])) {
          sepIfNeeded(true);
          pendingTable = { rows: [line] };
          i++; // skip the separator row
          continue;
        }
        sepIfNeeded(false);
        out.push("<div>" + mdInline(line.trim()) + "</div>");
        continue;
      }
      pendingTable.rows.push(line);
      continue;
    }
    if (pendingTable) { emitTable(pendingTable); pendingTable = null; }
    closeLists();
    sepIfNeeded(false);
    out.push("<div>" + mdInline(line.trim()) + "</div>");
  }
  if (inFence) { emitFence(); }
  if (pendingTable) { emitTable(pendingTable); }
  closeLists();
  return out.join("");
}
// ---- end of shared Markdown block ----

// ---- Notes HTML -> Markdown. Shared block: keep identical in note_read.js and note_update.js. ----
function htmlUnescape(s) {
  // Notes' own serializer writes &lt and &gt without the trailing semicolon when a letter
  // follows, so the bare legacy forms are decoded too. &amp is decoded last, so text the
  // user typed as an entity (stored as &amp;lt;) still comes back as that entity.
  return String(s).replace(/&lt;?/g, "<").replace(/&gt;?/g, ">").replace(/&nbsp;?/g, " ").replace(/&#39;?/g, "'").replace(/&quot;?/g, "\"").replace(/&amp;?/g, "&");
}

function parseHtml(html) {
  var root = { tag: "", children: [] };
  var stack = [root];
  // The three attribute-value forms are disjoint by first character: an unquoted value
  // never starts with a quote. If a quoted value could also match as an unquoted one, a
  // tag full of attributes would make this pattern backtrack exponentially.
  var re = /<!--[\s\S]*?-->|<(\/?)([a-zA-Z][a-zA-Z0-9]*)((?:\s+[a-zA-Z-]+(?:\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>"'][^\s>]*))?)*)\s*(\/?)>|([^<]+)/g;
  var m;
  while ((m = re.exec(html)) !== null) {
    if (m[5] !== undefined) { stack[stack.length - 1].children.push({ text: htmlUnescape(m[5]) }); continue; }
    if (m[0].indexOf("<!--") === 0) continue;
    var closing = m[1] === "/", tag = m[2].toLowerCase(), attrs = m[3] || "", selfClose = m[4] === "/";
    if (closing) {
      for (var i = stack.length - 1; i > 0; i--) {
        if (stack[i].tag === tag) { stack.length = i; break; }
      }
      continue;
    }
    var attrMap = {};
    attrs.replace(/([a-zA-Z-]+)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))/g, function (_, k, v1, v2, v3) { attrMap[k.toLowerCase()] = v1 !== undefined ? v1 : (v2 !== undefined ? v2 : v3); return ""; });
    var node = { tag: tag, attrs: attrMap, children: [] };
    stack[stack.length - 1].children.push(node);
    if (!selfClose && ["br", "hr", "img", "input", "meta", "link"].indexOf(tag) === -1) stack.push(node);
  }
  return root.children;
}

function nodeText(node) {
  if (node.text !== undefined) return node.text;
  return (node.children || []).map(nodeText).join("");
}

function inlineToMd(node) {
  if (node.text !== undefined) return node.text;
  var tag = node.tag;
  var inner = (node.children || []).map(inlineToMd).join("");
  if (tag === "br") return "\n";
  if (tag === "b" || tag === "strong") return "**" + inner + "**";
  if (tag === "i" || tag === "em") return "*" + inner + "*";
  if (tag === "strike" || tag === "s" || tag === "del") return "~~" + inner + "~~";
  if (tag === "u") return inner;
  if (tag === "a") { var href = node.attrs.href || ""; return href ? "[" + inner + "](" + href + ")" : inner; }
  if (tag === "code" || tag === "tt") return "`" + inner + "`";
  if (tag === "font" && node.attrs.face === "Courier") return "`" + inner + "`";
  if (tag === "pre") return inner;
  return inner;
}

function headingLevel(divNode) {
  // Notes stores a heading as a div whose only content is <b> around the heading text,
  // usually through <font face=".AppleSystemUIFontBold"> and a <span> with the font size
  // (24px -> 1, 18px -> 2, no size -> 3). After a scripted body rewrite Notes drops the
  // font element and adds a trailing <br>, so both shapes are accepted.
  var kids = (divNode.children || []).filter(function (c) { return c.tag !== "br"; });
  if (kids.length !== 1 || kids[0].tag !== "b") return 0;
  var b = kids[0].children || [];
  if (b.length === 1 && b[0].tag === "font") {
    if (b[0].attrs.face !== ".AppleSystemUIFontBold") return 0;
    b = b[0].children || [];
  }
  if (b.length === 1 && b[0].tag === "span") {
    var size = /font-size:\s*(\d+)px/.exec(b[0].attrs.style || "");
    if (size) return +size[1] >= 24 ? 1 : (+size[1] >= 18 ? 2 : 3);
    return 3;
  }
  if (b.length >= 1 && b.every(function (c) { return c.text !== undefined; })) return 3;
  return 0;
}

function isCodeLine(divNode) {
  // Notes stores a code line as <div><font face="Courier"><tt>text</tt></font></div>;
  // after a scripted rewrite the font element may be dropped, leaving the <tt>.
  var kids = (divNode.children || []).filter(function (c) { return c.tag !== "br"; });
  if (kids.length !== 1) return null;
  if (kids[0].tag === "tt") return nodeText(kids[0]);
  if (kids[0].tag !== "font" || kids[0].attrs.face !== "Courier") return null;
  var f = kids[0].children || [];
  if (f.length === 1 && f[0].tag === "tt") return nodeText(f[0]);
  if (f.length >= 1 && f.every(function (c) { return c.text !== undefined; })) return nodeText(kids[0]);
  return null;
}

function listToMd(listNode, indent, lines, ck) {
  var num = 0;
  (listNode.children || []).forEach(function (child) {
    if (child.tag === "li") {
      num++;
      var prefix = (listNode.tag === "ol" ? num + ". " : "- ");
      var parts = [];
      var nested = [];
      (child.children || []).forEach(function (c) {
        if (c.tag === "ul" || c.tag === "ol") listToMd(c, indent + 1, nested, ck);
        else parts.push(inlineToMd(c));
      });
      // A checklist item is a plain list item in the HTML; the bridge's checklist items, in
      // document order, say which list items are really checklist items and their state.
      if (ck && listNode.tag === "ul" && ck.next < ck.items.length) {
        var plain = (child.children || []).filter(function (c) { return c.tag !== "ul" && c.tag !== "ol"; }).map(nodeText).join("").trim();
        if (plain === ck.items[ck.next].text.trim()) {
          prefix = ck.items[ck.next].done ? "- [x] " : "- [ ] ";
          ck.next++;
        }
      }
      lines.push("  ".repeat(indent) + prefix + parts.join("").trim());
      nested.forEach(function (l) { lines.push(l); });
    } else if (child.tag === "ul" || child.tag === "ol") {
      // Notes stores a nested list as a sibling <ul> inside the outer <ul>
      listToMd(child, indent + 1, lines, ck);
    }
  });
}

function tableToMd(tableNode, lines) {
  var rows = [];
  (function walk(node) {
    if (node.tag === "tr") {
      var cells = (node.children || []).filter(function (c) { return c.tag === "td" || c.tag === "th"; })
        .map(function (c) { return (c.children || []).map(inlineToMd).join("").replace(/\n/g, " ").trim(); });
      rows.push(cells);
    } else (node.children || []).forEach(walk);
  })(tableNode);
  if (!rows.length) return;
  var width = Math.max.apply(null, rows.map(function (r) { return r.length; }));
  rows.forEach(function (r) { while (r.length < width) r.push(""); });
  lines.push("| " + rows[0].join(" | ") + " |");
  lines.push("|" + rows[0].map(function () { return " --- "; }).join("|") + "|");
  rows.slice(1).forEach(function (r) { lines.push("| " + r.join(" | ") + " |"); });
}

function divLines(divNode) {
  var text = (divNode.children || []).map(inlineToMd).join("");
  return text.split("\n").map(function (l) { return l.trim(); });
}

function htmlToMarkdown(bodyHtml, checklist) {
  var nodes = parseHtml(bodyHtml);
  var lines = [];
  var ck = checklist && checklist.length ? { items: checklist, next: 0 } : null;
  var first = true;
  for (var ni = 0; ni < nodes.length; ni++) {
    var node = nodes[ni];
    if (first) { first = false; continue; } // the first block is the title; it is returned separately
    if (node.text !== undefined) { if (node.text.trim()) lines.push(node.text.trim()); continue; }
    var tag = node.tag;
    if (tag === "div") {
      // Notes wraps a table in <div><object><table>...</table></object><br></div>
      // and a rule in <div><hr/></div>.
      var onlyObject = null, onlyHr = false, hasOther = false;
      (node.children || []).forEach(function (c) {
        if (c.tag === "object") onlyObject = c;
        else if (c.tag === "hr") onlyHr = true;
        else if (c.tag === "br") { /* separator */ }
        else if (c.text !== undefined && !c.text.trim()) { /* whitespace */ }
        else hasOther = true;
      });
      if (onlyObject && !hasOther) {
        var inner = (onlyObject.children || [])[0];
        if (inner && inner.tag === "table") tableToMd(inner, lines);
        else lines.push("[attachment]");
        continue;
      }
      if (onlyHr && !onlyObject && !hasOther) { lines.push("---"); continue; }
      var code = isCodeLine(node);
      if (code !== null) {
        lines.push("```");
        lines.push(code);
        while (ni + 1 < nodes.length && nodes[ni + 1].tag === "div") {
          var next = isCodeLine(nodes[ni + 1]);
          if (next === null) break;
          lines.push(next);
          ni++;
        }
        lines.push("```");
        continue;
      }
      var level = headingLevel(node);
      if (level) { lines.push("#".repeat(level) + " " + nodeText(node).trim()); continue; }
      divLines(node).forEach(function (l) { if (l) lines.push(l); });
    } else if (tag === "ul" || tag === "ol") {
      listToMd(node, 0, lines, ck);
    } else if (tag === "table") {
      tableToMd(node, lines);
    } else if (tag === "object") {
      var innerObj = (node.children || [])[0];
      if (innerObj && innerObj.tag === "table") tableToMd(innerObj, lines);
      else lines.push("[attachment]");
    } else if (tag === "hr") {
      lines.push("---");
    } else if (tag === "pre") {
      lines.push("```");
      (node.children || []).forEach(function (c) {
        if (c.tag === "div") divLines(c).forEach(function (l) { lines.push(l); });
        else { var t = nodeText(c).trim(); if (t) lines.push(t); }
      });
      lines.push("```");
    } else if (tag === "h1" || tag === "h2" || tag === "h3") {
      lines.push("#".repeat(tag === "h1" ? 1 : tag === "h2" ? 2 : 3) + " " + nodeText(node).trim());
    } else {
      var t = nodeText(node).trim();
      if (t) lines.push(t);
    }
  }
  var out = [], blank = false;
  lines.forEach(function (l) {
    if (!l) { if (!blank) out.push(""); blank = true; }
    else { out.push(l); blank = false; }
  });
  while (out.length && !out[0]) out.shift();
  while (out.length && !out[out.length - 1]) out.pop();
  return out.join("\n");
}
// ---- end of Notes HTML -> Markdown block ----

function findNote(app, id) {
  var n = app.notes.byId(id);
  try { n.id(); return n; } catch (e) {}
  var folders = app.folders();
  for (var i = 0; i < folders.length; i++) {
    var c = folders[i].notes.byId(id);
    try { c.id(); return c; } catch (e2) {}
  }
  throw new Error("note not found (-1728)");
}

function attachmentBlocks(html) {
  // The note's attachments as blocks of its body HTML, in document order: {blocks, stray}. A block is one <object>
  // element that does not hold a table, together with its wrapping <div> when Notes gave it one of its own (the shape
  // note_read turns into "[attachment]"), or the bare element when it stands at the top level. An attachment object
  // anywhere else — inside a paragraph of text, a list item or a table cell — cannot be carried over reliably: that
  // is reported as stray and the caller refuses, rather than guessing where it belongs.
  var blocks = [], stray = false;
  var re = /<object\b[^>]*>[\s\S]*?<\/object\s*>/gi;
  var m;
  while ((m = re.exec(html)) !== null) {
    var obj = m[0];
    if (/<table[\s>]/i.test(obj)) continue;              // a table: carried by its Markdown, as before
    var start = m.index, end = m.index + obj.length;
    var before = html.slice(0, start), after = html.slice(end);
    if (/<(li|td|th)\b[^>]*>\s*$/.test(before)) { stray = true; continue; }
    var openDiv = /<div\b[^>]*>\s*$/.exec(before);
    var closeDiv = /^\s*(<br\s*\/?>)?\s*<\/div\s*>/.exec(after);
    if (openDiv && closeDiv) { blocks.push(html.slice(start - openDiv[0].length, end + closeDiv[0].length)); continue; }
    var prevOk = /^\s*$/.test(before) || />\s*$/.test(before);
    var nextOk = /^\s*$/.test(after) || /^\s*</.test(after);
    if (prevOk && nextOk) { blocks.push(obj); continue; }
    stray = true;
  }
  return { blocks: blocks, stray: stray };
}

function backup(id, html, env) {
  var dir = env.home + "/Library/Application Support/icloud-mac-helper/note-backups";
  var name = dir + "/" + String(id).replace(/[^A-Za-z0-9]+/g, "_").slice(-60) + "-" + env.stamp + ".html";
  return env.write(dir, name, html) ? name : null;
}

function checklistToggles(oldHtml, currentItems, newText, newItems) {
  // When the new text is the note's current Markdown with only checklist marks changed, the
  // whole change is a set of toggles: [{todo, done}] for the items whose state differs (empty
  // when nothing differs). Returns null when anything else differs, so the caller rewrites.
  if (currentItems.length !== newItems.length) return null;
  for (var i = 0; i < currentItems.length; i++) {
    if (String(currentItems[i].text).trim() !== newItems[i].text.trim()) return null;
    if (newItems[i].done !== !!currentItems[i].done && !currentItems[i].todo) return null;
  }
  var strip = function (t) {
    return String(t).split("\n").map(function (l) { return l.replace(/\s+$/, ""); }).join("\n")
      .replace(/^\n+/, "").replace(/\n+$/, "").replace(/^(\s*)- \[[ xX]\]/gm, "$1- ");
  };
  if (strip(htmlToMarkdown(oldHtml, currentItems)) !== strip(newText)) return null;
  var toggles = [];
  currentItems.forEach(function (p, j) {
    if (!!p.done !== !!newItems[j].done) toggles.push({ todo: p.todo, done: newItems[j].done });
  });
  return toggles;
}


function splitChunks(html) {
  // The top-level blocks of a note body as raw substrings: each chunk is one top-level element
  // plus whatever text (in practice the newline Notes puts between blocks) precedes the next
  // one. Concatenating the chunks gives the body back byte for byte, which is what lets a
  // section edit leave everything outside the section exactly as it was.
  var chunks = [], cur = "", hasEl = false, depth = 0;
  var re = /<!--[\s\S]*?-->|<\/?[a-zA-Z][a-zA-Z0-9]*(?:\s+[a-zA-Z-]+(?:\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>"'][^\s>]*))?)*\s*\/?>|[^<]+/g;
  var m;
  while ((m = re.exec(html)) !== null) {
    var tok = m[0];
    if (tok.charAt(0) !== "<" || tok.indexOf("<!--") === 0) { cur += tok; continue; }
    var closing = tok.charAt(1) === "/";
    var tagm = /^<\/?([a-zA-Z][a-zA-Z0-9]*)/.exec(tok);
    var tag = tagm ? tagm[1].toLowerCase() : "";
    var selfClose = /\/>$/.test(tok) || tag === "br" || tag === "hr" || tag === "img" || tag === "input" || tag === "meta" || tag === "link";
    if (!closing && depth === 0) {
      if (hasEl) { chunks.push(cur); cur = ""; hasEl = false; }
      hasEl = true;
      cur += tok;
      if (!selfClose) depth = 1;
    } else if (!closing) { cur += tok; if (!selfClose) depth++; }
    else { cur += tok; if (depth > 0) depth--; }
  }
  if (cur) chunks.push(cur);
  return chunks;
}

function chunkHeading(chunk) {
  // {level, text} when the chunk's element is a heading (an <h1>-<h3>, or a div Notes styles as
  // one — the same shapes headingLevel recognises), else null.
  var nodes = parseHtml(chunk);
  for (var i = 0; i < nodes.length; i++) {
    var node = nodes[i];
    if (node.text !== undefined) continue;
    if (node.tag === "h1" || node.tag === "h2" || node.tag === "h3") {
      return { level: node.tag === "h1" ? 1 : node.tag === "h2" ? 2 : 3, text: nodeText(node).trim() };
    }
    if (node.tag === "div") {
      var level = headingLevel(node);
      if (level) return { level: level, text: nodeText(node).trim() };
    }
    return null;
  }
  return null;
}

function chunkChecklistItems(chunk, ck) {
  // The checklist items of one chunk, matched against the bridge's items in document order
  // (the same matching listToMd does: a plain <ul> item whose text is the next bridge item).
  // ck.next advances past every item matched, in this chunk or an earlier one.
  var matched = [];
  if (!ck || !ck.items.length) return matched;
  function walkList(listNode) {
    (listNode.children || []).forEach(function (child) {
      if (child.tag === "li") {
        if (listNode.tag === "ul" && ck.next < ck.items.length) {
          var plain = (child.children || []).filter(function (c) { return c.tag !== "ul" && c.tag !== "ol"; }).map(nodeText).join("").trim();
          if (plain === ck.items[ck.next].text.trim()) { matched.push(ck.items[ck.next]); ck.next++; }
        }
        (child.children || []).forEach(function (c) { if (c.tag === "ul" || c.tag === "ol") walkList(c); });
      } else if (child.tag === "ul" || child.tag === "ol") walkList(child);
    });
  }
  (function walk(nodes) {
    nodes.forEach(function (node) {
      if (node.text !== undefined) return;
      if (node.tag === "ul" || node.tag === "ol") walkList(node);
      else if (node.children) walk(node.children);
    });
  })(parseHtml(chunk));
  return matched;
}

function update(app, a, env) {
  if (a.mode !== "append" && a.mode !== "replace" && a.mode !== "section") throw new Error("mode must be 'append', 'replace' or 'section'. Nothing was changed.");
  if (!a.text && a.mode !== "section") throw new Error("text is empty. Nothing was changed.");
  if (a.mode === "section") {
    if (!a.heading) throw new Error("a heading is required for a section edit. Nothing was changed.");
    if (a.section_action && a.section_action !== "replace" && a.section_action !== "insert") throw new Error("section_action must be 'replace' or 'insert'. Nothing was changed.");
  }
  var format = a.format || "plain";
  if (format !== "plain" && format !== "markdown") throw new Error("format must be 'plain' or 'markdown'. Nothing was changed.");
  if (a.mode === "section" && format !== "markdown") throw new Error("a section edit needs format 'markdown' (its content_hash covers the note's HTML and its headings). Read the note as markdown first. Nothing was changed.");
  var n = findNote(app, a.id);
  var title = n.name();
  if (norm(title) !== norm(a.title)) throw new Error("title does not match: this id belongs to a note titled '" + title + "'. Nothing was changed.");
  var locked;
  try { locked = n.passwordProtected() === true; } catch (e) { throw new Error("could not check whether the note is locked. Nothing was changed."); }
  if (locked) throw new Error("the note is locked, so it is never changed. Nothing was changed.");
  var folder = null;
  try { folder = n.container().name(); } catch (e2) {}
  if (folder !== null && RECENTLY_DELETED.indexOf(norm(folder)) >= 0) throw new Error("the note is in Recently Deleted. Nothing was changed.");
  var attachments;
  try { attachments = n.attachments().length; } catch (e3) { throw new Error("could not check the note for attachments. Nothing was changed."); }
  var old = String(n.body() || "");
  // Every attachment must be accounted for before anything is written: the non-table ones as the
  // blocks attachmentBlocks finds in the body, the tables by their count (in markdown mode a
  // table round-trips; plain mode refuses a table further down, as it always has).
  var carried = attachmentBlocks(old);
  if (carried.stray) throw new Error("an attachment sits inside other content, where it cannot be carried over safely, so the note is not changed. Nothing was changed.");
  var tables = (old.match(/<table[\s>]/gi) || []).length;
  var expectedAtt = typeof a.attachments_expected === "number" ? a.attachments_expected : attachments - tables;
  if ((attachments > 0 || carried.blocks.length > 0) && carried.blocks.length !== expectedAtt) {
    throw new Error("the note has " + expectedAtt + " attachment(s) to carry over, but " + carried.blocks.length + " of them could be found in its text, so it is not changed. Nothing was changed.");
  }
  // Checklist state is not in the body. The helper asks its notes bridge for the note's
  // checklist items and adds them here as checklist_current; when the argument is absent the
  // helper has no bridge (an install from before checklists) and this change works exactly as
  // it did then — except that new checklist lines are refused, since nothing could apply them.
  var ck = Array.isArray(a.checklist_current) ? a.checklist_current : null;
  var hasChecklist = !!(ck && ck.length);
  var current = format === "markdown"
    ? (hasChecklist ? contentHash(old + "\u0001" + checklistHashPart(ck)) : contentHash(old))
    : contentHash(String(n.plaintext() || ""));
  if (current !== a.expected_hash) throw new Error("the note changed since it was read (content_hash " + a.expected_hash + " is now " + current + "). Read it again first. Nothing was changed.");
  if (format === "plain" && hasChecklist) throw new Error("the note contains a checklist, which plain text cannot carry, so it is not changed. Read it as markdown to edit it. Nothing was changed.");
  if (format === "plain" && /<table[\s>]/i.test(old)) throw new Error("the note contains a table, which plain text cannot carry, so it is not changed. Read it as markdown to edit it. Nothing was changed.");
  var newItems = format === "markdown" ? markdownChecklistItems(a.text) : [];
  if (newItems.length && ck === null) throw new Error("checklists need the Mac helper's notes bridge, which was not found. Update the Mac helper. Nothing was changed.");
  var saved = backup(n.id(), old, env);
  if (!saved) throw new Error("could not save a backup of the note first. Nothing was changed.");

  if (format === "markdown" && hasChecklist && a.mode === "replace") {
    var toggles = checklistToggles(old, ck, a.text, newItems);
    if (toggles !== null) {
      // Nothing is rewritten: the helper flips these items through the bridge, and the hash
      // below already reflects their new state.
      var after = ck.map(function (p) {
        var t = toggles.filter(function (x) { return x.todo === p.todo; })[0];
        return t ? { text: p.text, checklist: true, done: t.done, todo: p.todo } : p;
      });
      var toggleText = String(n.plaintext() || "");
      var toggleResult = { id: n.id(), title: n.name(), folder: folder, mode: a.mode,
               content_hash: contentHash(old + "\u0001" + checklistHashPart(after)), backup: saved, chars: toggleText.length };
      if (toggles.length) toggleResult.bridge_set = toggles;
      return toggleResult;
    }
  }

  var html;
  var applyItems = null;   // section mode: the note's full checklist item list after the edit
  if (a.mode === "section") {
    var chunks = splitChunks(old);
    if (chunks.join("") !== old) throw new Error("the note's text could not be split into sections safely, so it is not changed. Nothing was changed.");
    var hi = -1, hLevel = 0;
    for (var ci = 1; ci < chunks.length; ci++) {   // chunk 0 is the title, never a section
      var hd = chunkHeading(chunks[ci]);
      if (hd && norm(hd.text) === norm(a.heading)) { hi = ci; hLevel = hd.level; break; }
    }
    if (hi < 0) throw new Error("the note has no section headed '" + a.heading + "'. Nothing was changed.");
    var ei = chunks.length;
    for (var cj = hi + 1; cj < chunks.length; cj++) {
      var hd2 = chunkHeading(chunks[cj]);
      if (hd2 && hd2.level <= hLevel) { ei = cj; break; }
    }
    // The section's attachment blocks, in order: the new text keeps each one with an
    // "[attachment]" line, exactly as a full replace keeps the note's.
    var sectionBlocks = [], sectionStray = false;
    for (var cb = hi + 1; cb < ei; cb++) {
      var ab = attachmentBlocks(chunks[cb]);
      if (ab.stray) sectionStray = true;
      ab.blocks.forEach(function (b) { sectionBlocks.push(b); });
    }
    if (sectionStray) throw new Error("an attachment sits inside other content in that section, where it cannot be carried over safely, so the note is not changed. Nothing was changed.");
    var generated = markdownToHtml(a.text || "");
    var usedS = 0, missingS = false;
    generated = generated.replace(/<div>\[attachment\]<\/div>/g, function () {
      if (usedS < sectionBlocks.length) return sectionBlocks[usedS++];
      missingS = true; return "";
    });
    if (missingS || usedS !== sectionBlocks.length) {
      throw new Error("that section has " + sectionBlocks.length + " attachment(s), so the new text needs exactly that many '[attachment]' lines; it has " + ((a.text || "").split("\n").filter(function (l) { return l.trim() === "[attachment]"; }).length) + ". Nothing was changed.");
    }
    // Checklist items before, inside and after the section, so the bridge can be handed the
    // note's whole list after the edit (a body write drops every checklist style, as a full
    // replace does; the helper puts them all back and undoes the change if it cannot).
    if (ck !== null) {
      var state = { items: ck, next: 0 };
      var beforeItems = [], sectionItems = [], afterItems = [];
      for (var cc = 0; cc < chunks.length; cc++) {
        var got = chunkChecklistItems(chunks[cc], state).map(function (p) { return { text: p.text, done: !!p.done }; });
        if (cc <= hi) beforeItems = beforeItems.concat(got);
        else if (cc < ei) sectionItems = sectionItems.concat(got);
        else afterItems = afterItems.concat(got);
      }
      applyItems = (a.section_action === "insert")
        ? beforeItems.concat(sectionItems).concat(newItems).concat(afterItems)
        : beforeItems.concat(newItems).concat(afterItems);
    }
    var head = chunks.slice(0, hi + 1).join("");
    var tail = chunks.slice(ei).join("");
    html = (a.section_action === "insert")
      ? head + chunks.slice(hi + 1, ei).join("") + generated + tail
      : head + generated + tail;
  } else if (a.mode === "append") {
    // The old body goes in verbatim, attachments and all, so nothing moves. An "[attachment]"
    // line in the added Markdown would have nothing to point at (the attachments are already in
    // the note, in their places), so it is refused rather than written as if it were one.
    var added = format === "markdown" ? markdownToHtml(a.text) : textHtml(a.text);
    if (format === "markdown" && carried.blocks.length && added.indexOf("<div>[attachment]</div>") >= 0) {
      throw new Error("the added text has an '[attachment]' line, but an append keeps the note's attachments where they are; replace the note's text to move them. Nothing was changed.");
    }
    html = old + (format === "markdown" ? "<div><br></div>" : "") + added;
  } else if (format === "markdown") {
    html = "<h1>" + esc(title) + "</h1>" + markdownToHtml(a.text);
    // Each "[attachment]" line — what note_read returns for an attachment — takes the next
    // carried block, in order; blocks the text never mentions go at the end, in order, so every
    // attachment is in the new body exactly once.
    var used = 0, missing = false;
    html = html.replace(/<div>\[attachment\]<\/div>/g, function () {
      if (used < carried.blocks.length) return carried.blocks[used++];
      missing = true; return "";
    });
    if (missing) throw new Error("the text has more '[attachment]' lines than the note has attachments (" + carried.blocks.length + "), so it is not changed. Nothing was changed.");
    while (used < carried.blocks.length) html += carried.blocks[used++];
  } else {
    // Plain text has no "[attachment]" lines: the blocks go at the end, in order.
    html = "<h1>" + esc(title) + "</h1>" + textHtml(a.text) + carried.blocks.join("");
  }
  n.body = html;
  if (carried.blocks.length) {
    // Count the blocks in what Notes made of the new body: a shortfall means the rewrite would
    // lose an attachment, so the old body goes back and the change is reported as not made.
    var afterBlocks = attachmentBlocks(String(n.body() || ""));
    if (afterBlocks.stray || afterBlocks.blocks.length !== carried.blocks.length) {
      n.body = old;
      var restored = attachmentBlocks(String(n.body() || ""));
      if (!restored.stray && restored.blocks.length === carried.blocks.length) {
        throw new Error("Notes did not keep the note's " + carried.blocks.length + " attachment(s) through the rewrite, so the old text was put back. Nothing was changed.");
      }
      throw new Error("Notes did not keep the note's attachment(s) through the rewrite, and putting the old text back did not bring them back either; the old text is saved in the backup at " + saved + ", and the note may have lost an attachment.");
    }
  }
  var afterText = String(n.plaintext() || "");
  var result = { id: n.id(), title: n.name(), folder: folder, mode: a.mode, backup: saved, chars: afterText.length };
  if (a.mode === "section") result.heading = a.heading;
  if (carried.blocks.length) result.attachments_preserved = carried.blocks.length;
  if (ck !== null && (hasChecklist || newItems.length || applyItems !== null)) {
    // The rewrite dropped every checklist style (they are not in the HTML). The helper puts
    // the items back through the bridge — on an append the note's existing items keep their
    // state and the new text's items are added — and refreshes content_hash from a read once
    // it has, since the new items' todo ids are the bridge's to assign. If the items cannot
    // be put back, the helper restores the backup and reports the change as not made.
    result.bridge_apply = applyItems !== null ? applyItems : (a.mode === "append" ? ck.map(function (p) { return { text: p.text, done: !!p.done }; }) : []).concat(newItems);
    result.checklist_old = ck.map(function (p) { return { text: p.text, done: !!p.done }; });
  } else {
    result.content_hash = format === "markdown" ? contentHash(String(n.body() || "")) : contentHash(afterText);
  }
  return result;
}

function run(argv) {
  var a = JSON.parse(argv[0]);
  ObjC.import("Foundation");
  var env = {
    home: ObjC.unwrap($.NSHomeDirectory()),
    stamp: new Date().toISOString().replace(/[-:]/g, "").replace(/\..*/, ""),
    write: function (dir, path, text) {
      $.NSFileManager.defaultManager.createDirectoryAtPathWithIntermediateDirectoriesAttributesError(dir, true, $({ NSFilePosixPermissions: 448 }), null);
      return $.NSString.alloc.initWithUTF8String(text).writeToFileAtomicallyEncodingError(path, true, $.NSUTF8StringEncoding, null);
    }
  };
  return JSON.stringify(update(Application('Notes'), a, env));
}
