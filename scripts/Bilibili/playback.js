// All Surge entry points share classification, expiry and network state. Only the
// probe job and an explicit check in either panel may initiate external requests.
const PREFIX = "SelfSurge.BiliPlayback.";
const MINUTE = 60000;
const CACHE = 30 * MINUTE;
const COOLDOWN = 5 * MINUTE;
const SAMPLE = 7 * MINUTE; // One non-waking six-minute cron interval plus slack.
const KINDS = ["vod", "live"];
const REGIONS = { overseas: "海外", hk: "香港", cn: "中国大陆" };
const DURATIONS = [15, 30, 60, 120];

function read(key) {
  const value = $persistentStore.read(PREFIX + key);
  try {
    return value ? JSON.parse(value) : null;
  } catch {
    return null;
  }
}

function write(key, value) {
  return $persistentStore.write(value == null ? null : JSON.stringify(value), PREFIX + key);
}

function network() {
  const { wifi, v4, v6 } = $network;
  const interfaces = [v4?.primaryInterface, v6?.primaryInterface].filter(Boolean);
  const onWifi = interfaces.length ? interfaces.every(name => name === "en0") : !!wifi?.ssid;
  const selections = $surge.selectGroupDetails?.()?.decisions || {};
  // Keep no raw network identifiers or policy names in the cache.
  const identity = JSON.stringify([
    read("generation"), interfaces, wifi?.ssid, wifi?.bssid, v4?.primaryRouter,
    Object.keys(selections).sort().map(key => [key, selections[key]]),
  ]);
  let id = 0;
  for (let i = 0; i < identity.length; i++) id = (Math.imul(id, 31) + identity.charCodeAt(i)) | 0;
  return { id, onWifi };
}

function cached(net, key) {
  const item = read(key);
  if (!item) return null;
  if (item.until > Date.now() && item.net === net.id) return item;
  write(key, null);
  return null;
}

function save(net, key, data, lifetime) {
  const now = Date.now();
  return write(key, { ...data, net: net.id, at: now, until: now + lifetime });
}

function resetNetwork() {
  write("generation", Date.now());
  for (const key of ["geo", "kick", "running", "vod", "live", "vodSample", "liveSample",
    "vodRank", "liveRank", "vodOverride", "liveOverride"]) write(key, null);
}

// Third-party domains are only classified inside a Bilibili manifest.
const PEER = /(?:^|\.)(?:mcdn\.bilivideo\.(?:com|cn|net)|szbdyd\.com|nexusedgeio\.com|ahdohpiechei\.com|mountaintoys\.cn|bvmlt\.top|yirujs\.com)$/;
const PEER_PORT = /^(?:4480|4483|8000|8082|9102|9305)$/;

function media(raw, format) {
  if (typeof raw !== "string" || !/^(?:https?:)?\/\//i.test(raw)) return {};
  let url;
  try {
    url = new URL(raw, "https://www.bilibili.com");
  } catch {
    return {};
  }
  const host = url.hostname.toLowerCase().replace(/\.$/, "");
  const bili = /\.bilivideo\.(?:com|net|cn)$/.test(host);
  const ip = /^\d+\.\d+\.\d+\.\d+$/.test(host) || host.startsWith("[");
  if (PEER.test(host) || (bili && /pcdn|^upos-.*-302|^upos-sz-mirror14b\./.test(host)) ||
      /pcdn.*\.biliapi\.net$/.test(host) || url.searchParams.has("xy_usource") ||
      /^(?:mcdn|pcdn|p2p)$/i.test(url.searchParams.get("os")) ||
      (ip && (/^\/v\d+\/resource\//.test(url.pathname) || PEER_PORT.test(url.port)))) {
    return { peer: true };
  }

  const akamai = /^upos-[a-z0-9-]+\.akamaized\.net$/.test(host);
  const official = akamai || /^(?:upos-|cn-|d\d+--|[a-z0-9-]*gotcha)[a-z0-9-]*\.bilivideo\.(?:com|net|cn)$/.test(host);
  if (!official || url.username || url.password || url.port) return {};
  let region;
  if (akamai || /(?:ov|bstar1)\.|--ov-/.test(host)) region = "overseas";
  else if (/^(?:cn-hk-|d\d+--(?:cn-)?hk-)/.test(host)) region = "hk";
  else if (/^(?:cn-|upos-|d\d+--cn-)/.test(host)) region = "cn";

  const tokenExpiry = /(?:^|~)exp=(\d+)(?:~|$)/.exec(url.searchParams.get("hdnts"));
  const deadline = Math.min(...[url.searchParams.get("deadline"), url.searchParams.get("expires"),
    tokenExpiry?.[1]].map(seconds => Number(seconds) * 1000).filter(time => time > 0));
  const route = format ? host + "/" + format : host;
  return { host, route, region, path: url.pathname, url: raw, deadline };
}

function tier(entry, country, target) {
  if (target && (target === entry.region || target === entry.host)) return -1;
  if (!country) return 0;
  if (!entry.region) return 3;
  if (entry.region === "hk") return 1;
  return entry.region === (country === "CN" ? "cn" : "overseas") ? 0 : 2;
}

// Keep one video track or one playlist pair per HLS format. CDN aliases are
// compared only when the server offered both on the same representation.
function sampleFor(choices, format, country) {
  const hosts = new Set();
  const urls = [];
  const limit = format ? 2 : 3;
  const counts = {};
  let path;
  let until = Date.now() + SAMPLE;
  for (const entry of choices) {
    if (!entry.region || !/^https?:\/\/[a-z0-9.-]+\//i.test(entry.url) || entry.url.length > 8192 ||
        hosts.has(entry.host) || entry.deadline <= Date.now() + 30000) continue;
    if (format) {
      if (!/\.m3u8$/.test(entry.path)) continue;
    } else if (!/^\/upgcxcode\/.*\.m4s$/.test(entry.path) || (path && path !== entry.path)) continue;
    // On a cold start the worker will learn the exit country after this call.
    // Keep room for domestic mirrors even if they are last in the manifest.
    if (counts[entry.region] === limit) continue;
    counts[entry.region] = (counts[entry.region] || 0) + 1;
    path = entry.path;
    hosts.add(entry.host);
    urls.push(entry.url);
    until = Math.min(until, entry.deadline - 15000);
    if (country && urls.length === limit) break;
  }
  if (urls.length >= (format ? 1 : 2)) return { format, urls, until };
}

function manifest(net, kind) {
  const geo = cached(net, "geo");
  const country = geo?.country;
  const rank = cached(net, kind + "Rank");
  const scores = country && rank?.country === country ? rank.scores : {};
  const target = cached(net, kind + "Override")?.target;
  const hosts = new Map();
  const now = Date.now();
  let blocked = 0;
  let primary;
  const samples = new Map();
  const health = new Map();

  function priority(entry) {
    if (entry.deadline <= now) return 5;
    if (scores[entry.route] === -1) return 4;
    return tier(entry, country, target);
  }

  // Keep the original URL (or whole live url_info record) attached to its signature.
  function choose(items, getUrl, probe = false, format = "") {
    const choices = [];
    for (const item of items) {
      const entry = media(getUrl(item), format);
      if (entry.peer) {
        blocked++;
        continue;
      }
      if (format) {
        if (entry.host && item.stream_ttl > 0) {
          entry.deadline = Math.min(entry.deadline, Date.now() + item.stream_ttl * 1000);
        }
        health.set(format, Math.max(health.get(format) ?? -1, scores[entry.route] || 0));
      }
      choices.push({ ...entry, item });
    }
    if ((country || target) && choices.length > 1) {
      choices.sort((a, b) => priority(a) - priority(b));
      const first = choices[0];
      const baseline = scores[first.route];
      if (kind === "vod" && baseline > 0) {
        let best = first;
        for (const entry of choices) {
          if (priority(entry) === priority(first) && scores[entry.route] > scores[best.route]) best = entry;
        }
        if (scores[best.route] >= baseline * 1.25) {
          choices.splice(choices.indexOf(best), 1);
          choices.unshift(best);
        }
      }
    }
    if (!primary && kind === "vod" && choices[0]?.host) primary = choices[0].host;
    for (const { host, region, deadline } of choices) {
      if (host && deadline > now && hosts.size < 12 && !hosts.has(host)) hosts.set(host, region || null);
    }
    if (probe && net.onWifi && !samples.has(format)) {
      const sample = sampleFor(choices, format, country);
      if (sample) samples.set(format, sample);
    }
    return choices.map(entry => entry.item);
  }

  function record(firstLiveHost) {
    // Live format health can move fMP4 ahead of TS after individual URL lists were sorted.
    if (firstLiveHost) primary = media(firstLiveHost).host;
    save(net, kind, { primary, blocked, hosts: Object.fromEntries(hosts) }, CACHE);
    const groups = [...samples.values()];
    const comparable = groups.length > 1 || groups[0]?.urls.length > 1;
    if (comparable) {
      const until = Math.min(...groups.map(group => group.until));
      save(net, kind + "Sample", { groups }, until - Date.now());
    } else write(kind + "Sample", null);
    // Best effort only. The scheduled job also consumes pending samples if iOS
    // ends the request session before Surge dispatches the independent job.
    if (typeof $httpAPI === "function" && (!geo || (country && comparable && !rank)) &&
        !cached(net, "running") && !cached(net, "kick")) {
      save(net, "kick", {}, MINUTE);
      $httpAPI("POST", "/v1/scripting/cron/evaluate", { script_name: "SelfSurge-Bili-Probe" }, () => {});
    }
  }

  return { choose, record, health };
}

// JSON playurl may include both snake_case and camelCase spellings.
function jsonTrack(track, choose, video) {
  if (!track || typeof track !== "object") return true;
  const bases = ["base_url", "baseUrl", "url"].filter(key => typeof track[key] === "string");
  const backups = ["backup_url", "backupUrl"].filter(key => Array.isArray(track[key]));
  if (!bases.length && !backups.length) return true;
  const originals = [...bases.map(key => track[key]), ...backups.flatMap(key => track[key])];
  if (!originals.length) return true;
  const urls = choose([...new Set(originals.filter(Boolean))], value => value, video && bases.length > 0);
  if (!urls.length) return false;
  for (const key of bases) track[key] = urls[0];
  for (const key of backups) track[key] = bases.length ? urls.slice(1) : urls;
  return true;
}

function vodJson(body, choose) {
  const result = body.result || body.data;
  const info = result?.video_info || result;
  const dash = info?.dash;
  if (!dash && !Array.isArray(info?.durl)) return false;
  for (const [group, key] of [[dash, "video"], [dash, "audio"], [dash?.dolby, "audio"], [dash?.flac, "audio"]]) {
    const tracks = group?.[key];
    if (Array.isArray(tracks)) {
      group[key] = tracks.filter(track => jsonTrack(track, choose, key === "video"));
    } else if (tracks && !jsonTrack(tracks, choose, false)) {
      group[key] = null;
    }
  }
  // Segments are consecutive parts of one file. Dropping just one would cause a time gap.
  if (Array.isArray(info.durl) && !info.durl.every(item => jsonTrack(item, choose, false))) info.durl = [];
  return true;
}

function liveJson(body, choose, health) {
  const play = body.data?.playurl_info?.playurl;
  if (!Array.isArray(play?.stream)) return false;
  const p2p = play.p2p_data;
  if (p2p) {
    if ("p2p" in p2p) p2p.p2p = false;
    if ("m_p2p" in p2p) p2p.m_p2p = false;
    if ("p2p_type" in p2p) p2p.p2p_type = -1;
    if ("m_servers" in p2p) p2p.m_servers = null;
  }
  play.stream = play.stream.filter(stream => {
    if (!Array.isArray(stream.format)) return true;
    stream.format = stream.format.filter(format => {
      if (!Array.isArray(format.codec)) return true;
      const hls = stream.protocol_name === "http_hls" && ["ts", "fmp4"].includes(format.format_name);
      format.codec = format.codec.filter(codec => {
        if (!Array.isArray(codec.url_info) || typeof codec.base_url !== "string") return true;
        codec.url_info = choose(codec.url_info, item => item.host + codec.base_url + (item.extra || ""),
          hls, hls ? format.format_name : "");
        return codec.url_info.length > 0;
      });
      return format.codec.length > 0;
    });
    if (stream.protocol_name === "http_hls" && stream.format.some(f => health.get(f.format_name) === 1)) {
      const failed = f => health.get(f.format_name) === -1;
      stream.format.sort((a, b) => failed(a) - failed(b));
    }
    return stream.format.length > 0;
  });
  return true;
}

// Protobuf wire fields for the three unary play APIs. Keep unhandled fields as
// byte slices, including unknown extensions, 64-bit values and their original order.
function fields(bytes) {
  let pos = 0;
  function varint() {
    let n = 0;
    for (let shift = 0; pos < bytes.length && shift < 70; shift += 7) {
      const b = bytes[pos++];
      n += (b & 127) * 2 ** shift;
      if (b < 128) return n;
    }
    throw Error("varint");
  }
  const result = [];
  while (pos < bytes.length) {
    const start = pos;
    const tag = varint();
    if (tag < 8 || tag > 0xffffffff) throw Error("tag");
    const wire = tag & 7;
    let value;
    if (wire === 0) value = varint();
    else if (wire === 1) pos += 8;
    else if (wire === 5) pos += 4;
    else if (wire === 2) {
      const length = varint();
      value = bytes.subarray(pos, pos + length);
      pos += length;
    } else throw Error("wire type");
    if (pos > bytes.length) throw Error("truncated message");
    result.push({ id: tag >>> 3, wire, value, raw: bytes.subarray(start, pos) });
  }
  return result;
}

function join(parts) {
  const out = new Uint8Array(parts.reduce((size, part) => size + part.length, 0));
  let offset = 0;
  for (const part of parts) {
    out.set(part, offset);
    offset += part.length;
  }
  return out;
}

function bytesField(id, bytes) {
  // All rewritten tags in the schema below fit in one byte.
  const header = [id * 8 + 2];
  let length = bytes.length;
  while (length >= 128) {
    header.push((length & 127) | 128);
    length >>>= 7;
  }
  header.push(length);
  return join([header, bytes]);
}

// A null child removes that field, or invalidates its parent if required.
function rewrite(bytes, handlers, required = []) {
  const parts = [];
  let changed = false;
  for (const { id, wire, raw, value } of fields(bytes)) {
    const next = wire === 2 && handlers[id] ? handlers[id](value) : value;
    if (next === value) {
      parts.push(raw);
      continue;
    }
    changed = true;
    if (next !== null) parts.push(bytesField(id, next));
    else if (required.includes(id)) return null;
  }
  return changed ? join(parts) : bytes;
}

function playReply(bytes, choose, url) {
  const decoder = new TextDecoder("utf-8", { fatal: true });
  const cleanAds = $argument !== "false";
  function track(msg, base) {
    const parts = fields(msg);
    const isUrl = field => field.wire === 2 && (field.id === base || field.id === base + 1);
    const links = parts.filter(isUrl);
    if (!links.length) return msg;
    const main = links.find(field => field.id === base && field.value.length);
    const ordered = links.filter(field => field.id === base + 1 && field.value.length);
    if (main) ordered.unshift(main);
    const urls = choose(ordered, field => decoder.decode(field.value), base === 1);
    if (!urls.length) return null;
    if (main && urls.length === links.length && urls.every((field, i) => field === ordered[i])) return msg;
    const newFields = urls.map((field, i) => bytesField(i ? base + 1 : base, field.value));
    return join(parts.flatMap(field => field === links[0] ? newFields : isUrl(field) ? [] : [field.raw]));
  }

  // @biliverse/protobuf 1.1.0: DashVideo 1/2, DashItem 2/3, ResponseUrl 4/5.
  const audio = msg => track(msg, 2);
  const optionalAudio = msg => rewrite(msg, { 2: audio });
  const segments = msg => rewrite(msg, { 1: segment => track(segment, 4) }, [1]);
  const stream = msg => rewrite(msg, { 2: video => track(video, 1), 3: segments }, [2, 3]);
  const vod = msg => rewrite(msg, { 5: stream, 6: audio, 7: optionalAudio, 9: optionalAudio });
  function fragment(msg) {
    const info = fields(msg).find(field => field.id === 1 && field.wire === 2);
    if (cleanAds && info && fields(info.value).some(f => f.id === 3 && f.wire === 0 && f.value === 1)) {
      return null;
    }
    return rewrite(msg, { 2: vod });
  }
  const handlers = { 1: vod };
  if (url.endsWith("/PlayViewUnite")) {
    if (cleanAds) handlers[9] = view => rewrite(view, { 2: () => null });
    handlers[10] = list => rewrite(list, { 1: fragment });
  } else if (cleanAds && url.includes("/bilibili.pgc.")) {
    handlers[5] = view => rewrite(view, { 8: () => null });
    handlers[6] = extra => rewrite(extra, { 3: () => new Uint8Array() });
  }
  return rewrite(bytes, handlers);
}

function grpcFrame(frame, choose) {
  if (frame.length < 5 || frame[0] > 1 ||
      new DataView(frame.buffer, frame.byteOffset).getUint32(1) !== frame.length - 5) return;
  let bytes = frame.subarray(5);
  if (frame[0]) {
    if (bytes.length < 18 || bytes[0] !== 31 || bytes[1] !== 139 ||
        new DataView(bytes.buffer, bytes.byteOffset).getUint32(bytes.length - 4, true) > 2097152) return;
    bytes = $utils.ungzip(bytes);
    if (!bytes || bytes.length > 2097152) return;
  }
  const result = playReply(bytes, choose, $request.url);
  if (result === bytes) return frame;
  // gRPC allows each message to be uncompressed even with grpc-encoding: gzip.
  const out = new Uint8Array(5 + result.length);
  new DataView(out.buffer).setUint32(1, result.length);
  out.set(result, 5);
  return out;
}

function processResponse(net) {
  if ($response.status !== 200 || !$response.body) return {};
  const live = $request.url.includes("/getRoomPlayInfo");
  const { choose, record, health } = manifest(net, live ? "live" : "vod");
  let body;
  let firstLiveHost;
  if (typeof $response.body === "string") {
    const json = JSON.parse($response.body);
    if (json.code !== 0 || !(live ? liveJson(json, choose, health) : vodJson(json, choose))) return {};
    if (live) {
      firstLiveHost = json.data.playurl_info.playurl.stream[0]?.format?.[0]?.codec?.[0]?.url_info?.[0]?.host;
    }
    body = JSON.stringify(json);
  } else {
    body = grpcFrame($response.body, choose);
    if (!body) return {};
  }
  try {
    record(firstLiveHost);
  } catch {
    // A scheduling or storage failure must not undo the PCDN filtering.
    console.log("SelfSurge Bilibili: could not queue a sample");
  }
  return body === $response.body ? {} : { body };
}

// Background work. Never pass the client's cookies, credentials or signed URL
// to a different host. Follow the normal Surge routing policy for each URL.
function get(url, headers = {}, binary = false) {
  return new Promise(resolve => {
    const start = Date.now();
    $httpClient.get({
      url, headers, timeout: 3, "auto-cookie": false, "auto-redirect": false, "binary-mode": binary,
    }, (error, res, body) => {
      resolve(error || !res ? null : { status: res.status, headers: res.headers, body,
        ms: Math.max(1, Date.now() - start) });
    });
  });
}

async function locate() {
  // x/web-interface/zone is routed through China Media even when video is direct.
  const reply = await get("https://api.live.bilibili.com/ip_service/v1/ip_service/get_ip_addr", {
    "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15",
  });
  if (reply?.status !== 200) return null;
  try {
    const result = JSON.parse(reply.body);
    const ip = result.data?.addr;
    if (result.code !== 0 || !ip) return null;
    const code = $utils.geoip(ip)?.toUpperCase();
    return /^[A-Z]{2}$/.test(code) && code !== "ZZ" && code !== "XX" ? code : null;
  } catch {
    return null;
  }
}

async function range(item, start, size) {
  const end = start + size - 1;
  const reply = await get(item.url, {
    Range: "bytes=" + start + "-" + end, "Accept-Encoding": "identity", Referer: "https://www.bilibili.com/",
  }, true);
  if (reply?.status !== 206 || reply.body?.length !== size) return null;
  const header = Object.keys(reply.headers).find(key => key.toLowerCase() === "content-range");
  const match = /^bytes (\d+)-(\d+)\/(\d+)$/i.exec(reply.headers[header]);
  if (!match || +match[1] !== start || +match[2] !== end || +match[3] <= end) return null;
  return { item, bytes: reply.body, total: +match[3], mbps: size * 8 / reply.ms / 1000 };
}

async function measureVod(candidates, active, country, target) {
  const scores = {};
  const screened = [];
  const small = 128 * 1024;
  const large = 512 * 1024;
  // At most two transfers at a time. Always compare the incumbent with the
  // best challenger over a fresh range, so a warm-up penalty can't decide it.
  for (let i = 0; i < candidates.length && active(); i += 2) {
    const batch = candidates.slice(i, i + 2);
    const results = await Promise.all(batch.map(item => range(item, 0, small)));
    for (const [j, result] of results.entries()) {
      if (!result) {
        scores[batch[j].host] = -1;
        continue;
      }
      if (result.total < small + large) return {};
      const reference = screened[0];
      if (reference && (reference.total !== result.total ||
          !reference.bytes.every((byte, k) => byte === result.bytes[k]))) continue;
      screened.push(result);
    }
  }
  if (!screened.length || !active()) return {};
  const incumbent = screened.shift();
  const challenger = screened.sort((a, b) =>
    tier(a.item, country, target) - tier(b.item, country, target) || b.mbps - a.mbps)[0];
  const finalists = [incumbent, challenger].filter(Boolean);
  const timed = await Promise.all(finalists.map(row => range(row.item, small, large)));
  for (const [i, row] of timed.entries()) {
    if (row && row.total === incumbent.total) scores[row.item.host] = row.mbps;
    else scores[finalists[i].item.host] = -1;
  }
  if (timed[0] && timed[1] && !timed[0].bytes.every((byte, i) => byte === timed[1].bytes[i])) return {};
  return scores;
}

async function checkLive(candidates, active) {
  // Only test the availability of finite HLS playlists. Never GET an FLV stream.
  const scores = {};
  for (let i = 0; i < candidates.length && active(); i += 2) {
    await Promise.all(candidates.slice(i, i + 2).map(async item => {
      const res = await get(item.url, { Range: "bytes=0-4095", Referer: "https://live.bilibili.com/" });
      scores[item.route] = (res?.status === 200 || res?.status === 206) &&
        /^\s*#EXTM3U\b/.test(res.body) ? 1 : -1;
    }));
  }
  return scores;
}

async function probe(net, manual) {
  const pending = [];
  for (const kind of KINDS) {
    const sample = cached(net, kind + "Sample");
    if (sample && net.onWifi && (manual || (!sample.used && !cached(net, kind + "Rank")))) {
      pending.push([kind, sample]);
    }
  }
  const geo = cached(net, "geo");
  if (!manual && !pending.length && (geo || !KINDS.some(kind => cached(net, kind)))) return;
  if (cached(net, "running")) return "正在检测，请稍候";
  save(net, "running", {}, 24000);
  try {
    let country = geo?.country;
    if (!geo || manual) {
      country = await locate();
      if (network().id !== net.id) return "网络已切换，请重新检测";
      if (!country && geo?.country) return "未能更新出口，保留上次结果";
      save(net, "geo", { country }, country ? CACHE : COOLDOWN);
      if (country !== geo?.country) {
        for (const kind of KINDS) write(kind + "Rank", null);
      }
    }
    if (!country) return "未能识别出口，请稍后重试";
    if (!pending.length) return net.onWifi ? "已更新出口，暂无可测速的播放清单" : "已更新出口，非 Wi-Fi 下不测速";
    for (const [kind, sample] of pending) {
      const active = () => Date.now() < sample.until && network().id === net.id;
      if (!active() || read(kind + "Sample")?.at !== sample.at) continue;
      // The timer is a fallback for dispatch, not a retry of the same download.
      write(kind + "Sample", { ...sample, used: true });
      const target = cached(net, kind + "Override")?.target;
      const candidates = sample.groups.flatMap(({ urls, format }) =>
        urls.map(url => media(url, format)).filter(entry => entry.host)
          .sort((a, b) => tier(a, country, target) - tier(b, country, target)).slice(0, format ? 2 : 3));
      const scores = kind === "vod" ? await measureVod(candidates, active, country, target) : await checkLive(candidates, active);
      if (!active()) continue;
      const values = Object.values(scores);
      const usable = values.some(n => n > 0);
      save(net, kind + "Rank", { country, scores: usable ? scores : {} },
        !usable || values.includes(-1) ? COOLDOWN : CACHE);
    }
  } finally {
    if (read("running")?.net === net.id) write("running", null);
  }
}

function panel(net) {
  const country = cached(net, "geo")?.country;
  const location = country === "CN" ? "中国大陆优先" : country ? country + " · 海外优先" : "原生顺序";
  const lines = [location + (net.onWifi ? " · Wi-Fi" : " · 暂停测速")];
  let hasManifest = false;
  for (const kind of KINDS) {
    const seen = cached(net, kind);
    const rank = cached(net, kind + "Rank");
    const name = kind === "vod" ? "点播" : "直播";
    const override = cached(net, kind + "Override");
    if (override) {
      const target = REGIONS[override.target] || override.target.split(".")[0];
      lines.push(name + "临时优先 " + target + " · 剩余 " + Math.ceil((override.until - Date.now()) / MINUTE) + " 分钟");
    }
    if (!seen) continue;
    hasManifest = true;
    const host = seen.primary?.split(".")[0] || "无已识别线路";
    lines.push(name + "清单 " + host + " · 过滤 " + seen.blocked + " 条");
    if (!rank) continue;
    const results = Object.entries(rank.scores).filter(([, n]) => n > 0).sort((a, b) => b[1] - a[1]);
    const age = Math.floor((Date.now() - rank.at) / MINUTE);
    lines.push((results.map(([node, n]) => node.split(".")[0].replace(/^upos-\w+-mirror/, "") +
      (kind === "vod" ? " " + n.toFixed(1) + " Mbps" : " " + node.split("/")[1] + " 可用")).join(" / ") || "检测未通过") +
      " · " + age + " 分钟前");
  }
  if (!hasManifest) lines.push("等待播放清单");
  else if (net.onWifi && KINDS.some(kind => cached(net, kind + "Sample"))) {
    lines.push("点击重测最近的主备线路");
  }
  return { title: "哔哩哔哩 · PCDN 拦截", content: lines.join("\n") };
}

// Never serialize the sample cache: its URLs include short-lived playback signatures.
function settingsState(net) {
  const geo = cached(net, "geo");
  const state = {
    country: geo?.country, wifi: net.onWifi, running: !!cached(net, "running"),
    regions: REGIONS, durations: DURATIONS,
  };
  for (const kind of KINDS) {
    const seen = cached(net, kind);
    const rank = cached(net, kind + "Rank");
    const scores = geo?.country && rank?.country === geo.country ? rank.scores : null;
    const override = cached(net, kind + "Override");
    state[kind] = {
      seenAt: seen?.at, primary: seen?.primary, blocked: seen?.blocked,
      canProbe: net.onWifi && !!cached(net, kind + "Sample"),
      checkedAt: scores && rank.at, failed: scores && !Object.keys(scores).length,
      hosts: Object.entries(seen?.hosts || {}).map(([host, region]) => ({
        host, region, speed: scores?.[host], ts: scores?.[host + "/ts"], fmp4: scores?.[host + "/fmp4"],
      })),
      override: override && {
        target: override.target, until: override.until, minutes: (override.until - override.at) / MINUTE,
      },
    };
  }
  return state;
}

function reply(status, message, state) {
  return { response: {
    status, headers: {
      "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store",
      "X-Content-Type-Options": "nosniff", "Cross-Origin-Resource-Policy": "same-origin",
    },
    body: JSON.stringify({ message, state }),
  } };
}

async function settings(net) {
  const headers = {};
  for (const [key, value] of Object.entries($request.headers)) headers[key.toLowerCase()] = value;
  const origin = "https://app.bilibili.com";
  // The custom header requires a preflight across origins. Never grant CORS or
  // pass an unrecognized action through to the upstream app server.
  if ($request.url !== origin + "/settings/selfsurge-playback/api" ||
      headers["x-selfsurge-playback"] !== "1" || (headers.origin && headers.origin !== origin)) {
    return reply(403, "请从播放优化面板操作");
  }
  if ($request.method === "GET") return reply(200, "", settingsState(net));
  if ($request.method !== "POST") return reply(405, "不支持的请求");
  if (headers.origin !== origin || !/^application\/json(?:;|$)/i.test(headers["content-type"])) {
    return reply(403, "请从播放优化面板操作");
  }
  let command;
  try {
    command = JSON.parse($request.body);
  } catch {
    return reply(400, "请求格式有误");
  }
  if (command?.action === "probe") {
    const message = await probe(net, true);
    return reply(200, message || "检测完成", settingsState(network()));
  }
  if (command?.action !== "override" || !KINDS.includes(command.kind)) return reply(400, "不支持的操作");
  const { kind, target, minutes } = command;
  const key = kind + "Override";
  if (target === "auto") {
    if (!write(key, null)) return reply(500, "未能恢复自动选线，请重试");
  } else {
    if (typeof target !== "string" || !DURATIONS.includes(minutes)) return reply(400, "请选择线路和时长");
    if (!Object.keys(REGIONS).includes(target) && !Object.keys(cached(net, kind)?.hosts || {}).includes(target)) {
      return reply(409, "清单已更新，请重新选择线路", settingsState(net));
    }
    if (!save(net, key, { target }, minutes * MINUTE)) return reply(500, "未能保存偏好，请重试");
  }
  const message = kind === "vod" ? "已保存，重新打开视频后生效" : "已保存，重新进入直播间后生效";
  return reply(200, target === "auto" ? "已恢复自动选线" : message, settingsState(net));
}

async function main() {
  if ($script.type === "event") {
    resetNetwork();
    return {};
  }
  const net = network();
  if ($script.type === "http-request") return settings(net);
  if ($script.type === "http-response") return processResponse(net);
  const manual = typeof $trigger !== "undefined" && $trigger === "button";
  if ($script.type === "cron" || manual) await probe(net, manual);
  return $script.type === "generic" ? panel(network()) : {};
}

main().then(result => $done(result), () => {
  // Do not log errors containing signed URLs. Leave unsupported responses intact.
  console.log("SelfSurge Bilibili: skipped " + $script.type);
  $done($script.type === "http-request" ? reply(500, "操作失败，请重试") : {});
});
