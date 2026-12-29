// The app can fetch player data and ads through googlevideo.com/initplayback, on the
// same hosts as the video. Its keys arrive in youtubei API responses. Replace them with
// an expired, disabled config so the app uses /player, without decrypting any video.

// responseContext > globalConfigGroup > hotConfigGroup > mediaHotConfig > onesieHotConfig
const ONESIE_CONFIG = [1, 16, 7, 138536474, 146311580];
const HOT_HASH = [1, 16, 4];
// keyExpiresInSeconds = 0, useHotConfigToCreateOnesieRequest = false
const DISABLED = Uint8Array.of(0x18, 0, 0xf0, 0x01, 0);
// The app ignores a changed config with a known hash. Mark the hash with an unknown field.
const MARK = [0x98, 0x06, 0x01];
const BASE64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

// Replace the field at path and keep every other byte. Return null if it is absent.
function replaceField(message, path, replace) {
  const chunks = [];
  let offset = 0;
  let copied = 0;
  const varint = () => {
    let value = 0;
    for (let scale = 1; ; scale *= 128) {
      if (offset >= message.length) throw new RangeError("truncated message");
      const byte = message[offset++];
      value += (byte & 127) * scale;
      if (byte < 128) return value;
    }
  };
  while (offset < message.length) {
    const key = varint();
    const lengthAt = offset;
    const type = key % 8;
    if (type === 0) varint();
    else if (type === 1) offset += 8;
    else if (type === 5) offset += 4;
    else if (type === 2) {
      const length = varint();
      const start = offset;
      offset += length;
      if (offset <= message.length && Math.floor(key / 8) === path[0]) {
        const field = message.subarray(start, offset);
        const value = path.length > 1 ? replaceField(field, path.slice(1), replace) : replace(field);
        if (value) {
          chunks.push(message.subarray(copied, lengthAt), encodeVarint(value.length), value);
          copied = offset;
        }
      }
    } else throw new TypeError("unsupported wire type");
    if (offset > message.length) throw new RangeError("truncated message");
  }
  if (!chunks.length) return null;
  chunks.push(message.subarray(copied));
  const result = new Uint8Array(chunks.reduce((size, chunk) => size + chunk.length, 0));
  let position = 0;
  for (const chunk of chunks) {
    result.set(chunk, position);
    position += chunk.length;
  }
  return result;
}

function encodeVarint(value) {
  const bytes = [];
  for (; value > 127; value = Math.floor(value / 128)) bytes.push((value % 128) | 128);
  return Uint8Array.of(...bytes, value);
}

function decodeBase64(text) {
  const bytes = [];
  let bits = 0;
  let count = 0;
  for (const char of text.replace(/=+$/, "").replace(/-/g, "+").replace(/_/g, "/")) {
    const digit = BASE64.indexOf(char);
    if (digit < 0) return null;
    bits = ((bits << 6) | digit) & 0xffff;
    count += 6;
    if (count >= 8) {
      count -= 8;
      bytes.push((bits >> count) & 255);
    }
  }
  return bytes;
}

// Keep the alphabet and padding style of the original hash.
function encodeBase64(bytes, original) {
  let text = "";
  for (let i = 0; i < bytes.length; i += 3) {
    const group = (bytes[i] << 16) | ((bytes[i + 1] || 0) << 8) | (bytes[i + 2] || 0);
    const digits = [18, 12, 6, 0].map(shift => BASE64[(group >> shift) & 63]).join("");
    text += digits.slice(0, Math.min(4, bytes.length - i + 1));
  }
  if (/[-_]/.test(original)) text = text.replace(/\+/g, "-").replace(/\//g, "_");
  return original.endsWith("=") ? text.padEnd(Math.ceil(text.length / 4) * 4, "=") : text;
}

const isMarked = bytes => MARK.every((byte, i) => bytes[bytes.length - MARK.length + i] === byte);

function markHash(field) {
  const hash = String.fromCharCode(...field);
  const bytes = decodeBase64(hash);
  if (!bytes || !bytes.length || isMarked(bytes)) return null;
  return Uint8Array.from(encodeBase64([...bytes, ...MARK], hash), char => char.charCodeAt(0));
}

function originalHash(hash) {
  const bytes = decodeBase64(hash);
  return bytes && isMarked(bytes) ? encodeBase64(bytes.slice(0, -MARK.length), hash) : null;
}

function disableInitPlayback(body, url) {
  if (!ArrayBuffer.isView(body)) return null;
  // get_watch wraps the player and next responses in contents.
  const contexts = /\/get_watch(?:\?|$)/.test(url) ? [[1, 2], [1, 3]] : [[]];
  let result = null;
  try {
    for (const context of contexts) {
      result = replaceField(result || body, [...context, ...ONESIE_CONFIG], () => DISABLED) || result;
      result = replaceField(result || body, [...context, ...HOT_HASH], markHash) || result;
    }
  } catch (error) {
    console.log("YouTube playback config: " + error);
    return null;
  }
  return result;
}

// Entry point. The adapted ad filter includes only the code above.
if (typeof $response !== "undefined") {
  const body = disableInitPlayback($response.body, $request.url);
  $done(body ? { body } : {});
} else {
  // Without a hash the server sends the whole config again. Only ask for that on
  // endpoints whose responses this module rewrites.
  const rewritten = /\/v1\/(?:browse|next|player|search|reel\/reel_watch_sequence|guide|account\/get_setting|log_event|config)(?:\?|$)/;
  const headers = { ...$request.headers };
  const name = Object.keys(headers).find(key => key.toLowerCase() === "x-youtube-hot-hash-data");
  const original = name && originalHash(headers[name]);
  if (original) headers[name] = original;
  else if (name && rewritten.test($request.url)) delete headers[name];
  $done(name ? { headers } : {});
}
