// Read one note found by id. Arguments: id, max_chars (default 30000), format ("plain" or "markdown").
// Locked notes are reported, never read.
// Plain (default): the note as plain text, content_hash over that text.
// Markdown: the note as Markdown (headings, lists, tables, bold/italic, links, code) parsed from the
// note's stored HTML, without the title line (the title is returned separately); content_hash is over
// the stored HTML, so a note that changed since it was read is never overwritten. Formatting Markdown
// cannot show (colours, fonts, alignment) is not returned. Attachments come back as [attachment].
// Checklists: a checklist is a plain list in the HTML, so its state lives in Notes' private data
// model, where this script cannot see it. The helper asks its notes bridge for the note's
// checklist items and hands them to this script as the "checklist" argument (it is added by the
// helper itself, never by a caller). When it is there, matching list items come back as
// "- [ ]" / "- [x]" and the content_hash also covers each item's todo id and done state, so
// ticking an item changes the hash like any other edit. Without it a checklist reads as a plain
// bulleted list, exactly as before.
// FNV-1a: note_update refuses to change a note whose hash no longer matches.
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

function findNote(app, id) {
  var n = app.notes.byId(id);
  try { n.id(); return n; } catch (e) {}
  var folders = app.folders();                                       // fall back to a per-folder lookup
  for (var i = 0; i < folders.length; i++) {
    var c = folders[i].notes.byId(id);
    try { c.id(); return c; } catch (e2) {}
  }
  throw new Error("note not found (-1728)");
}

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

function readNote(app, a) {
  var format = a.format || "plain";
  if (format !== "plain" && format !== "markdown") throw new Error("format must be 'plain' or 'markdown'. Nothing was read.");
  var n = findNote(app, a.id);
  var folder = null;
  try { folder = n.container().name(); } catch (e) {}
  var c = n.creationDate(), m = n.modificationDate();
  var head = { id: n.id(), title: n.name(), folder: folder, created: c ? c.toISOString() : null, modified: m ? m.toISOString() : null, format: format };
  var locked;                                                        // fail closed: unknown counts as locked
  try { locked = n.passwordProtected() === true; } catch (e3) { locked = true; }
  if (locked) { head.locked = true; head.text = ""; head.truncated = false; return head; }
  var max = a.max_chars || 30000;
  var text, hash;
  if (format === "markdown") {
    var body = String(n.body() || "");
    var items = Array.isArray(a.checklist) && a.checklist.length ? a.checklist : null;
    text = htmlToMarkdown(body, items);
    hash = items ? contentHash(body + "\u0001" + checklistHashPart(items)) : contentHash(body);
    if (items) head.has_checklist = true;
  } else {
    text = String(n.plaintext() || "");
    hash = contentHash(text);                                        // of the whole text, before any truncation
  }
  head.locked = false;
  head.content_hash = hash;
  head.truncated = text.length > max;
  head.text = head.truncated ? text.substring(0, max) : text;
  return head;
}

function run(argv) {
  var a = JSON.parse(argv[0]);
  return JSON.stringify(readNote(Application('Notes'), a));
}
