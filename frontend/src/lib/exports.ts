import type { StyleBlock } from "../api/types";

/** Exports of a rewritten Markdown document, built from its blocks (no dependencies). */

export const INLINE_MARKDOWN = /\*\*([^*]+)\*\*|`([^`]+)`|\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g;

function isRegexWhitespace(code: number, text: string, pos: number): boolean {
  return (
    code === 32 ||
    code === 9 ||
    code === 10 ||
    code === 13 ||
    code === 12 ||
    code === 11 ||
    (code >= 160 && /\s/.test(text[pos]!))
  );
}

export interface InlineHandlers {
  onText: (value: string, start: number) => void;
  onBold: (value: string, start: number) => void;
  onCode: (value: string, start: number) => void;
  onLink: (label: string, url: string, start: number) => void;
}

/** Single-pass O(N) inline Markdown scanner matching INLINE_MARKDOWN semantics exactly without
 *  regex backtracking. Caches next-delimiter indices and failure watermarks so each character is
 *  inspected a bounded number of times even on adversarial 50k+ unclosed inputs. */
export function scanInlineMarkdown(text: string, handlers: InlineHandlers): void {
  const n = text.length;
  let i = 0;
  let textStart = 0;
  let boldSkipUntil = 0;
  let codeSkipUntil = 0;
  let linkSkipUntil = 0;
  let cachedCloseBracket = -1;
  // Half-open interval [noParenStart, noParenEnd) proven to contain neither `)` nor `\s`.
  let noParenStart = -1;
  let noParenEnd = -1;

  const flushText = (end: number) => {
    if (end > textStart) handlers.onText(text.slice(textStart, end), textStart);
  };

  while (i < n) {
    const ch = text.charCodeAt(i);

    if (ch === 42 /* * */ && i >= boldSkipUntil && i + 1 < n && text.charCodeAt(i + 1) === 42) {
      const close = text.indexOf("*", i + 2);
      if (close === -1) {
        boldSkipUntil = n;
      } else if (close > i + 2) {
        if (close + 1 < n && text.charCodeAt(close + 1) === 42) {
          flushText(i);
          handlers.onBold(text.slice(i + 2, close), i);
          i = close + 2;
          textStart = i;
          continue;
        }
        // Any ** before `close` hits the same lone `*`, so bold cannot start until after `close`.
        boldSkipUntil = close + 1;
      }
      i += 1;
      continue;
    }

    if (ch === 96 /* ` */ && i >= codeSkipUntil) {
      const close = text.indexOf("`", i + 1);
      if (close === -1) {
        codeSkipUntil = n;
      } else if (close > i + 1) {
        flushText(i);
        handlers.onCode(text.slice(i + 1, close), i);
        i = close + 1;
        textStart = i;
        continue;
      }
      i += 1;
      continue;
    }

    if (ch === 91 /* [ */ && i >= linkSkipUntil) {
      if (cachedCloseBracket <= i) {
        cachedCloseBracket = text.indexOf("]", i + 1);
      }
      const close = cachedCloseBracket;
      if (close === -1) {
        linkSkipUntil = n;
      } else if (close > i + 1) {
        if (close + 2 < n && text.charCodeAt(close + 1) === 40 /* ( */) {
          const urlStart = close + 2;
          const isHttps = text.startsWith("https://", urlStart);
          const isHttp = !isHttps && text.startsWith("http://", urlStart);
          if (isHttps || isHttp) {
            const minEnd = urlStart + (isHttps ? 8 : 7);
            if (!(minEnd >= noParenStart && minEnd < noParenEnd)) {
              let p = minEnd;
              while (p < n) {
                const uc = text.charCodeAt(p);
                if (uc === 41 /* ) */ || isRegexWhitespace(uc, text, p)) break;
                p += 1;
              }
              if (p < n && text.charCodeAt(p) === 41) {
                if (p > minEnd) {
                  flushText(i);
                  handlers.onLink(text.slice(i + 1, close), text.slice(urlStart, p), i);
                  i = p + 1;
                  textStart = i;
                  continue;
                }
              } else {
                // Every position in [minEnd, p) has neither `)` nor `\s`, so any URL starting here
                // hits the same EOF or whitespace before closing.
                noParenStart = minEnd;
                noParenEnd = p;
                if (p === n) linkSkipUntil = n;
              }
            }
          }
        }
        // Any `[` before `close` stops at the same `]`, so skip checking links until after `close`.
        if (linkSkipUntil < close + 1) linkSkipUntil = close + 1;
      }
      i += 1;
      continue;
    }

    i += 1;
  }

  flushText(n);
}

/** Markdown inline marks removed: **bold** -> bold, `code` -> code, [text](url) -> text (url). */
export function plainInline(text: string): string {
  const parts: string[] = [];
  scanInlineMarkdown(text, {
    onText: (value) => parts.push(value),
    onBold: (value) => parts.push(value),
    onCode: (value) => parts.push(value),
    onLink: (label, url) => parts.push(`${label} (${url})`),
  });
  return parts.length === 1 ? parts[0]! : parts.join("");
}

function itemMarker(prefix: string): string {
  const trimmed = prefix.trim();
  return /^\d/.test(trimmed) ? `${trimmed} ` : "• ";
}

export function toPlainText(blocks: StyleBlock[]): string {
  return blocks
    .map((b) => {
      switch (b.kind) {
        case "heading":
        case "paragraph":
          return plainInline(b.text);
        case "item":
          return " ".repeat(b.prefix.length - b.prefix.trimStart().length) + itemMarker(b.prefix) + plainInline(b.text);
        case "quote":
          return b.text.replace(/^\s*>\s?/, "");
        case "blank":
          return "";
        default:
          return b.text;
      }
    })
    .join("\n");
}

const xml = (s: string) => s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
const MONO = '<w:rFonts w:ascii="Consolas" w:hAnsi="Consolas"/>';

function run(text: string, props = ""): string {
  return `<w:r>${props ? `<w:rPr>${props}</w:rPr>` : ""}<w:t xml:space="preserve">${xml(text)}</w:t></w:r>`;
}

/** Runs for a line, with **bold** and `code` kept as formatting. */
function runs(text: string, base = ""): string {
  const parts: string[] = [];
  const boldProps = `${base}<w:b/>`;
  const codeProps = base + MONO;
  scanInlineMarkdown(text, {
    onText: (value) => parts.push(run(value, base)),
    onBold: (value) => parts.push(run(value, boldProps)),
    onCode: (value) => parts.push(run(value, codeProps)),
    onLink: (label, url) => parts.push(run(`${label} (${url})`, base)),
  });
  return parts.join("");
}

const para = (content: string, props = "") => `<w:p>${props ? `<w:pPr>${props}</w:pPr>` : ""}${content}</w:p>`;
const HEADING_SIZES = [40, 32, 28, 26, 24, 24];

export function toDocumentXml(blocks: StyleBlock[]): string {
  const body = blocks
    .filter((b) => b.kind !== "blank")
    .map((b) => {
      switch (b.kind) {
        case "heading": {
          const level = Math.min(Math.max(b.prefix.split("#").length - 1, 1), 6);
          return para(runs(b.text, `<w:b/><w:sz w:val="${HEADING_SIZES[level - 1]}"/>`), '<w:spacing w:before="240"/>');
        }
        case "item":
          return para(run(itemMarker(b.prefix)) + runs(b.text), '<w:ind w:left="360" w:hanging="360"/>');
        case "quote":
          return para(runs(b.text.replace(/^\s*>\s?/, ""), "<w:i/>"), '<w:ind w:left="720"/>');
        case "verbatim":
          return b.text
            .split("\n")
            .map((line) => para(run(line, MONO)))
            .join("");
        default:
          return para(runs(b.text));
      }
    })
    .join("");
  return (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>' +
    '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>' +
    body +
    "<w:sectPr/></w:body></w:document>"
  );
}

const CRC_TABLE = Array.from({ length: 256 }, (_, n) => {
  let c = n;
  for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
  return c >>> 0;
});

export function crc32(data: Uint8Array): number {
  let c = 0xffffffff;
  for (const byte of data) c = (CRC_TABLE[(c ^ byte) & 0xff] ?? 0) ^ (c >>> 8);
  return (c ^ 0xffffffff) >>> 0;
}

/** A ZIP archive with stored (uncompressed) entries: enough for a .docx package. */
export function zip(files: { name: string; data: string }[]): Uint8Array<ArrayBuffer> {
  const encoder = new TextEncoder();
  const parts: Uint8Array[] = [];
  const central: Uint8Array[] = [];
  let offset = 0;
  for (const file of files) {
    const name = encoder.encode(file.name);
    const data = encoder.encode(file.data);
    const crc = crc32(data);
    const local = new DataView(new ArrayBuffer(30));
    local.setUint32(0, 0x04034b50, true);
    local.setUint16(4, 20, true);
    local.setUint16(12, 0x21, true); // date 1980-01-01, time 00:00
    local.setUint32(14, crc, true);
    local.setUint32(18, data.length, true);
    local.setUint32(22, data.length, true);
    local.setUint16(26, name.length, true);
    const header = new DataView(new ArrayBuffer(46));
    header.setUint32(0, 0x02014b50, true);
    header.setUint16(4, 20, true);
    header.setUint16(6, 20, true);
    header.setUint16(14, 0x21, true);
    header.setUint32(16, crc, true);
    header.setUint32(20, data.length, true);
    header.setUint32(24, data.length, true);
    header.setUint16(28, name.length, true);
    header.setUint32(42, offset, true);
    parts.push(new Uint8Array(local.buffer), name, data);
    central.push(new Uint8Array(header.buffer), name);
    offset += 30 + name.length + data.length;
  }
  const centralSize = central.reduce((n, c) => n + c.length, 0);
  const end = new DataView(new ArrayBuffer(22));
  end.setUint32(0, 0x06054b50, true);
  end.setUint16(8, files.length, true);
  end.setUint16(10, files.length, true);
  end.setUint32(12, centralSize, true);
  end.setUint32(16, offset, true);
  const all = [...parts, ...central, new Uint8Array(end.buffer)];
  const out = new Uint8Array(all.reduce((n, p) => n + p.length, 0));
  let at = 0;
  for (const p of all) {
    out.set(p, at);
    at += p.length;
  }
  return out;
}

export const DOCX_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document";

export function docxBytes(blocks: StyleBlock[]): Uint8Array<ArrayBuffer> {
  return zip([
    {
      name: "[Content_Types].xml",
      data:
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>' +
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">' +
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>' +
        '<Default Extension="xml" ContentType="application/xml"/>' +
        '<Override PartName="/word/document.xml" ' +
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>',
    },
    {
      name: "_rels/.rels",
      data:
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>' +
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">' +
        '<Relationship Id="rId1" ' +
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" ' +
        'Target="word/document.xml"/></Relationships>',
    },
    { name: "word/document.xml", data: toDocumentXml(blocks) },
  ]);
}
