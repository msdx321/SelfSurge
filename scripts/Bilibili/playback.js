// Only playback responses can start an automatic probe. The local redirect
// never waits for a probe or relays the player's media.
const KINDS = ["vod", "live"];
const REGIONS = { overseas: "海外", hk: "香港", cn: "中国大陆" };
const DURATIONS = [15, 30, 60, 120];
const ROUTE = "https://app.bilibili.com/settings/selfsurge-playback/route/";
// Installed modules may update the shared script before the request matcher.
const HAS_ROUTE = /-v2$/.test($script.name) && !!globalThis.crypto?.getRandomValues;

// This function and runProbe are also sent to a one-shot Surge session. Keep
// their dependencies local. Never put a URL or request data into script text.
function playbackState() {
  const PREFIX = "SelfSurge.BiliPlayback.";
  const MINUTE = 60000;
  const now = Date.now();

  function read(key) {
    const value = $persistentStore.read(PREFIX + key);
    try {
      return value ? JSON.parse(value) : null;
    } catch {
      return null;
    }
  }

  function write(key, value) {
    try {
      return $persistentStore.write(JSON.stringify(value), PREFIX + key);
    } catch {
      return false;
    }
  }

  function network() {
    const { wifi, v4, v6, "cellular-data": cellular } = $network;
    const interfaces = [v4?.primaryInterface, v6?.primaryInterface].filter(Boolean);
    const onWifi = interfaces.length ? interfaces.every(name => name === "en0") : !!wifi?.ssid;
    const onCell = interfaces.some(name => /^pdp_ip\d+$/.test(name)) ||
      (!interfaces.length && !onWifi && !!cellular?.radio);
    const selections = $surge.selectGroupDetails?.()?.decisions || {};
    const identity = JSON.stringify([
      interfaces, wifi?.ssid, wifi?.bssid, v4?.primaryRouter, v4?.primaryAddress,
      v6?.primaryAddress, onCell && cellular?.carrier,
      Object.keys(selections).sort().map(key => [key, selections[key]]),
    ]);
    // Keep no raw network identifiers or policy names in the cache.
    let id = 0;
    for (let i = 0; i < identity.length; i++) id = (Math.imul(id, 31) + identity.charCodeAt(i)) | 0;
    return { id, onWifi, onCell };
  }

  const net = network();
  let prefs = read("preferences");
  if (prefs?.net !== net.id) {
    // Network changes are observed on the next Bilibili request. A new epoch
    // also invalidates old samples when returning to the previous network.
    prefs = { net: net.id, epoch: now, cellularAuto: prefs?.cellularAuto === true,
      switchSince: prefs?.switchSince || 0 };
    write("preferences", prefs);
  }
  for (const kind of ["vod", "live"]) {
    if (prefs[kind]?.until <= now) delete prefs[kind];
  }
  const mayProbe = net.onWifi || (net.onCell && prefs.cellularAuto);
  let metrics = read("metrics");
  if (!metrics || metrics.epoch !== prefs.epoch || metrics.net !== net.id) {
    metrics = { net: net.id, epoch: prefs.epoch, routes: {} };
  }
  if (metrics.job?.until <= now) delete metrics.job;
  const country = metrics.geoUntil > now ? metrics.country : null;
  const scores = {};
  for (const [route, row] of Object.entries(metrics.routes)) {
    // Older probes sent a web Referer on app URLs and cached the resulting
    // 403 without a reason. Let the next manifest retry those VOD mirrors.
    if (row.score < 0 && !row.error && !route.includes("/")) {
      delete metrics.routes[route];
      delete metrics.vod;
    } else if (row.until <= now) delete metrics.routes[route];
    else if (country) scores[route] = row.score;
  }

  function snapshot(kind) {
    const seen = read(kind + "Sample");
    if (!seen || seen.net !== net.id || seen.epoch !== prefs.epoch || seen.at + 30 * MINUTE <= now) return;
    // Display host results for their full lifetime. Only the short-lived
    // groups below can supply signed media URLs for a manual retry.
    if (kind === "vod") seen.mirrorGroup = seen.groups.find(group => group.extra?.length);
    seen.groups = mayProbe ? seen.groups.filter(group => group.until > now) : [];
    return seen;
  }

  // Third-party domains are only classified inside a Bilibili manifest.
  const PEER = /(?:^|\.)(?:mcdn\.bilivideo\.(?:com|cn|net)|szbdyd\.com|nexusedgeio\.com|ahdohpiechei\.com|mountaintoys\.cn|bvmlt\.top|yirujs\.com)$/;
  const PEER_PORT = /^(?:4480|4483|8000|8082|9102|9305)$/;
  const domains = new Map();

  function classify(host) {
    if (domains.has(host)) return domains.get(host);
    const bili = /\.bilivideo\.(?:com|net|cn)$/.test(host);
    const ip = /^\d+\.\d+\.\d+\.\d+$/.test(host) || host.startsWith("[");
    const peer = PEER.test(host) || (bili && /pcdn|^upos-.*-302|^upos-sz-mirror14b\./.test(host)) ||
      /pcdn.*\.biliapi\.net$/.test(host);
    const akamai = /^upos-[a-z0-9-]+\.akamaized\.net$/.test(host);
    const official = akamai || /^(?:upos-|cn-|d\d+--|[a-z0-9-]*gotcha)[a-z0-9-]*\.bilivideo\.(?:com|net|cn)$/.test(host);
    let region;
    if (akamai || /(?:ov|bstar1)\.|--ov-/.test(host)) region = "overseas";
    else if (/^(?:cn-hk-|d\d+--(?:cn-)?hk-)/.test(host)) region = "hk";
    else if (/^(?:cn-|upos-|d\d+--cn-)/.test(host)) region = "cn";
    const entry = { ip, peer, official, region };
    if (domains.size < 36) domains.set(host, entry);
    return entry;
  }

  function media(raw, format) {
    if (typeof raw !== "string" || !/^(?:https?:)?\/\//i.test(raw)) return {};
    let url;
    try {
      url = new URL(raw, "https://www.bilibili.com");
    } catch {
      return {};
    }
    const host = url.hostname.toLowerCase().replace(/\.$/, "");
    const { ip, peer, official, region } = classify(host);
    if (peer || url.searchParams.has("xy_usource") ||
        /^(?:mcdn|pcdn|p2p)$/i.test(url.searchParams.get("os")) ||
        (ip && (/^\/v\d+\/resource\//.test(url.pathname) || PEER_PORT.test(url.port)))) {
      return { peer: true };
    }

    if (!official || url.username || url.password || url.port) return {};

    const tokenExpiry = /(?:^|~)exp=(\d+)(?:~|$)/.exec(url.searchParams.get("hdnts"));
    const deadline = Math.min(...[url.searchParams.get("deadline"), url.searchParams.get("expires"),
      tokenExpiry?.[1]].map(seconds => Number(seconds) * 1000).filter(time => time > 0));
    const route = format ? host + "/" + format : host;
    // iOS supplies HTTP mirrors. Upgrade only the scheme for probes and
    // local redirects. Keep the signed bytes and native fallbacks intact.
    const secure = !format && raw.startsWith("http://" + host + "/") ? "https" + raw.slice(4) : raw;
    const platform = !format && (url.searchParams.get("platform") || "web");
    const app = !format && /^(?:iphone|ipad|ios)(?:_|$)/i.test(platform);
    const entry = { host, route, region, path: url.pathname, url: secure, deadline, app };
    // Only a signed UPOS mirror may supply a template. Never copy an
    // Akamai token, a peer URL, or credentials to a different authority.
    if (!format && mirrorHost(host) && url.searchParams.get("upsig") && !url.searchParams.has("hdnts") &&
        /^[\w-]{1,24}$/.test(platform) && redirectable(entry, now + 5000)) {
      entry.pool = "mirror/" + platform + "/" + host + "/";
    }
    return entry;
  }

  function redirectable(entry, after) {
    return entry.host && Number.isFinite(entry.deadline) && entry.deadline > after &&
      entry.url.length <= 8192 && /^\/upgcxcode\/[\w./-]+\.m4s$/.test(entry.path) &&
      entry.url.startsWith("https://" + entry.host + entry.path + "?") &&
      !/[^\x21-\x7e]|[#\\]|%0[ad]/i.test(entry.url);
  }

  // Biliverse's UPOS choices, plus a bounded history of native mirrors.
  // History holds hostnames only. A remembered host still needs both probes.
  const builtins = ["hwo1", "08c", "aliov", "cosov", "hwov", "ali", "cos", "hw"]
    .map(name => "upos-sz-mirror" + name + ".bilivideo.com");
  function mirrorHost(host) {
    return /^upos-[a-z]{2}-mirror[a-z0-9]{2,16}\.bilivideo\.com$/.test(host) &&
      !/bstar|mcdn|p2p|mirror302/.test(host) && !classify(host).peer;
  }

  const day = 1440 * MINUTE;
  let history;
  function recentMirrors() {
    history ||= Object.entries(read("mirrors") || {})
      .filter(([host, at]) => at > now - 7 * day && mirrorHost(host) && !builtins.includes(host))
      .sort((a, b) => b[1] - a[1]).slice(0, 6);
    return history;
  }

  function rememberMirrors(sources) {
    const learned = Object.fromEntries(recentMirrors());
    let changed = false;
    for (const host of sources) {
      if (builtins.includes(host) || learned[host] > now - day) continue;
      learned[host] = now;
      changed = true;
    }
    if (changed) write("mirrors", Object.fromEntries(Object.entries(learned)
      .sort((a, b) => b[1] - a[1]).slice(0, 6)));
  }

  function mirrorNames(hosts, pool) {
    const extras = builtins.filter(host => !hosts.has(host));
    const learned = recentMirrors().map(([host]) => host).filter(host => !hosts.has(host));
    const limit = 12 - hosts.size;
    if (extras.length + learned.length <= limit) return extras.concat(learned);
    // Rotate overflow history on the score lifetime, without displacing a
    // working mirror or reordering the normal pool on every measurement.
    const start = learned.length && Math.floor(now / (30 * MINUTE)) % learned.length;
    const names = extras.concat(learned.slice(start), learned.slice(0, start));
    return names.sort((a, b) => (scores[pool + b] || 0) - (scores[pool + a] || 0)).slice(0, limit);
  }

  function mirror(source, host) {
    if (!source?.pool || !mirrorHost(host) || host === source.host) return;
    // Keep every path and query byte of this representation. Never carry
    // the sample's URL across qualities, videos or network changes.
    const url = "https://" + host + source.url.slice(8 + source.host.length);
    if (url.length <= 8192) return { host, region: classify(host).region, route: source.pool + host,
      extra: true, app: source.app, path: source.path, deadline: source.deadline, url };
  }

  function sourceFor(entries) {
    // Use the same template when a new speed ranking changes native order.
    let source;
    for (const entry of entries) {
      if (entry.pool && entry.path === entries[0].path && entry.deadline > now + 30000 &&
          (!source || entry.host < source.host)) source = entry;
    }
    return source;
  }

  function verifiedMirrors(entries) {
    const source = mayProbe && country && sourceFor(entries);
    const verified = [];
    if (!source) return verified;
    for (const route in scores) {
      if (!(scores[route] > 0) || !route.startsWith(source.pool)) continue;
      const host = route.slice(source.pool.length);
      if (entries.some(e => e.host === host) ||
          (!builtins.includes(host) && !recentMirrors().some(([name]) => name === host))) continue;
      const entry = mirror(source, host);
      if (!entry) continue;
      rankVod(entry);
      if (entry.priority < 4) verified.push(entry);
    }
    return verified;
  }

  function tier(entry, country, override) {
    if (override?.avoid && override.target === entry.host) return 4;
    if (override && (override.target === entry.region || override.target === entry.host)) return -1;
    if (!country) return 0;
    if (!entry.region) return 3;
    if (country === "HK") return entry.region === "hk" ? 0 : entry.region === "overseas" ? 1 : 2;
    if (entry.region === "hk") return 1;
    return entry.region === (country === "CN" ? "cn" : "overseas") ? 0 : 2;
  }

  // All qualities share host measurements. Keep explicit preferences and
  // unusable URLs in their own tiers, then break speed ties by exit region.
  function compareVod(a, b) {
    const priority = a.priority - b.priority;
    if (a.priority >= 4 || b.priority >= 4 || (a.priority === -1) !== (b.priority === -1)) return priority;
    return (b.score || 0) - (a.score || 0) || priority;
  }

  function rankVod(entry) {
    entry.score = scores[entry.route];
    entry.priority = entry.deadline <= now ? 6 : entry.score === -1 ? 5 : tier(entry, country, prefs.vod);
  }

  function byCoverage(a, b) {
    return (b.extra?.length || 0) - (a.extra?.length || 0) || b.regions - a.regions || b.urls.length - a.urls.length;
  }

  return { MINUTE, now, net, network, prefs, mayProbe, metrics, country, scores, rankVod, byCoverage,
    read, write, snapshot, media, tier, compareVod, redirectable, builtins, classify,
    rememberMirrors, mirrorNames, sourceFor, mirror, verifiedMirrors };
}

function canSchedule({ metrics, country, mayProbe, now }, kind) {
  return mayProbe && (country || !(metrics.geoUntil > now)) && !(metrics[kind]?.nextAt > now);
}

function dispatch(state, kind, groups) {
  const { metrics, now, write } = state;
  if (typeof $httpAPI !== "function" || metrics.job) return;
  const due = canSchedule(state, kind) ? groups.filter(group => group.due).sort(state.byCoverage) : [];
  if (metrics.geoUntil > now && !due.length) return;

  // Pin one comparison per format until the worker takes it. A prefetch
  // may replace the panel snapshot while the exit lookup is in flight.
  const queued = due.filter((group, i) => due.findIndex(g => g.format === group.format) === i);
  metrics.job = { kind, queued: true, groups: queued, until: now + 22000 };
  if (!write("metrics", metrics)) return;
  $httpAPI("POST", "/v1/scripting/evaluate", {
    mock_type: "generic", engine: "webview", timeout: 20,
    script_text: "(" + runProbe.toString() + ")((" + playbackState.toString() +
      ")()).then(() => $done({}), () => $done({}));",
  }, () => {});
}

function routeLog({ read, prefs, net }) {
  const log = read("routeLog");
  return log?.net === net.id && log.epoch === prefs.epoch && log.switchSince === prefs.switchSince
    ? log.events : [];
}

// Bound storage even during rapid prefetch. Skip recently used slots and
// always verify the full nonce, so a recycled slot cannot serve another video.
function newSession(state) {
  const recent = routeLog(state).slice(0, 4);
  let slot = state.read("routeSlot") || 0;
  do {
    slot = (slot + 1) % 16;
  } while (recent.some(event => event.key[0] === slot.toString(16)));
  const nonce = crypto.getRandomValues(new Uint8Array(16));
  const id = slot.toString(16) + Array.from(nonce, b => b.toString(16).padStart(2, "0")).join("");
  if (!state.write("routeSlot", slot)) return;
  return { id, net: state.net.id, epoch: state.prefs.epoch, switchSince: state.prefs.switchSince, tracks: [] };
}

function manifest(state, kind, allowRoutes) {
  const { net, prefs, country, scores, now, mayProbe, write, media, tier, MINUTE, redirectable } = state;
  const override = prefs[kind];
  const hosts = new Map();
  const health = new Map();
  const groups = [];
  const sampled = new Set();
  const sources = new Set();
  let blocked = 0;
  let primary, reason, videoHosts, video;
  const dynamic = kind === "vod" && HAS_ROUTE && prefs.switchSince && mayProbe;
  const job = state.metrics.job;
  const pendingHosts = job?.kind === "vod" ? job.hosts || job.groups?.[0]?.hosts : undefined;
  const pendingPool = job?.pool || job?.groups?.[0]?.pool;
  const canStart = !job && typeof $httpAPI === "function" && canSchedule(state, kind);
  let session, comparison;
  let routeMode = dynamic ? (allowRoutes ? "single" : "storage") : undefined;
  let routeBytes = 0;

  function localUrl(choices, hasVerifiedMirror) {
    if (routeMode === "storage") return;
    const first = choices[0];
    if (!redirectable(first, now + 30000)) {
      if (routeMode === "single") routeMode = "invalid";
      return;
    }
    const source = state.sourceFor(choices);
    const exploring = source && (canStart ? groups.some(g => g.pool === source.pool && g.due) :
      pendingPool === source.pool && pendingHosts?.includes(first.host));
    if (!exploring && (hasVerifiedMirror || (first.score > 0 && choices.some(e => e.host !== first.host &&
        e.path === first.path && e.score > 0 && e.priority < 4 && redirectable(e, now + 30000))))) {
      routeMode = "cached";
      return;
    }
    const mirrors = new Map();
    for (const e of choices) {
      if (e.path === first.path && !mirrors.has(e.host) && redirectable(e, now + 30000)) mirrors.set(e.host, e);
      if (mirrors.size === 12) break;
    }
    if (mirrors.size < 2 && !exploring) {
      if (routeMode === "single" && choices.some(e => e.host && e.host !== first.host)) {
        routeMode = choices.some(e => e.host && e.host !== first.host && e.path === first.path) ? "invalid" : "path";
      }
      return;
    }
    const alternatives = [...mirrors.values()].filter(e => e.host !== first.host && e.priority < 4);
    if (first.priority >= 4 || (!alternatives.length && !exploring)) {
      if (routeMode !== "idle" && routeMode !== "cached") {
        routeMode = [...mirrors.values()].some(e => e.priority === 4) ? "avoided" : "failed";
      }
      return;
    }
    // A single automatic comparison can serve multiple qualities, but a
    // disjoint mirror set would pay for redirects without getting a result.
    const covers = list => list.includes(first.host) && (alternatives.some(e => list.includes(e.host)) ||
      (exploring && list.includes(source.host)));
    const group = canStart && groups.find(g => g.due && covers(g.hosts) &&
      (!comparison || comparison.hosts.every(host => g.hosts.includes(host))));
    if (!group && !(pendingHosts && covers(pendingHosts))) {
      if (routeMode !== "cached") routeMode = "idle";
      return;
    }
    const urls = [...mirrors.values()].map(e => e.url);
    const size = urls.reduce((sum, url) => sum + url.length, 0);
    if (routeBytes + size > 96 * 1024 || session?.tracks.length >= 32) return;
    session ||= newSession(state);
    if (!session) {
      routeMode = "storage";
      return;
    }
    if (group) comparison = group;
    routeBytes += size;
    const index = session.tracks.push(urls) - 1;
    return ROUTE + session.id + index.toString(16).padStart(2, "0") + ".m4s";
  }

  // One comparison always uses the same representation. Keep additional
  // tracks only when they provide a new host for a manual check.
  function collect(choices, format) {
    if (choices.every(e => !e.host || sampled.has(e.route))) return;
    const seen = new Set();
    const entries = [];
    let path;
    for (const entry of choices) {
      if (!entry.host || !hosts.has(entry.host) || seen.has(entry.host) ||
          entry.deadline <= now + 30000 || entry.url.length > 8192 ||
          !/^https?:\/\/[a-z0-9.-]+\//i.test(entry.url)) continue;
      if (format) {
        if (!/\.m3u8$/.test(entry.path)) continue;
      } else if (!entry.url.startsWith("https://") || !/^\/upgcxcode\/.*\.m4s$/.test(entry.path) ||
          (path && path !== entry.path)) continue;
      path = entry.path;
      seen.add(entry.host);
      entries.push(entry);
    }
    const source = !format && path === choices[0].path && state.sourceFor(entries);
    const extra = source ? state.mirrorNames(hosts, source.pool) : [];
    if (entries.length < (format || extra.length ? 1 : 2) || entries.every(e => sampled.has(e.route))) return;
    for (const e of entries) sampled.add(e.route);
    // Drop redundant subsets when a later quality offers more mirrors.
    for (let i = groups.length - 1; i >= 0; i--) {
      const group = groups[i];
      if (group.format === format && group.hosts.every(host => seen.has(host))) groups.splice(i, 1);
    }
    const available = entries.filter(entry => entry.priority < 4);
    // A warm native pair can still have an untested mirror to compare.
    const due = format ? available.length > 0 && !available[0].score :
      (available.length >= 2 && (!available[0].score || !available[1].score)) ||
      (available.length > 0 && extra.some(host => scores[source.pool + host] == null &&
        !(override?.avoid && override.target === host)));
    groups.push({
      format, due, hosts: [...seen], urls: entries.map(e => e.url),
      pool: source?.pool, extra: extra.length ? extra : undefined,
      incumbent: dynamic && !format ? entries[0].host : undefined,
      regions: new Set(entries.map(e => e.region)).size,
      until: Math.min(now + 7 * MINUTE, ...entries.map(e => e.deadline - 15000)),
    });
  }

  // Always keep the native URLs, even when a verified mirror wins.
  function choose(items, getUrl, probe = false, format = "") {
    const choices = [];
    // Count before filtering. The same CDN usually appears on many tracks.
    const videoTrack = kind === "vod" && probe;
    if (videoTrack) {
      video ||= { tracks: 0, maxUrls: 0, unknown: 0, expired: 0 };
      video.tracks++;
      video.maxUrls = Math.max(video.maxUrls, items.length);
    }
    for (const item of items) {
      const entry = media(getUrl(item), format);
      if (entry.peer) {
        blocked++;
        continue;
      }
      if (videoTrack) {
        if (!entry.host) video.unknown++;
        else if (entry.deadline <= now) video.expired++;
        if (entry.pool && entry.deadline > now + 30000) sources.add(entry.host);
      }
      entry.item = item;
      // Plain host scores belong to VOD only. FLV shares no HLS health data.
      if (format) {
        entry.score = scores[entry.route];
        if (entry.host && item.stream_ttl > 0) {
          entry.deadline = Math.min(entry.deadline, now + item.stream_ttl * 1000);
        }
        // Untested mirrors remain eligible but do not mask a failed sample
        // when the other HLS format has a confirmed working playlist.
        if (entry.score) health.set(format, Math.max(health.get(format) ?? -1, entry.score));
      }
      if (kind === "vod") state.rankVod(entry);
      else entry.priority = entry.deadline <= now ? 6 : entry.score === -1 ? 5 : tier(entry, country, override);
      choices.push(entry);
    }
    if (!choices.length) return [];
    if (choices.length > 1) choices.sort(kind === "vod" ? state.compareVod : (a, b) => a.priority - b.priority);
    const first = choices[0];
    if (format && first.score === 1) {
      // Playlist times are comparable within a region. Crossing regions
      // requires a manual measurement of actual media on both routes.
      let best = first;
      for (const entry of choices) {
        if (entry.score !== 1 || entry.priority >= 4 || (first.priority === -1 && entry.priority !== -1)) continue;
        const a = state.metrics.routes[best.route];
        const b = state.metrics.routes[entry.route];
        if (a.mbps && b.mbps) {
          if (b.mbps >= a.mbps * 1.25) best = entry;
        } else if (entry.priority === best.priority && b.ms * 1.25 < a.ms) best = entry;
      }
      if (best !== first) {
        choices.splice(choices.indexOf(best), 1);
        choices.unshift(best);
      }
    }
    let winner = first;
    const verified = videoTrack ? state.verifiedMirrors(choices) : [];
    for (const candidate of verified) {
      if (state.compareVod(candidate, winner) < 0) winner = candidate;
    }
    if (!primary && kind === "vod" && winner.host) {
      primary = winner.host;
      if (probe) videoHosts = choices.filter(e => e.host && e.deadline > now).slice(0, 12).map(e => e.host);
      reason = winner.priority === -1 ? "按临时偏好排序" : winner.score > 0 ? "按实测速度排序" :
        country ? "按出口地区排序" : "保留原始顺序";
    }
    for (const { host, region, deadline } of choices) {
      if (host && deadline > now && hosts.size < 12 && !hosts.has(host)) hosts.set(host, region || null);
    }
    // Keep a recent sample so enabling mobile data immediately allows a
    // manual check. The worker rechecks consent before each transfer batch.
    if (probe && (mayProbe || net.onCell)) collect(choices, format);
    const ordered = choices.map(entry => entry.item);
    const local = dynamic && probe && localUrl(choices, verified.length > 0);
    if (local) ordered.unshift(local);
    else if (winner.extra) ordered.unshift(winner.url);
    return ordered;
  }

  function saveRoutes() {
    return !session || write("route." + session.id[0], session);
  }

  function record(firstLiveHost) {
    if (firstLiveHost) primary = media(firstLiveHost).host;
    if (!hosts.size && !blocked && !video) return;
    if (kind === "vod" && sources.size) {
      // Test the pool once per round using one intact native representation.
      // Keep synthesized signed URLs out of the snapshot and the job queue.
      state.rememberMirrors(sources);
      const pool = comparison?.extra && groups.includes(comparison) ? comparison :
        groups.filter(g => g.extra).sort(state.byCoverage)[0];
      for (let i = groups.length - 1; i >= 0; i--) {
        const group = groups[i];
        if (group === pool) group.extra = group.extra.filter(host => !hosts.has(host)).slice(0, 12 - hosts.size);
        else delete group.extra;
        if (group.hosts.length < 2 && !group.extra?.length) groups.splice(i, 1);
      }
      if (comparison && !groups.includes(comparison)) comparison = undefined;
    }
    if (sampled.size < 2 && groups.length && !groups[0].extra?.length) groups[0].due = false;
    const seen = { net: net.id, epoch: prefs.epoch, at: now, primary, blocked, reason,
      hosts: Object.fromEntries(hosts), groups, videoHosts, video,
      routeMode: session ? "mapped" : routeMode, session: session?.id, switchSince: prefs.switchSince };
    if (write(kind + "Sample", seen) && hosts.size) dispatch(state, kind, comparison ? [comparison] : groups);
  }

  return { choose, record, health, saveRoutes };
}

// An undefined result means this is not a playback manifest. A false result
// still updates the snapshot but saves a round trip through JSON.stringify.
function vodJson(body, choose) {
  const result = body.result || body.data;
  const info = result?.video_info || result;
  const dash = info?.dash;
  if (!dash && !Array.isArray(info?.durl)) return;
  let changed = false;

  function trackUrls(track, video) {
    if (!track || typeof track !== "object") return true;
    const bases = ["base_url", "baseUrl", "url"].filter(key => typeof track[key] === "string");
    const backups = ["backup_url", "backupUrl"].filter(key => Array.isArray(track[key]));
    const originals = [...bases.map(key => track[key]), ...backups.flatMap(key => track[key])];
    if (!originals.length) return true;
    const urls = choose([...new Set(originals.filter(Boolean))], value => value, video && bases.length > 0);
    if (!urls.length) {
      changed = true;
      return false;
    }
    for (const key of bases) {
      if (track[key] !== urls[0]) {
        track[key] = urls[0];
        changed = true;
      }
    }
    const rest = bases.length ? urls.slice(1) : urls;
    if (video && bases.length && !backups.length && rest.length) {
      track[bases[0] === "baseUrl" ? "backupUrl" : "backup_url"] = rest;
      changed = true;
    }
    for (const key of backups) {
      if (track[key].length !== rest.length || rest.some((url, i) => url !== track[key][i])) {
        track[key] = rest;
        changed = true;
      }
    }
    return true;
  }

  for (const [group, key] of [[dash, "video"], [dash, "audio"], [dash?.dolby, "audio"], [dash?.flac, "audio"]]) {
    const tracks = group?.[key];
    if (Array.isArray(tracks)) {
      group[key] = tracks.filter(track => trackUrls(track, key === "video"));
    } else if (tracks && !trackUrls(tracks, false)) {
      group[key] = null;
    }
  }
  // Segments are consecutive parts of one file. Dropping just one would cause a time gap.
  if (Array.isArray(info.durl) && !info.durl.every(item => trackUrls(item, false))) info.durl = [];
  return changed;
}

function liveJson(body, choose, health) {
  const play = body.data?.playurl_info?.playurl;
  if (!Array.isArray(play?.stream)) return;
  let changed = false;
  const p2p = play.p2p_data;
  if (p2p) {
    for (const [key, value] of Object.entries({ p2p: false, m_p2p: false, p2p_type: -1, m_servers: null })) {
      if (key in p2p && p2p[key] !== value) {
        p2p[key] = value;
        changed = true;
      }
    }
  }
  play.stream = play.stream.filter(stream => {
    if (!Array.isArray(stream.format)) return true;
    stream.format = stream.format.filter(format => {
      if (!Array.isArray(format.codec)) return true;
      const hls = stream.protocol_name === "http_hls" && ["ts", "fmp4"].includes(format.format_name);
      format.codec = format.codec.filter(codec => {
        if (!Array.isArray(codec.url_info) || typeof codec.base_url !== "string") return true;
        const before = codec.url_info;
        codec.url_info = choose(before, item => item.host + codec.base_url + (item.extra || ""),
          hls, hls ? format.format_name : "");
        if (!codec.url_info.length || before.length !== codec.url_info.length ||
            codec.url_info.some((item, i) => item !== before[i])) changed = true;
        return codec.url_info.length > 0;
      });
      if (!format.codec.length) changed = true;
      return format.codec.length > 0;
    });
    if (stream.protocol_name === "http_hls" && stream.format.some(f => health.get(f.format_name) === 1)) {
      const failed = f => health.get(f.format_name) === -1;
      const before = stream.format.slice();
      stream.format.sort((a, b) => failed(a) - failed(b));
      if (stream.format.some((item, i) => item !== before[i])) changed = true;
    }
    if (!stream.format.length) changed = true;
    return stream.format.length > 0;
  });
  return changed;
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
    const urls = choose(ordered, field => decoder.decode(field.value), base === 1 && !!main);
    if (!urls.length) return null;
    if (main && urls.length === links.length && urls.every((field, i) => field === ordered[i])) return msg;
    const newFields = urls.map((field, i) => bytesField(i ? base + 1 : base,
      typeof field === "string" ? new TextEncoder().encode(field) : field.value));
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

function processResponse(allowRoutes = true) {
  if ($response.status !== 200 || !$response.body) return {};
  const live = $request.url.includes("/getRoomPlayInfo");
  const { choose, record, health, saveRoutes } = manifest(playbackState(), live ? "live" : "vod", allowRoutes);
  let body = $response.body;
  let firstLiveHost;
  if (typeof body === "string") {
    const json = JSON.parse(body);
    if (json.code !== 0) return {};
    const changed = live ? liveJson(json, choose, health) : vodJson(json, choose);
    if (changed === undefined) return {};
    if (live) {
      firstLiveHost = json.data.playurl_info.playurl.stream[0]?.format?.[0]?.codec?.[0]?.url_info?.[0]?.host;
    }
    if (changed) body = JSON.stringify(json);
  } else {
    body = grpcFrame(body, choose);
    if (!body) return {};
  }
  // Never publish an unresolvable local address. Rebuild from the original
  // input on storage failure, retaining PCDN filtering and native fallbacks.
  if (!saveRoutes()) return processResponse(false);
  try {
    record(firstLiveHost);
  } catch {
    // A scheduling or storage failure must not undo the PCDN filtering.
    console.log("SelfSurge Bilibili: could not record playback");
  }
  return body === $response.body ? {} : { body };
}

// Manual checks and automatic sampling use the same network and content
// guards. Only a playback response can enqueue an automatic job.
async function runProbe(state, manualKind) {
  const { net, prefs, metrics, now, read, write, snapshot, network, mayProbe, media, tier, MINUTE } = state;
  const manual = !!manualKind;
  if (manual && metrics.job) return "正在检测，请稍后刷新";
  if (!manual && !metrics.job?.queued) return;
  const kind = manualKind || metrics.job.kind;
  const groups = manual ? snapshot(kind)?.groups : metrics.job.groups;
  const pool = kind === "vod" && groups?.find(group => group.extra?.length)?.pool;
  const job = { kind, id: Math.random(), until: now + 21000,
    pool: pool || undefined,
    hosts: kind === "vod" ? groups?.flatMap(group => group.hosts) : undefined };
  metrics.job = job;
  if (!write("metrics", metrics)) return "无法保存检测状态";
  const timeout = 3;
  const requestWindow = timeout * 1000 + 200;
  const concurrency = net.onWifi ? (manual ? 5 : 3) : 2;
  const deadline = now + 18500;
  let validUntil = deadline;
  const rows = {};
  let partial = false;
  let cursor;

  function active() {
    if (Date.now() + requestWindow > validUntil || network().id !== net.id) return false;
    const latest = read("preferences");
    return latest?.epoch === prefs.epoch && (net.onWifi || (net.onCell && latest.cellularAuto === true)) &&
      read("metrics")?.job?.id === job.id;
  }

  function result(item, score, detail = {}) {
    const at = Date.now();
    const ttl = score > 0 ? 30 : detail.screened ? 10 : kind === "vod" ? 2 : 5;
    rows[item.route] = { score, at, until: at + ttl * MINUTE, ...detail };
  }

  // A slow mirror holds one slot only. Recheck network, consent and time
  // before admitting each new transfer, including a replacement for a failure.
  async function runConcurrent(items, probe) {
    let next = 0;
    async function worker() {
      while (next < items.length) {
        if (!active()) { partial = true; return; }
        const index = next++;
        await probe(items[index], index);
      }
    }
    await Promise.all(Array.from({ length: Math.min(concurrency, items.length) }, worker));
  }

  // Never send cookies or follow redirects with signed media URLs.
  function get(url, headers = {}, binary = false) {
    return new Promise(resolve => {
      const start = Date.now();
      $httpClient.get({
        url, headers, timeout, "auto-cookie": false, "auto-redirect": false, "binary-mode": binary,
      }, (error, res, body) => {
        if (error || !res) {
          // Transport errors may contain signed URLs. Persist only a category.
          resolve({ error: /timed? out|timeout|超时/i.test(error) ? "请求超时" : "连接失败" });
        } else {
          resolve({ status: res.status, headers: res.headers, body, ms: Math.max(1, Date.now() - start) });
        }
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
    const live = !!item.format;
    const request = { Range: "bytes=" + start + "-" + end, "Accept-Encoding": "identity" };
    // Native iOS playback has no web Referer. Sending one can turn an
    // otherwise valid mobile-signed Tencent Cloud URL into an HTTP 403.
    if (!item.app) request.Referer = live ? "https://live.bilibili.com/" : "https://www.bilibili.com/";
    const reply = await get(item.url, request, true);
    if (reply.error) return reply;
    if (reply.status !== 206 && !(live && reply.status === 200)) {
      return { error: reply.status === 200 ? "不支持分段" : "HTTP " + Number(reply.status) };
    }
    const length = reply.body?.length;
    if (!length || length > size) return { error: "长度异常" };
    // A small live segment can be returned whole. Never time an error page
    // or a truncated range as if it were the requested media.
    const headers = {};
    for (const [name, value] of Object.entries(reply.headers || {})) headers[name.toLowerCase()] = value;
    if (/^(?:text\/|application\/(?:json|xml))/i.test(headers["content-type"])) return { error: "非媒体响应" };
    let total = length;
    if (reply.status === 206) {
      const match = /^bytes (\d+)-(\d+)\/(\d+)$/i.exec(headers["content-range"]);
      if (!match || +match[1] !== start || +match[2] !== start + length - 1) return { error: "分段异常" };
      total = +match[3];
      if (length !== Math.min(size, total - start)) return { error: "长度异常" };
    }
    return { item, bytes: reply.body, total, mbps: length * 8 / reply.ms / 1000 };
  }

  function sameBytes(a, b) {
    if (a.length !== b.length) return false;
    for (let i = 0; i < a.length; i++) {
      if (a[i] !== b[i]) return false;
    }
    return true;
  }

  async function measureVod(candidates) {
    // Wider manual comparisons get half-sized samples so that slow mirrors
    // can finish within the same request and total time limits.
    const small = (manual && !pool ? 128 : 64) * 1024;
    const maxSize = (manual ? (pool ? 512 : 1024) : 256) * 1024;
    let reference, content;

    function matches(item, row, sample) {
      if (row.error) result(item, -1, row);
      else if (!sample && item.extra) result(item, -1, { error: "原生对照失败" });
      else if ((reference && row.total !== reference.total) || (sample && !sameBytes(sample.bytes, row.bytes))) {
        result(item, -1, { error: "内容不符" });
      } else return true;
      return false;
    }

    // Process the initial results in native order even if an extra mirror
    // finishes first. Only native responses can establish either reference.
    const controls = manual ? candidates.filter(item => !item.extra) : candidates;
    const batchSize = manual ? concurrency : candidates.length;
    for (let i = 0; i < controls.length; i += batchSize) {
      const batch = controls.slice(i, i + batchSize);
      const results = [];
      await runConcurrent(batch, async (item, index) => {
        results[index] = await range(item, 0, small);
      });
      if (results.length < batch.length) return;
      const screened = [];
      for (const [j, row] of results.entries()) {
        const item = batch[j];
        if (!matches(item, row, reference)) continue;
        reference ||= row;
        screened.push({ item, mbps: row.mbps });
        if (manual || !(item.score > 0)) result(item, 0, { screened: true });
      }
      if (!screened.length) {
        if (!manual) return;
        continue;
      }
      const large = Math.min(maxSize, reference.total - small);
      if (large < small) {
        for (const item of candidates) result(item, 0, { error: "样本过短" });
        return;
      }
      if (!active()) { partial = true; return; }
      const [first, ...others] = screened;
      const finalists = manual ? screened : [first, ...others.sort((a, b) => b.mbps - a.mbps).slice(0, 1)];
      const timed = await Promise.all(finalists.map(row => range(row.item, small, large)));
      for (const [j, row] of timed.entries()) {
        const { item } = finalists[j];
        if (!matches(item, row, content)) continue;
        content ||= row;
        result(item, row.mbps);
      }
      if (!manual) return;
      if (!content) continue;

      // With both native ranges available, each remaining CDN can progress
      // from screening to timing without waiting for any other CDN.
      await runConcurrent(candidates.slice(i + batch.length), async item => {
        if (!matches(item, await range(item, 0, small), reference)) return;
        if (!active()) {
          partial = true;
          result(item, 0, { screened: true });
          return;
        }
        const row = await range(item, small, large);
        if (matches(item, row, content)) result(item, row.mbps);
      });
      return;
    }
    for (const item of candidates) {
      if (item.extra) result(item, -1, { error: "原生对照失败" });
    }
  }

  async function checkLive(item) {
    const headers = { Referer: "https://live.bilibili.com/" };
    const res = await get(item.url, { ...headers, Range: "bytes=0-" + (manual ? 32767 : 4095) });
    if ((res?.status !== 200 && res?.status !== 206) || !/^\s*#EXTM3U\b/.test(res.body)) {
      result(item, -1);
      return;
    }
    result(item, 1, { ms: res.ms });
    if (!manual || !active()) return;

    // Only sample a complete, same-origin HLS segment. Do not copy the
    // playlist query to it, follow another host, or touch a continuous stream.
    const links = [...res.body.matchAll(/^#EXTINF:[^\n]*\n([^\r\n#]+)\r?\n/gm)];
    if (!links.length) return;
    let url;
    try {
      url = new URL(links[links.length - 1][1].trim(), item.url);
    } catch {
      return;
    }
    if (url.origin !== new URL(item.url).origin || !/\.(?:m4s|ts|mp4)$/i.test(url.pathname) ||
        media(url.href, item.format).host !== item.host) return;
    const segment = await range({ url: url.href, format: item.format }, 0, 262144);
    if (!segment.error) rows[item.route].mbps = segment.mbps;
  }

  function candidatesFor(group) {
    const override = prefs[kind];
    const items = group.urls.map(url => media(url, group.format))
      .filter(item => item.host && item.deadline > Date.now() + 5000);
    const source = kind === "vod" && group.pool && items.find(item => item.pool === group.pool);
    const extra = source && group.extra ? group.extra.map(host => state.mirror(source, host)).filter(Boolean) : [];
    for (const item of items.concat(extra)) {
      item.score = metrics.routes[item.route]?.score;
      item.format = group.format;
      item.priority = tier(item, metrics.country, override);
    }
    items.sort(kind === "vod" ? state.compareVod : (a, b) => a.priority - b.priority);
    // Keep originals first in both phases, even for an explicit mirror pin.
    if (manual) return items.concat(extra);
    // Keep the manifest's actual first choice in the comparison, even if
    // geo lookup just changed the region order during cold start.
    if (kind === "vod" && group.incumbent) {
      const current = items.findIndex(item => item.host === group.incumbent);
      if (current > 0) items.unshift(items.splice(current, 1)[0]);
    }
    // Give each region one slot before filling from the same region.
    const regions = new Set();
    const first = [], rest = [];
    for (const item of items) {
      if (item.priority === 4 || item.score === -1) continue;
      if (regions.has(item.region)) rest.push(item);
      else first.push(item);
      regions.add(item.region);
    }
    const native = first.concat(rest);
    if (!native.length || !extra.length) return native.slice(0, group.format ? 2 : 3);

    // Retain a native control and give at least one slot to a rotating
    // mirror. Prefer the two fusion mirrors abroad and local UPOS in China.
    const mainland = metrics.country === "CN";
    const region = item => {
      const local = item.region === "cn" && !/mirror(?:hwo1|08c)\./.test(item.host);
      return local === mainland ? 0 : 1;
    };
    extra.sort((a, b) => region(a) - region(b));
    const offset = (metrics.vod?.cursor || 0) % extra.length;
    const selected = [native[0]];
    const preferred = extra.filter(e => e.priority < 4 && e.score > 0).sort(state.compareVod)[0];
    if (native[1] && !native[1].score) {
      selected.push(native[1]);
      // If a verified mirror already won the last round, finish the other
      // native measurement instead of screening it out again and again.
      if (preferred) return selected;
    } else if (preferred && metrics.routes[preferred.route].until <= now + 10 * MINUTE &&
        state.compareVod(preferred, native[0]) < 0) selected.push(preferred);
    for (let i = 0; i < extra.length && selected.length < 3; i++) {
      const index = (offset + i) % extra.length;
      const item = extra[index];
      if (item.priority >= 4 || item.score != null) continue;
      selected.push(item);
      cursor = index + 1;
    }
    if (selected.length < 3 && native[1] && !selected.includes(native[1])) selected.splice(1, 0, native[1]);
    return selected;
  }

  try {
    if (manual || !(metrics.geoUntil > now)) {
      const country = await locate();
      if (network().id !== net.id || read("metrics")?.job?.id !== job.id) return "网络已切换，请重新检测";
      if (!country && state.country) return "未能更新出口，保留上次结果";
      if (country !== metrics.country) {
        metrics.routes = {};
        delete metrics.vod;
        delete metrics.live;
      }
      metrics.country = country;
      metrics.geoUntil = Date.now() + (country ? 30 : 5) * MINUTE;
      write("metrics", metrics);
    }
    if (!metrics.country) return "未能识别出口，请稍后重试";
    if (!mayProbe) return "已更新出口，当前网络未开启测速";
    if (!manual && metrics[kind]?.nextAt > now) return;

    if (!groups?.length) return "已更新出口，暂无可检测的播放清单";
    if (manual) groups.sort(state.byCoverage);
    let remaining = 12;
    for (const group of groups) {
      validUntil = Math.min(group.until, deadline);
      if (group.until <= Date.now() + requestWindow) { partial = true; continue; }
      if (!active()) { partial = true; break; }
      let candidates = candidatesFor(group);
      if (kind === "vod") {
        if (candidates.length < 2) continue;
        // Compare new mirrors only. At most one reference needs to be
        // downloaded again when a second representation adds a single CDN.
        if (manual) {
          const fresh = candidates.filter(item => !rows[item.route]);
          if (!fresh.length) continue;
          if (fresh.length === 1 || fresh[0].extra) {
            const control = candidates.find(item => !item.extra && rows[item.route]);
            if (!control) continue;
            fresh.unshift(control);
          }
          if (fresh.length > remaining) partial = true;
          if (remaining < 2) break;
          candidates = fresh.slice(0, remaining);
          remaining -= candidates.length;
        }
        await measureVod(candidates);
      } else {
        await runConcurrent(candidates.filter(item => !rows[item.route]), checkLive);
      }
    }
    if (network().id !== net.id) return "网络已切换，请重新检测";
    const results = Object.values(rows);
    if (partial && !results.length) return "检测已停止，未完成测速";
    const at = Date.now();
    const passed = results.filter(row => row.score > 0).length;
    const retry = kind === "vod" && passed < 2;
    metrics[kind] = { at, nextAt: at + (retry ? 2 : 10) * MINUTE, failed: !passed,
      cursor: cursor ?? metrics[kind]?.cursor };
    const recent = Object.entries({ ...metrics.routes, ...rows }).filter(([, row]) => row.until > at)
      .sort(([, a], [, b]) => b.at - a.at);
    metrics.routes = Object.fromEntries(recent.slice(0, 36));
    if (partial) return kind === "vod" ? "检测未全部完成，已测出 " + passed + " 条线路的速度" : "检测已停止，已保留完成的结果";
    if (metrics[kind].failed) return "没有通过检测的线路，请重新打开视频或直播间";
    if (retry) return "只有一条线路测出速度，可查看下方原因或重新测速";
    if (kind === "vod") return "已检测 " + results.length + " 条线路，" + passed + " 条测出速度";
    return "已检测 " + results.length + " 条线路";
  } finally {
    if (read("metrics")?.job?.id === job.id) {
      delete metrics.job;
      write("metrics", metrics);
    }
  }
}

function redirect() {
  const headers = { "Cache-Control": "no-store", "Referrer-Policy": "no-referrer" };
  const gone = { response: { status: 410, headers } };
  const { method, url } = $request;
  if (method !== "GET" && method !== "HEAD") {
    return { response: { status: 405, headers: { ...headers, Allow: "GET, HEAD" } } };
  }
  const match = /^([a-f0-9]{33})([a-f0-9]{2})\.m4s$/.exec(url.slice(ROUTE.length));
  if (!match) return gone;
  const [, id, index] = match;
  const state = playbackState();
  const { net, prefs, now, read, write, media, rankVod, compareVod, MINUTE } = state;
  const session = read("route." + id[0]);
  if (session?.id !== id) return gone;
  const urls = session.tracks[parseInt(index, 16)];
  if (!urls?.length) return gone;
  const entries = urls.map(raw => media(raw));
  const valid = entries.filter(e => e.path === entries[0].path && state.redirectable(e, now + 5000));
  if (!valid.length) return gone;

  // Old entries still resolve to an original address after an opt-out or
  // a network change. Do not start a probe or import new network scores.
  let target = valid[0];
  if (state.mayProbe && prefs.switchSince && session.switchSince === prefs.switchSince &&
      session.net === net.id && session.epoch === prefs.epoch) {
    valid.push(...state.verifiedMirrors(valid));
    const key = id + index;
    const log = routeLog(state);
    const prior = log.find(event => event.key === key);
    const current = valid.find(e => e.host === (prior?.host || entries[0].host));
    const requestHeaders = {};
    for (const [name, value] of Object.entries($request.headers || {})) requestHeaders[name.toLowerCase()] = value;
    const range = /^bytes=\d{1,16}-\d{0,16}$/i.test(requestHeaders.range) ? requestHeaders.range : null;
    const conditional = "if-range" in requestHeaders || "if-match" in requestHeaders;
    if (conditional && !current) return gone;
    target = current || target;
    if (!conditional && (!prior || (method === "GET" && range))) {
      for (const entry of valid) rankVod(entry);
      const best = valid.sort(compareVod)[0];
      // Only a new Range can move an established stream. A failed host or
      // an explicit user decision takes precedence over the stability window.
      const preference = (best.priority === -1 && current?.priority !== -1) || (prior?.manual && !prefs.vod);
      const stable = !prior?.changedAt || now - prior.changedAt >= MINUTE;
      const faster = best.score > 0 && (!prior || (current?.score > 0 && best.score >= current.score * 1.3));
      if (!current || current.priority >= 4 || preference || (stable && faster)) target = best;
    }

    // Sample the first revisit, different byte ranges and route changes.
    // Steady playback needs at most one small log write per minute.
    if (method === "GET") {
      const changed = prior && prior.host !== target.host;
      const different = prior?.different || !!(range && prior?.range && range !== prior.range);
      if (!prior?.again || changed || (range && !prior.range) || different !== prior.different ||
          prior.manual !== !!prefs.vod || now - prior.at >= MINUTE) {
        const event = { key, host: target.host, at: now, again: !!prior, range: prior?.range || range,
          different, changedAt: changed ? now : prior?.changedAt, manual: !!prefs.vod };
        const events = [event, ...log.filter(e => e.key !== key).slice(0, 15)];
        write("routeLog", { net: net.id, epoch: prefs.epoch, switchSince: prefs.switchSince, events });
      }
    }
  }
  return { response: { status: 307, headers: { ...headers, Location: target.url } } };
}

// Expose only display values. In particular, never send a signed URL, network
// identifier or job token to the in-app page.
function settingsState(state) {
  const { net, prefs, metrics, country, mayProbe, snapshot, scores } = state;
  const view = {
    country, wifi: net.onWifi, cellular: net.onCell, cellularAuto: prefs.cellularAuto,
    dynamic: HAS_ROUTE && !!prefs.switchSince, switchAvailable: HAS_ROUTE,
    mayProbe, running: !!metrics.job, regions: REGIONS, durations: DURATIONS,
  };
  for (const kind of KINDS) {
    const seen = snapshot(kind);
    const override = prefs[kind];
    const hosts = Object.entries(seen?.hosts || {}).map(([host, region]) => {
      if (kind === "vod") return { host, region, speed: scores[host], error: country && metrics.routes[host]?.error,
        screened: country && metrics.routes[host]?.screened };
      const row = { host, region };
      for (const format of ["ts", "fmp4"]) {
        const route = host + "/" + format;
        if (!scores[route]) continue;
        row[format] = scores[route];
        row[format + "Ms"] = metrics.routes[route].ms;
        row[format + "Mbps"] = metrics.routes[route].mbps;
      }
      return row;
    });
    view[kind] = {
      seenAt: seen?.at, primary: seen?.primary, blocked: seen?.blocked, hosts,
      reason: seen?.reason, canProbe: !!seen?.groups.length,
      checkedAt: country && metrics[kind]?.at, failed: metrics[kind]?.failed,
      override: override && {
        target: override.target, until: override.until, minutes: override.minutes, avoid: override.avoid,
      },
    };
    if (kind === "vod") {
      view.vod.video = seen?.video;
      const pool = seen?.mirrorGroup;
      for (const host of pool?.extra || []) {
        const route = pool.pool + host;
        const row = country && metrics.routes[route];
        hosts.push({ host, region: state.classify(host).region, extra: true, learned: !state.builtins.includes(host),
          speed: scores[route], error: row?.error, screened: row?.screened });
      }
      view.vod.recommended = hosts.filter(row => row.speed > 0 && (row.extra || seen.videoHosts?.includes(row.host)) &&
          !(override?.avoid && override.target === row.host))
        .sort((a, b) => b.speed - a.speed || state.tier(a, country) - state.tier(b, country))[0]?.host;
      if (view.dynamic && mayProbe) {
        if (seen?.switchSince === prefs.switchSince) {
          const vod = view.vod;
          vod.routeMode = seen.routeMode;
          // A manual retry changes the scores, not the URLs already handed
          // to the player. Only compare hosts offered on the same track.
          const pairs = seen.groups.map(group => group.hosts.concat((group.extra || [])
            .map(host => group.pool + host).filter(route => scores[route] > 0)));
          if (country && !metrics.job && pairs.length && metrics.vod?.at &&
              pairs.every(pair => pair.filter(host => !metrics.routes[host]?.error).length < 2)) {
            vod.noBackup = true;
          } else if (["failed", "unsupported", "idle"].includes(seen.routeMode) &&
              pairs.some(pair => pair.filter(host => scores[host] > 0).length >= 2)) {
            vod.routeMode = "measured";
          } else if (seen.routeMode === "failed") {
            vod.routeMode = "idle";
          }
        }
        const last = routeLog(state)[0];
        if (last && last.at + 30 * state.MINUTE > state.now) {
          view.vod.redirect = { host: last.host, at: last.at, changedAt: last.changedAt,
            again: last.again, range: !!last.range, different: last.different,
            sameManifest: !!seen?.session && last.key.startsWith(seen.session) };
        }
      }
    }
  }
  return view;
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

async function settings() {
  const headers = {};
  for (const [key, value] of Object.entries($request.headers)) headers[key.toLowerCase()] = value;
  const origin = "https://app.bilibili.com";
  // The custom header requires a preflight across origins. Never grant CORS or
  // pass an unrecognized action through to the upstream app server.
  if ($request.url !== origin + "/settings/selfsurge-playback/api" ||
      headers["x-selfsurge-playback"] !== "1" || (headers.origin && headers.origin !== origin)) {
    return reply(403, "请从播放优化面板操作");
  }
  if ($request.method === "GET") return reply(200, "", settingsState(playbackState()));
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
  const state = playbackState();
  const { prefs, write, snapshot, now, MINUTE } = state;
  if (command?.action === "dynamic" && typeof command.enabled === "boolean") {
    if (!HAS_ROUTE) return reply(409, "请先更新播放优化模块和外部资源", settingsState(state));
    prefs.switchSince = command.enabled ? prefs.switchSince || now : 0;
    if (!write("preferences", prefs)) return reply(500, "未能保存自动切线设置");
    return reply(200, command.enabled ? "已开启，下次需要测速的点播可尝试切线" : "已关闭自动切线",
      settingsState(playbackState()));
  }
  if (command?.action === "cellular" && typeof command.enabled === "boolean") {
    prefs.cellularAuto = command.enabled;
    if (!write("preferences", prefs)) return reply(500, "未能保存蜂窝网络设置");
    return reply(200, command.enabled ? "已开启蜂窝网络测速" : "已关闭蜂窝网络测速", settingsState(playbackState()));
  }
  if (command?.action === "probe") {
    const kind = command.kind ?? (snapshot("vod")?.groups.length ? "vod" : "live");
    if (!KINDS.includes(kind)) return reply(400, "请选择点播或直播");
    const message = await runProbe(state, kind);
    return reply(200, message || "检测完成", settingsState(playbackState()));
  }
  if (command?.action !== "override" || !KINDS.includes(command.kind)) return reply(400, "不支持的操作");
  const { kind, target, minutes, avoid = false } = command;
  if (target === "auto") {
    delete prefs[kind];
  } else {
    if (typeof target !== "string" || typeof avoid !== "boolean" || !DURATIONS.includes(minutes)) {
      return reply(400, "请选择线路和时长");
    }
    if ((avoid || !Object.keys(REGIONS).includes(target)) &&
        !settingsState(state)[kind].hosts.some(row => row.host === target && (avoid || !row.extra || row.speed > 0))) {
      return reply(409, "清单已更新，请重新选择线路", settingsState(state));
    }
    prefs[kind] = { target, minutes, avoid, until: now + minutes * MINUTE };
  }
  if (!write("preferences", prefs)) return reply(500, "未能保存偏好，请重试");
  const view = settingsState(state);
  const message = kind === "live" ? "已保存，重新进入直播间后生效" :
    view.vod.routeMode === "mapped" ? "已保存，下次请求切线入口时尝试应用" : "已保存，重新打开视频后生效";
  return reply(200, target === "auto" ? "已恢复自动选线" : message, view);
}

async function main() {
  if ($script.type === "http-request") return $request.url.startsWith(ROUTE) ? redirect() : settings();
  if ($script.type === "http-response") return processResponse();
  return {};
}

main().then(result => $done(result), () => {
  // Do not log errors containing signed URLs. Leave unsupported responses intact.
  console.log("SelfSurge Bilibili: skipped " + $script.type);
  $done($script.type === "http-request" ? reply(500, "操作失败，请重试") : {});
});
