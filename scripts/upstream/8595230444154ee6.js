// Omit feed entries with observed live/effect/ad signatures or a game marker.
// Unknown wire formats and malformed messages are left unchanged.
function readVarint(buf, pos, numeric) {
  let value = 0, factor = 1;
  for (let i = 0; i < 10; i++) {
    if (pos >= buf.length) throw new Error('truncated varint');
    const b = buf[pos++];
    if (numeric) { value += (b & 127) * factor; factor *= 128; }
    if (!(b & 128)) {
      if (numeric && !Number.isSafeInteger(value)) throw new Error('large varint');
      return [value, pos];
    }
  }
  throw new Error('invalid varint');
}
function fields(buf) {
  const out = []; let p = 0;
  while (p < buf.length) {
    const start = p; let key; [key, p] = readVarint(buf, p, true);
    const number = Math.floor(key / 8), wire = key % 8;
    if (!number) throw new Error('invalid field');
    let begin = p, end = p;
    if (wire === 0) { [, p] = readVarint(buf, p, false); end = p; }
    else if (wire === 1 || wire === 5) { p += wire === 1 ? 8 : 4; end = p; }
    else if (wire === 2) {
      let length; [length, p] = readVarint(buf, p, true); begin = p; p += length; end = p;
    } else throw new Error('unsupported wire type');
    if (p > buf.length) throw new Error('truncated field');
    out.push({number, wire, start, end: p, begin, valueEnd: end});
  }
  return out;
}
function containsBytes(buf, pattern) {
  outer: for (let i = 0; i <= buf.length - pattern.length; i++) {
    for (let j = 0; j < pattern.length; j++) if (buf[i + j] !== pattern[j]) continue outer;
    return true;
  }
  return false;
}
function containsAsciiIgnoreCase(buf, word) {
  outer: for (let i = 0; i <= buf.length - word.length; i++) {
    for (let j = 0; j < word.length; j++) {
      let c = buf[i + j];
      if (c >= 65 && c <= 90) c += 32;
      if (c !== word.charCodeAt(j)) continue outer;
    }
    return true;
  }
  return false;
}
// Examine structured action labels, not captions, comments, or arbitrary text.
function sameShotAction(value, button, depth) {
  if (!value || typeof value !== 'object' || depth > 8) return false;
  for (const key of Object.keys(value)) {
    const item = value[key], name = key.replace(/_/g, '').toLowerCase();
    const labelKey = /^(button|btn|cta)(text|title|label)$/.test(name) ||
      (button && /^(text|title|label)$/.test(name));
    if (labelKey && typeof item === 'string' &&
        /^(拍同款|拍摄同款|一键拍同款|去拍同款)$/.test(item.trim())) return true;
    if (sameShotAction(item, /^(button|btn|cta)(info|list)?$/.test(name) ||
        (button && Array.isArray(value)), depth + 1)) return true;
  }
  return false;
}
function parseJsonBytes(buf) {
  // Loon's JavaScript runtime need not provide TextDecoder.
  try {
    const json = decodeURIComponent(Array.from(buf, b => '%' + ('0' + b.toString(16)).slice(-2)).join(''));
    return JSON.parse(json);
  } catch (_) { return null; }
}
function componentHasAction(buf, depth) {
  if (!buf.length || buf.length > 65536) return false;
  if (buf[0] === 123 || buf[0] === 91) {
    return sameShotAction(parseJsonBytes(buf), false, 0);
  }
  if (!depth) return false;
  try {
    return fields(buf).some(f => f.wire === 2 &&
      componentHasAction(buf.subarray(f.begin, f.valueEnd), depth - 1));
  } catch (_) { return false; }
}
function filterFeed(input) {
  const buf = input instanceof Uint8Array ? input : new Uint8Array(input);
  const parts = fields(buf), keep = []; let removed = 0, size = 0;
  for (const part of parts) {
    let drop = false;
    if (part.number === 5 && part.wire === 2) {
      const entry = buf.subarray(part.begin, part.valueEnd);
      const inner = fields(entry);
      const has = n => inner.some(f => f.number === n && f.wire === 2);
      const blockedGame = [233, 187, 145, 230, 180, 158, 229, 133, 165, 228, 190, 181];
      const gameMarkers = ['microgame', 'minigame', 'micro_game', 'mini_game'];
      const gameCard = inner.some(f => f.wire === 2 && (f.number === 72 || f.number === 121 || f.number === 1030) && gameMarkers.some(marker => containsAsciiIgnoreCase(entry.subarray(f.begin, f.valueEnd), marker)));
      const liveCard = has(126) && !has(218);
      const effectCard = has(415) || inner.some(f => f.wire === 2 &&
        (f.number === 72 || f.number === 121 || f.number === 1030) &&
        componentHasAction(entry.subarray(f.begin, f.valueEnd), 2));
      const adCard = (has(238) && !has(218)) || inner.some(f => {
        if (f.number !== 70 || f.wire !== 2) return false;
        const meta = parseJsonBytes(entry.subarray(f.begin, f.valueEnd));
        return meta && meta.ad_data && meta.ad_data.is_ads === true;
      });
      drop = liveCard || effectCard || adCard || gameCard || containsBytes(entry, blockedGame);
    }
    if (drop) { removed++; continue; }
    keep.push(part); size += part.end - part.start;
  }
  if (!removed) return {body: buf, removed: 0};
  const output = new Uint8Array(size); let offset = 0;
  for (const part of keep) { const slice = buf.subarray(part.start, part.end); output.set(slice, offset); offset += slice.length; }
  return {body: output, removed};
}
if (typeof module !== 'undefined') module.exports = {filterFeed};
if (typeof $done !== 'undefined') {
  try {
    const result = filterFeed($response.body);
    if (result.removed) $done({body: result.body}); else $done({});
  } catch (_) { $done({}); }
}
