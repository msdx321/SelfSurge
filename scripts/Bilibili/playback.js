// Only playback responses can start an automatic probe. The local redirect
// never waits for a probe or relays the player's media.
const KINDS = ["vod", "live"];
const REGIONS = { overseas: "海外", hk: "香港", cn: "中国大陆" };
const DURATIONS = [15, 30, 60, 120];
const ROUTE = "https://app.bilibili.com/settings/selfsurge-playback/route/";
// Installed modules may update the shared script before the request matcher.
const HAS_ROUTE = /-v2$/.test($script.name) && !!globalThis.crypto?.getRandomValues;
const HAS_UNITE = typeof $argument !== "undefined" && $argument === "pip-unite";
const HAS_VIEW = HAS_UNITE || (typeof $argument !== "undefined" && $argument === "pip");
const GRPC_TRAILERS = typeof $environment !== "undefined" && parseInt($environment["surge-version"], 10) >= 6;
const LEGACY_PLAY = "https://grpc.biliapi.net/bilibili.app.playurl.v1.PlayURL/PlayView";

// This function and runProbe are also sent to a one-shot Surge session. Keep
// their dependencies local. Never put a URL or request data into script text.
function playbackState() {
  const PREFIX = "SelfSurge.BiliPlayback.";
  const MINUTE = 60000;
  const day = 1440 * MINUTE;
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

  // Keep no raw network identifiers or policy names in the cache.
  function fingerprint(parts) {
    const value = JSON.stringify(parts);
    let id = 0;
    for (let i = 0; i < value.length; i++) id = (Math.imul(id, 31) + value.charCodeAt(i)) | 0;
    return id;
  }

  function network() {
    const { wifi, v4, v6, "cellular-data": cellular } = $network;
    const interfaces = [v4?.primaryInterface, v6?.primaryInterface].filter(Boolean);
    const onWifi = interfaces.length ? interfaces.every(name => name === "en0") : !!wifi?.ssid;
    const onCell = interfaces.some(name => /^pdp_ip\d+$/.test(name)) ||
      (!interfaces.length && !onWifi && !!cellular?.radio);
    const selections = $surge.selectGroupDetails?.()?.decisions || {};
    // Roaming, address rotation and unrelated policy changes warrant an
    // exit recheck on playback, not a reset of the user's preferences.
    const wifiId = wifi?.ssid || wifi?.bssid || v4?.primaryRouter || v4?.primaryAddress || v6?.primaryAddress;
    const id = fingerprint([onWifi, onCell, onWifi && wifiId, onWifi && v4?.primaryRouter,
      onCell && cellular?.carrier]);
    const path = fingerprint([
      interfaces, v4?.primaryAddress, v6?.primaryAddress,
      Object.keys(selections).sort().map(key => [key, selections[key]]),
    ]);
    return { id, path, onWifi, onCell };
  }

  const net = network();
  let prefs = read("preferences");
  if (prefs?.net !== net.id) {
    // Network changes are observed on the next Bilibili request. A new epoch
    // also invalidates old samples when returning to the previous network.
    prefs = { net: net.id, epoch: now, cellularAuto: prefs?.cellularAuto === true,
      switchSince: prefs?.switchSince || 0, rescue: prefs?.rescue === true, audio: prefs?.audio === true,
      pipScene: prefs?.pipScene === true, pipNew: prefs?.pipNew === true, unite: prefs?.unite === true };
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
  const country = metrics.path === net.path && metrics.geoUntil > now ? metrics.country : null;
  const scores = {};
  for (const [route, row] of Object.entries(metrics.routes)) {
    // Older probes sent a web Referer on app URLs and cached the resulting
    // 403 without a reason. Let the next manifest retry those VOD mirrors.
    if (row.score < 0 && !row.error && !route.includes("/")) {
      delete metrics.routes[route];
      delete metrics.vod;
    } else if (row.until > now) {
      if (country) scores[route] = row.score;
    } else if (row.at > now - 7 * day && (row.failures || route.startsWith("mirror/"))) {
      // Remember the last attempt for fair rotation and consecutive failures.
      // An expired speed or error must never affect playback.
      metrics.routes[route] = { at: row.at, failures: row.failures };
    } else delete metrics.routes[route];
  }

  function snapshot(kind) {
    const seen = read(kind + "Sample");
    if (!seen || seen.net !== net.id || seen.epoch !== prefs.epoch || seen.at + 30 * MINUTE <= now) return;
    // Display host results for their full lifetime. Only the short-lived
    // groups below can supply signed media URLs for a manual retry.
    if (kind === "vod") seen.mirrorGroup = seen.groups.find(group => group.extra?.length);
    seen.probeUntil = Math.max(0, ...seen.groups.map(group => group.until - 3200));
    seen.groups = mayProbe ? seen.groups.filter(group => group.until > now + 3200) : [];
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

  // These are candidates only. Each mirror still needs both native comparisons.
  const builtins = new Set(["hwo1", "08c", "aliov", "cosov", "hwov", "ali", "cos", "hw",
    "cosb", "alib", "hwb", "bos"].map(name => "upos-sz-mirror" + name + ".bilivideo.com"));
  function mirrorHost(host) {
    return /^upos-[a-z]{2}-mirror[a-z0-9]{2,16}\.bilivideo\.com$/.test(host) &&
      !/bstar|mcdn|p2p|mirror302/.test(host) && !classify(host).peer;
  }

  let history;
  function recentMirrors() {
    history ||= new Map(Object.entries(read("mirrors") || {})
      .filter(([host, at]) => at > now - 7 * day && mirrorHost(host) && !builtins.has(host)));
    return history;
  }

  function rememberMirrors(sources) {
    const learned = recentMirrors();
    let changed = false;
    for (const host of sources) {
      if (builtins.has(host) || learned.get(host) > now - day) continue;
      learned.set(host, now);
      changed = true;
    }
    if (!changed) return;
    if (learned.size > 18) {
      // Evict failures before untested names. Keep the fastest working names
      // even when a manifest supplies a large batch of new mirrors.
      const best = new Map();
      for (const [route, score] of Object.entries(scores)) {
        const host = route.slice(route.lastIndexOf("/") + 1);
        if (learned.has(host)) best.set(host, Math.max(best.get(host) ?? -1, score));
      }
      history = new Map([...learned].sort(([a, at], [b, bt]) =>
        (best.get(b) || 0) - (best.get(a) || 0) || bt - at).slice(0, 18));
    }
    write("mirrors", Object.fromEntries(history));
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

  // Qualities sharing a signature source also share the ranking. Cache names
  // and scores only, and build the selected URL from each track's own bytes.
  const rankings = new Map();
  function verifiedMirrors(entries, limit = Infinity) {
    const source = mayProbe && country && sourceFor(entries);
    const verified = [];
    if (!source) return verified;
    let ranked = rankings.get(source.pool);
    if (!ranked) {
      ranked = [];
      for (const route in scores) {
        if (!(scores[route] > 0) || !route.startsWith(source.pool)) continue;
        const host = route.slice(source.pool.length);
        if (!builtins.has(host) && !recentMirrors().has(host)) continue;
        const candidate = { host, region: classify(host).region, score: scores[route] };
        candidate.priority = tier(candidate, country, prefs.vod);
        if (candidate.priority < 4) ranked.push(candidate);
      }
      rankings.set(source.pool, ranked.sort(compareVod));
    }
    for (const { host, score, priority } of ranked) {
      if (entries.some(e => e.host === host)) continue;
      const entry = mirror(source, host);
      if (!entry) continue;
      entry.score = score;
      entry.priority = priority;
      verified.push(entry);
      if (verified.length === limit) break;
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
    rememberMirrors, recentMirrors, sourceFor, mirror, verifiedMirrors };
}

function canSchedule({ metrics, country, mayProbe, now, net }, kind) {
  if (!mayProbe || (metrics.retryPath === net.path && metrics.retryAt > now)) return false;
  return metrics.path !== net.path || ((country || !(metrics.geoUntil > now)) &&
    (!(metrics[kind]?.nextAt > now) || (kind === "vod" && metrics.vod.reserve > 0)));
}

function dispatch(state, kind, groups, sample) {
  const { metrics, now, write } = state;
  if (typeof $httpAPI !== "function" || metrics.job) return;
  if (metrics.retryPath === state.net.path && metrics.retryAt > now) return;
  const due = canSchedule(state, kind) ? groups.filter(group => group.due).sort(state.byCoverage) : [];
  if (metrics.geoUntil > now && metrics.path === state.net.path && !due.length) return;

  // Pin one comparison per format until the worker takes it. A prefetch
  // may replace the panel snapshot while the exit lookup is in flight.
  const queued = due.filter((group, i) => due.findIndex(g => g.format === group.format) === i);
  metrics.job = { kind, queued: true, sample, groups: queued, until: now + 22000,
    followup: kind === "vod" && queued.length > 0 && (!(metrics.vod?.nextAt > now) || metrics.vod.reserve > 1) };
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
  const audioSources = new Map();
  let blocked = 0;
  let primary, reason, videoHosts, video;
  const dynamic = kind === "vod" && HAS_ROUTE && prefs.switchSince && mayProbe;
  const job = state.metrics.job;
  const pendingHosts = job?.kind === "vod" ? job.hosts || job.groups?.[0]?.hosts : undefined;
  const pendingPool = job?.pool || job?.groups?.[0]?.pool;
  const canStart = !job && typeof $httpAPI === "function" && canSchedule(state, kind);
  const canJoin = job?.followup && job.until > now + 6500;
  let session, comparison;
  let routeMode = dynamic ? (allowRoutes ? "single" : "storage") : undefined;
  let routeBytes = 0;

  function vodDue(group, extra = []) {
    const allowed = host => !(override?.avoid && override.target === host);
    const native = group.hosts.filter(host => allowed(host) && scores[host] !== -1);
    if (!native.length) return false;
    if (state.metrics.vod?.nextAt > now && (native.some(host => scores[host] > 0) ||
        extra.some(host => allowed(host) && scores[group.pool + host] > 0))) return false;
    if (native.length > 1 && native.some(host => scores[host] == null)) return true;
    return extra.some(host => allowed(host) && !group.hosts.includes(host) && scores[group.pool + host] == null);
  }

  // Build just one pool after reading all tracks. A mirror found on an audio
  // track or another quality is a name, never a URL for this video.
  function expand(group) {
    const names = [...state.recentMirrors().keys(), ...state.builtins];
    // Keep the previous winner in the comparison during an exit refresh.
    // The worker discards its score if the exit actually changed.
    const row = host => state.metrics.routes[group.pool + host];
    const pinned = [], pending = [], measured = [], cooling = [];
    for (const host of names) {
      if (group.hosts.includes(host)) continue;
      hosts.delete(host);
      const score = row(host)?.score;
      if (host === override?.target || host === primary) pinned.push(host);
      else if (score == null) pending.push(host);
      else if (score < 0) cooling.push(host);
      else measured.push(host);
    }
    const last = host => row(host)?.at || 0;
    pending.sort((a, b) => last(a) - last(b) || Number(sources.has(b)) - Number(sources.has(a)));
    measured.sort((a, b) => row(b).score - row(a).score);
    // A lone new native host on another quality needs its own reference
    // transfer. Leave room for it within the same 12-sample budget.
    let slots = 12 - hosts.size;
    if (groups.length > 1) {
      const covered = new Set(group.hosts);
      for (const other of groups) {
        if (other === group || other.hosts.length < 2) continue;
        const fresh = other.hosts.filter(host => hosts.has(host) && !covered.has(host));
        if (fresh.length === 1) slots--;
        for (const host of fresh) covered.add(host);
      }
    }
    // Reserve room for the winner and a new mirror. Keep failed hosts
    // available for a manual retry before filling the remaining slots.
    group.extra = [...pinned, ...measured.slice(0, 1), ...pending.slice(0, 1), ...cooling,
      ...measured.slice(1), ...pending.slice(1)].slice(0, Math.max(0, slots));
    group.discovered = group.extra.filter(host => sources.has(host));
  }

  function localUrl(choices, hasVerifiedMirror) {
    if (routeMode === "storage") return;
    const first = choices[0];
    if (!redirectable(first, now + 30000)) {
      if (routeMode === "single") routeMode = "invalid";
      return;
    }
    const source = state.sourceFor(choices);
    const exploring = source && (((canStart || canJoin) && groups.some(g => g.pool === source.pool && g.due)) ||
      (pendingPool === source.pool && pendingHosts?.includes(first.host)));
    // Keep stable cache hits direct. Retain a route only for an active
    // preference, recent failure, or explicit request for retry recovery.
    const watch = prefs.rescue || override || choices.some(e => e.score === -1);
    if (!watch && !exploring && (hasVerifiedMirror || (first.score > 0 && choices.some(e => e.host !== first.host &&
        e.path === first.path && e.score > 0 && e.priority < 4 && redirectable(e, now + 30000))))) {
      routeMode = "cached";
      return;
    }
    const mirrors = new Map();
    for (const e of choices) {
      if (e.path === first.path && !mirrors.has(e.host) && redirectable(e, now + 30000)) mirrors.set(e.host, e);
      if (mirrors.size === 12) break;
    }
    const standby = watch && hasVerifiedMirror;
    if (mirrors.size < 2 && !exploring && !standby) {
      if (routeMode === "single" && choices.some(e => e.host && e.host !== first.host)) {
        routeMode = choices.some(e => e.host && e.host !== first.host && e.path === first.path) ? "invalid" : "path";
      }
      return;
    }
    const alternatives = [...mirrors.values()].filter(e => e.host !== first.host && e.priority < 4);
    if (first.priority >= 4 || (!alternatives.length && !exploring && !standby)) {
      if (routeMode !== "idle" && routeMode !== "cached") {
        routeMode = [...mirrors.values()].some(e => e.priority === 4) ? "avoided" : "failed";
      }
      return;
    }
    // A running comparison can also pick up a newly arrived manifest
    // when it still has a spare round and enough time.
    const covers = list => list.includes(first.host) && (alternatives.some(e => list.includes(e.host)) ||
      (exploring && list.includes(source.host)));
    const group = (canStart || canJoin) && groups.find(g => g.due && covers(g.hosts) &&
      (!comparison || comparison.hosts.every(host => g.hosts.includes(host))));
    if (!group && !(pendingHosts && covers(pendingHosts)) && !standby &&
        !(watch && alternatives.some(e => e.score > 0))) {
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
    // A later quality may be the first to supply a usable signed template,
    // even if the same two hosts were already seen on an unsigned track.
    const newPool = !format && !groups.some(g => g.pool) && choices.some(e => e.pool);
    if (!newPool && choices.every(e => !e.host || sampled.has(e.route))) return;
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
    if (entries.length < (format || source ? 1 : 2)) return;
    if (!(source && newPool) && entries.every(e => sampled.has(e.route))) return;
    for (const e of entries) sampled.add(e.route);
    // Drop redundant subsets when a later quality offers more mirrors.
    for (let i = groups.length - 1; i >= 0; i--) {
      const group = groups[i];
      if (group.format === format && (!group.pool || source) && group.hosts.every(host => seen.has(host))) {
        groups.splice(i, 1);
      }
    }
    const group = {
      format, hosts: [...seen], urls: entries.map(e => e.url), pool: source?.pool,
      incumbent: dynamic && !format ? entries[0].host : undefined,
      regions: new Set(entries.map(e => e.region)).size,
      until: Math.min(now + 7 * MINUTE, ...entries.map(e => e.deadline - 15000)),
    };
    if (format) {
      const first = entries.find(entry => entry.priority < 4);
      group.due = first && !first.score;
    } else if (dynamic && (canStart || canJoin)) {
      // The response must decide whether to offer a local route now.
      group.due = vodDue(group, source ? [...state.builtins, ...state.recentMirrors().keys()] : []);
    }
    groups.push(group);
  }

  // Always keep the native URLs, even when a verified mirror wins.
  function choose(items, getUrl, probe = false, format = "", audioKind) {
    const choices = [];
    // Count before filtering. The same CDN usually appears on many tracks.
    const videoTrack = kind === "vod" && probe;
    if (videoTrack) {
      if (!video) {
        // Protobuf fields can arrive in any order. Prefer video over audio.
        hosts.clear();
        primary = undefined;
        video = { tracks: 0, maxUrls: 0, unknown: 0, expired: 0 };
      }
      video.tracks++;
      video.maxUrls = Math.max(video.maxUrls, items.length);
    }
    for (const item of items) {
      const entry = media(getUrl(item), format);
      if (entry.peer) {
        blocked++;
        continue;
      }
      if (kind === "vod" && entry.pool && entry.deadline > now + 30000) sources.add(entry.host);
      if (videoTrack) {
        if (!entry.host) video.unknown++;
        else if (entry.deadline <= now) video.expired++;
      }
      entry.item = item;
      // Plain host scores belong to VOD only. FLV shares no HLS health data.
      if (kind === "live" && entry.host && item.stream_ttl > 0) {
        entry.deadline = Math.min(entry.deadline, now + item.stream_ttl * 1000);
      }
      if (format) {
        entry.score = scores[entry.route];
        const row = entry.score === 1 ? state.metrics.routes[entry.route] : null;
        entry.segFailed = !!row?.segmentFailed;
      }
      if (kind === "vod") state.rankVod(entry);
      else {
        const base = tier(entry, country, override);
        entry.priority = entry.deadline <= now ? 6 : entry.score === -1 ? 5 :
          base === 4 ? 4 : entry.segFailed ? 3.5 : base;
        if (!format && entry.host && entry.deadline > now && entry.priority < 4 && /\.flv$/i.test(entry.path)) {
          health.set("live:direct", true);
        }
      }
      choices.push(entry);
    }
    if (!choices.length) return [];
    if (choices.length > 1) choices.sort(kind === "vod" ? state.compareVod : (a, b) => a.priority - b.priority);
    const first = choices[0];
    if (format && first.priority < 3.5) {
      // Playlist times are comparable within a region. Crossing regions
      // requires a manual measurement of actual media on both routes.
      let best = first;
      for (const entry of choices) {
        if (entry === best || entry.score !== 1 || entry.segFailed || entry.priority >= 3.5 ||
            (first.priority === -1 && entry.priority !== -1)) continue;
        const a = best.score === 1 ? state.metrics.routes[best.route] : null;
        const b = state.metrics.routes[entry.route];
        if (a?.mbps && b.mbps) {
          if (b.mbps >= a.mbps * 1.25) best = entry;
        } else if (b.mbps && !a?.mbps && entry.priority <= best.priority) {
          best = entry;
        } else if (a && !a.mbps && !b.mbps && entry.priority === best.priority && b.ms * 1.25 < a.ms) {
          best = entry;
        }
      }
      if (best !== first) {
        choices.splice(choices.indexOf(best), 1);
        choices.unshift(best);
      }
    }
    if (format) {
      const info = health.get(format) || { allFailed: true, knownFailed: false, best: null };
      for (const entry of choices) {
        if (entry.deadline <= now || entry.priority === 4) continue;
        if (entry.score === -1 || entry.segFailed) info.knownFailed = true;
        else info.allFailed = false;
      }
      const win = choices[0];
      const winRow = win.score === 1 ? state.metrics.routes[win.route] : null;
      const candidate = {
        priority: win.priority,
        rank: win.deadline <= now ? 5 : win.score === -1 ? 4 : win.priority === 4 ? 3 :
          win.segFailed ? 2 : winRow?.mbps > 0 ? 0 : 1,
        mbps: winRow?.mbps || 0,
      };
      const prev = info.best;
      if (!prev || candidate.rank < prev.rank ||
          (candidate.rank === prev.rank && (candidate.priority < prev.priority ||
            (candidate.priority === prev.priority && candidate.mbps > prev.mbps)))) {
        info.best = candidate;
      }
      health.set(format, info);
    }
    let verified = videoTrack && state.verifiedMirrors(choices, 1)[0];
    if (audioKind && prefs.audio && mayProbe) {
      const source = state.sourceFor(choices);
      if (source && !audioSources.has(audioKind)) audioSources.set(audioKind, source);
      // The video ranking is a hint, not proof this audio type is served.
      const audio = state.metrics.audio?.[audioKind];
      if (source && audio?.until > now) {
        const best = state.verifiedMirrors(choices, 1)[0];
        if (best && best.route === audio.route) verified = best;
      }
    }
    const winner = verified && state.compareVod(verified, first) < 0 ? verified : first;
    if (videoTrack || !video) {
      if (!primary && kind === "vod" && winner.host) {
        primary = winner.host;
        if (probe) videoHosts = choices.filter(e => e.host && e.deadline > now).slice(0, 12).map(e => e.host);
        reason = winner.priority === -1 ? "按临时偏好排序" : winner.score > 0 ? "按实测速度排序" :
          country ? "按出口地区排序" : "保留原始顺序";
      }
      for (const { host, region, deadline } of choices) {
        if (host && deadline > now && hosts.size < 12 && !hosts.has(host)) hosts.set(host, region || null);
      }
    }
    // Keep a recent sample so enabling mobile data immediately allows a
    // manual check. The worker rechecks consent before each transfer batch.
    if (probe && (mayProbe || net.onCell)) collect(choices, format);
    const ordered = choices.map(entry => entry.item);
    const local = dynamic && probe && localUrl(choices, !!verified);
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
    if (kind === "vod") {
      // Test the pool once per round using one intact native representation.
      // Keep synthesized signed URLs out of the snapshot and the job queue.
      if (sources.size) state.rememberMirrors(sources);
      const pool = comparison?.pool && groups.includes(comparison) ? comparison :
        groups.filter(g => g.pool).sort(state.byCoverage)[0];
      if (pool) {
        expand(pool);
        for (const [type, source] of audioSources) {
          if (source.pool === pool.pool) (pool.audio ||= []).push({ type, url: source.url });
        }
      }
      for (let i = groups.length - 1; i >= 0; i--) {
        const group = groups[i];
        if ((group.hosts.length < 2 && !group.extra?.length) || (pool && group !== pool &&
            group.hosts.every(host => pool.hosts.includes(host) || !hosts.has(host)))) {
          groups.splice(i, 1);
        } else group.due = vodDue(group, group.extra);
      }
      if (comparison && !groups.includes(comparison)) comparison = undefined;
    }
    if (sampled.size < 2 && groups.length && !groups[0].extra?.length) groups[0].due = false;
    const seen = { net: net.id, epoch: prefs.epoch, at: now, sample: Math.random().toString(36).slice(2),
      primary, blocked, reason, hosts: Object.fromEntries(hosts), groups, videoHosts, video,
      routeMode: session ? "mapped" : routeMode, session: session?.id, switchSince: prefs.switchSince };
    if (write(kind + "Sample", seen) && hosts.size) dispatch(state, kind, comparison ? [comparison] : groups, seen.sample);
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

  function trackUrls(track, video, audioKind) {
    if (!track || typeof track !== "object") return true;
    const bases = ["base_url", "baseUrl", "url"].filter(key => typeof track[key] === "string");
    const backups = ["backup_url", "backupUrl"].filter(key => Array.isArray(track[key]));
    const originals = [...bases.map(key => track[key]), ...backups.flatMap(key => track[key])];
    if (!originals.length) return true;
    const urls = choose([...new Set(originals.filter(Boolean))], value => value, video && bases.length > 0,
      "", bases.length ? audioKind : undefined);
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
    if ((video || audioKind) && bases.length && !backups.length && rest.length) {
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

  for (const [group, key, audioKind] of [[dash, "video"], [dash, "audio", "standard"],
      [dash?.dolby, "audio", "dolby"], [dash?.flac, "audio", "flac"]]) {
    const tracks = group?.[key];
    if (Array.isArray(tracks)) {
      group[key] = tracks.filter(track => trackUrls(track, key === "video", audioKind));
    } else if (tracks && !trackUrls(tracks, false, audioKind)) {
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
  const usableFlv = new Set();
  play.stream = play.stream.filter(stream => {
    if (!Array.isArray(stream.format)) return true;
    stream.format = stream.format.filter(format => {
      if (!Array.isArray(format.codec)) return true;
      const hls = stream.protocol_name === "http_hls" && ["ts", "fmp4"].includes(format.format_name);
      const flv = stream.protocol_name === "http_stream" && format.format_name === "flv";
      format.codec = format.codec.filter(codec => {
        if (!Array.isArray(codec.url_info) || typeof codec.base_url !== "string") return true;
        const before = codec.url_info;
        if (flv) health.delete("live:direct");
        codec.url_info = choose(before, item => item.host + codec.base_url + (item.extra || ""),
          hls, hls ? format.format_name : "");
        if (flv && health.get("live:direct")) usableFlv.add(stream);
        if (!codec.url_info.length || before.length !== codec.url_info.length ||
            codec.url_info.some((item, i) => item !== before[i])) changed = true;
        return codec.url_info.length > 0;
      });
      if (!format.codec.length) changed = true;
      return format.codec.length > 0;
    });
    if (stream.protocol_name === "http_hls" && stream.format.length > 1) {
      const before = stream.format.slice();
      stream.format.sort((a, b) => {
        const ha = health.get(a.format_name)?.best;
        const hb = health.get(b.format_name)?.best;
        if (!ha || !hb) return 0;
        const ap = ha.priority === -1 ? -1 : 0;
        const bp = hb.priority === -1 ? -1 : 0;
        if (ap !== bp) return ap - bp;
        if (ha.rank === 0 && hb.rank === 0) {
          if (hb.mbps >= ha.mbps * 1.25) return 1;
          if (ha.mbps >= hb.mbps * 1.25) return -1;
          return 0;
        }
        return ha.rank - hb.rank;
      });
      if (stream.format.some((item, i) => item !== before[i])) changed = true;
    }
    if (!stream.format.length) changed = true;
    return stream.format.length > 0;
  });
  const hlsStreams = play.stream.filter(stream => stream.protocol_name === "http_hls");
  const allHlsFailed = hlsStreams.length > 0 && hlsStreams.every(stream =>
    Array.isArray(stream.format) && stream.format.length > 0 && stream.format.every(format => {
      const info = health.get(format.format_name);
      return info?.knownFailed && info.allFailed;
    }));
  if (allHlsFailed && usableFlv.size) {
    const before = play.stream.slice();
    play.stream.sort((a, b) => Number(usableFlv.has(b)) - Number(usableFlv.has(a)));
    if (play.stream.some((item, i) => item !== before[i])) changed = true;
  }
  return changed;
}

// Protobuf wire fields for the unary playback and detail APIs. Keep unhandled fields as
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
  const header = [];
  for (let value of [id * 8 + 2, bytes.length]) {
    while (value >= 128) {
      header.push((value & 127) | 128);
      value >>>= 7;
    }
    header.push(value);
  }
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

// The iPad client also sends mobi_app/iphone. Only trust its model marker.
function isPadPlayer() {
  const headers = $request.headers || {};
  const key = Object.keys(headers).find(name => name.toLowerCase() === "user-agent");
  return key && /(?:^|\s)model\/iPad(?:\d|\s|$)/i.test(headers[key]);
}

// PlayArcConf.small_window_conf.unsupport_scene is a repeated integer.
// Drop only scene 1 observed on iPad. Leave support and disable flags alone.
function removeWindowScene(bytes) {
  const parts = [];
  let changed = false;
  for (const { id, wire, value, raw } of fields(bytes)) {
    if (id === 4 && wire === 0 && value === 1) {
      changed = true;
      continue;
    }
    if (id === 4 && wire === 2 && value.length) {
      if (value[value.length - 1] & 128) return bytes;
      // In a packed varint list, 01 may also terminate a larger number.
      const keep = value.filter((byte, i) => byte !== 1 || (i > 0 && (value[i - 1] & 128)));
      if (keep.length !== value.length) {
        changed = true;
        if (keep.length) parts.push(bytesField(id, keep));
        continue;
      }
    }
    parts.push(raw);
  }
  return changed ? join(parts) : bytes;
}

function enableNewWindow(config) {
  const parts = fields(config);
  const flags = parts.filter(f => f.id === 11);
  if (flags.some(f => f.wire !== 0) || flags[flags.length - 1]?.value === 1) return config;
  const keep = parts.filter(f => f.id !== 11).map(f => f.raw);
  return join([...keep, Uint8Array.of(11 * 8, 1)]);
}

// Surge runs one response script. Keep the legacy View ad filters here
// because this exact endpoint otherwise bypasses Biliverse ADBlock.
function viewReply(bytes, newWindow, cleanAds) {
  const handlers = {};
  if (newWindow) handlers[25] = enableNewWindow;
  if (cleanAds) {
    for (const id of [30, 31, 41, 48]) handlers[id] = () => null;
    const decoder = new TextDecoder();
    handlers[10] = item => {
      for (const { id, wire, value } of fields(item)) {
        if (wire !== 2) continue;
        if (id === 28 || (id === 32 && value.length)) return null;
        if (id === 7 && ["cm", "game"].includes(decoder.decode(value))) return null;
      }
      return item;
    };
    handlers[32] = tab => fields(tab).some(f =>
      (f.id === 2 && f.wire === 0 && f.value === 3) || (f.id === 11 && f.wire === 2)) ? null : tab;
  }
  return rewrite(bytes, handlers);
}

function playReply(bytes, choose, url, pipScene) {
  const decoder = new TextDecoder("utf-8", { fatal: true });
  const cleanAds = $argument !== "false";
  function track(msg, base, audioKind) {
    const parts = fields(msg);
    const isUrl = field => field.wire === 2 && (field.id === base || field.id === base + 1);
    const links = parts.filter(isUrl);
    if (!links.length) return msg;
    const main = links.find(field => field.id === base && field.value.length);
    const ordered = links.filter(field => field.id === base + 1 && field.value.length);
    if (main) ordered.unshift(main);
    const urls = choose(ordered, field => decoder.decode(field.value), base === 1 && !!main,
      "", main ? audioKind : undefined);
    if (!urls.length) return null;
    if (main && urls.length === links.length && urls.every((field, i) => field === ordered[i])) return msg;
    const newFields = urls.map((field, i) => bytesField(i ? base + 1 : base,
      typeof field === "string" ? new TextEncoder().encode(field) : field.value));
    return join(parts.flatMap(field => field === links[0] ? newFields : isUrl(field) ? [] : [field.raw]));
  }

  // @biliverse/protobuf 1.1.0: DashVideo 1/2, DashItem 2/3, ResponseUrl 4/5.
  const audio = msg => track(msg, 2, "standard");
  const optionalAudio = type => msg => rewrite(msg, { 2: item => track(item, 2, type) });
  const segments = msg => rewrite(msg, { 1: segment => track(segment, 4) }, [1]);
  const stream = msg => rewrite(msg, { 2: video => track(video, 1), 3: segments }, [2, 3]);
  const vod = msg => rewrite(msg, { 5: stream, 6: audio, 7: optionalAudio("dolby"), 9: optionalAudio("flac") });
  function fragment(msg) {
    const info = fields(msg).find(field => field.id === 1 && field.wire === 2);
    if (cleanAds && info && fields(info.value).some(f => f.id === 3 && f.wire === 0 && f.value === 1)) {
      return null;
    }
    return rewrite(msg, { 2: vod });
  }
  const handlers = { 1: vod };
  if (pipScene && url.endsWith("/bilibili.app.playurl.v1.PlayURL/PlayView") && isPadPlayer()) {
    handlers[5] = arc => rewrite(arc, { 23: removeWindowScene });
  }
  if (url.endsWith("/PlayViewUnite")) {
    if (cleanAds) handlers[9] = view => rewrite(view, { 2: () => null });
    handlers[10] = list => rewrite(list, { 1: fragment });
  } else if (cleanAds && url.includes("/bilibili.pgc.")) {
    handlers[5] = view => rewrite(view, { 8: () => null });
    handlers[6] = extra => rewrite(extra, { 3: () => new Uint8Array() });
  }
  return rewrite(bytes, handlers);
}

function grpcPayload(frame) {
  if (frame.length < 5 || frame[0] > 1 ||
      new DataView(frame.buffer, frame.byteOffset).getUint32(1) !== frame.length - 5) return;
  let bytes = frame.subarray(5);
  if (frame[0]) {
    if (bytes.length < 18 || bytes[0] !== 31 || bytes[1] !== 139 ||
        new DataView(bytes.buffer, bytes.byteOffset).getUint32(bytes.length - 4, true) > 2097152) return;
    bytes = $utils.ungzip(bytes);
    if (!bytes || bytes.length > 2097152) return;
  }
  return bytes;
}

function packGrpc(result) {
  // gRPC allows each message to be uncompressed even with grpc-encoding: gzip.
  const out = new Uint8Array(5 + result.length);
  new DataView(out.buffer).setUint32(1, result.length);
  out.set(result, 5);
  return out;
}

function grpcFrame(frame, transform) {
  const bytes = grpcPayload(frame);
  if (!bytes) return;
  const result = transform(bytes);
  return result === bytes ? frame : packGrpc(result);
}

// PlayView carries VideoVod fields inline. Only translate known ordinary
// UGC requests; never discard an unfamiliar mode or a restriction flag.
function uniteRequest(frame) {
  if (!frame?.length || frame.length > 32768) return;
  const bytes = grpcPayload(frame);
  if (!bytes || bytes.length > 32768) return;
  const vod = [], source = [], values = new Map();
  for (const { id, wire, value, raw } of fields(bytes)) {
    if (values.has(id)) return;
    values.set(id, value);
    if (id === 9 || id === 10) {
      if (wire !== 2) return;
      source.push(bytesField(id - 7, value));
    } else if (wire !== 0 || !Number.isSafeInteger(value) || raw[0] !== id * 8) {
      return;
    } else if (id === 6 || id === 11 || id === 13) {
      if (value) return; // Download, teenagers mode, Story.
    } else if (id <= 8) {
      vod.push(raw);
    } else if (id === 12 || id === 14) {
      // prefer_codec_type and voice_balance are fields 9 and 10 in VideoVod.
      vod.push(Uint8Array.of((id === 12 ? 9 : 10) * 8), raw.subarray(1));
    } else return;
  }
  const aid = values.get(1), cid = values.get(2);
  if (!aid || !cid) return;
  return { aid, cid, body: packGrpc(join([bytesField(1, join(vod)), ...source])) };
}

function part(parts, id, wire = 2) {
  const found = parts.filter(f => f.id === id);
  if (!found.length) return;
  if (found.length !== 1 || found[0].wire !== wire) throw Error("protobuf");
  return found[0].value;
}

function controlMap(bytes) {
  const map = new Map();
  if (!bytes) return map;
  for (const f of fields(bytes)) {
    if (f.id !== 1) continue;
    if (f.wire !== 2) throw Error("control");
    const entry = fields(f.value);
    const key = part(entry, 1, 0), value = part(entry, 2);
    if (!key || !value) continue;
    if (map.has(key)) throw Error("control");
    map.set(key, value);
  }
  return map;
}

// Unite uses ConfType keys for both maps. PlayView has two different
// positional layouts. Keep arc restrictions separate from device choices.
function legacyControls(arc, device) {
  const limits = [], choices = [];
  for (let slot = 1; slot <= 31; slot++) {
    // Background play moved from slot 1 to key 9. Screen recording has
    // slot 29 only in PlayArcConf, before colour filters and lossless.
    const type = slot === 1 ? 9 : slot <= 9 ? slot - 1 : slot;
    const arcType = slot === 29 ? 34 : slot >= 30 ? slot - 1 : type;
    if (arc.has(arcType)) limits.push(bytesField(slot, arc.get(arcType)));
    if (slot > 30 || !device.has(type)) continue;
    const choice = part(fields(device.get(type)), 1);
    const permission = fields(arc.get(type) || []);
    const show = part(permission, 1, 0) === 1 && !part(permission, 2, 0);
    // Old clients expect both the visibility/switch and the typed value.
    // Preserve an explicit false oneof, distinct from an absent choice.
    const cloud = [Uint8Array.of(8, +show, 16, type, 26, 2, 8, +show)];
    if (choice?.length) cloud.push(bytesField(4, choice));
    choices.push(bytesField(slot, join(cloud)));
  }
  return [bytesField(2, join(choices)), bytesField(5, join(limits))];
}

function legacyReply(frame, request) {
  const data = grpcPayload(frame);
  if (!data) return;
  const parts = fields(data);
  const info = part(parts, 1), arc = part(parts, 6);
  if (!info || !arc || part(parts, 7)?.length || part(parts, 10)?.length) return;
  const video = fields(arc);
  if (part(video, 1, 0) !== 1 || part(video, 2, 0) !== request.aid ||
      part(video, 3, 0) !== request.cid || part(video, 4, 0) || part(video, 5, 0) ||
      part(video, 6)?.length || part(video, 9, 0)) return;
  const limits = controlMap(part(parts, 2)), choices = controlMap(part(parts, 3));
  if (!limits.size || !choices.size) return;
  // VodInfo and VideoInfo share DASH wire fields. Do not copy the other
  // top-level fields by number (e.g. Unite supplement 5 is NOT play_arc).
  const result = [bytesField(1, info), ...legacyControls(limits, choices)];
  const event = part(parts, 4);
  if (event) result.push(bytesField(6, event));
  return packGrpc(join(result));
}

// Check again after normal CDN selection: PCDN removal may have dropped
// the selected video or its audio. Do not publish a broken local reply.
function checkDash(reply) {
  const info = fields(part(fields(reply), 1));
  const quality = part(info, 1, 0);
  const decoder = new TextDecoder();
  const hasUrl = bytes => bytes && /^(?:https?:)?\/\/[^/\s]+\//i.test(decoder.decode(bytes));
  const audio = new Set();
  for (const f of info) {
    if (f.id !== 6) continue;
    const track = fields(f.value);
    const id = part(track, 1, 0);
    if (id && hasUrl(part(track, 2))) audio.add(id);
  }
  if (quality && audio.size) {
    for (const f of info) {
      if (f.id !== 5) continue;
      const stream = fields(f.value), dash = part(stream, 2);
      if (!dash) continue;
      const meta = fields(part(stream, 1)), track = fields(dash);
      const audioId = part(track, 7, 0);
      if (part(meta, 1, 0) === quality && !part(meta, 4, 0) &&
          hasUrl(part(track, 1)) && (!audioId || audio.has(audioId))) return;
    }
  }
  throw Error("dash");
}

// Send only to the same gRPC origin. No redirects, cookie jar, header
// persistence or replay of authentication data on another connection target.
function fetchUnite(body) {
  const headers = { "content-type": "application/grpc", te: "trailers", "grpc-accept-encoding": "gzip" };
  for (const [key, value] of Object.entries($request.headers)) {
    const name = key.toLowerCase();
    if (/^(?:x-bili-[a-z0-9-]+|authorization|buvid|user-agent)$/.test(name)) headers[name] = value;
  }
  return new Promise(resolve => {
    $httpClient.post({
      url: "https://grpc.biliapi.net/bilibili.app.playerunite.v1.Player/PlayViewUnite",
      headers, body, timeout: 3, "binary-mode": true, "auto-cookie": false, "auto-redirect": false,
    }, (error, res, data) => {
      if (error || !res) return resolve({ reason: "新版接口超时或连接失败" });
      if (res.status !== 200) return resolve({ reason: "新版接口 HTTP " + Number(res.status) });
      const status = Object.entries(res.trailers || res.headers || {}).find(
        ([key]) => key.toLowerCase() === "grpc-status");
      if (!status) return resolve({ reason: "未收到 gRPC 状态" });
      if (String(status[1]) !== "0") return resolve({ reason: "新版接口 gRPC " + Number(status[1]) });
      if (!data?.length || data.length > 524288) return resolve({ reason: "新版响应大小异常" });
      resolve({ frame: data });
    });
  });
}

async function tryUnite() {
  if (!GRPC_TRAILERS || $request.method !== "POST" || !isPadPlayer() ||
      JSON.parse($persistentStore.read("SelfSurge.BiliPlayback.preferences") || "null")?.unite !== true) return {};
  const { read, write, net, now, network } = playbackState();
  const last = read("uniteResult");
  if (last?.path === net.path && last.until > now) return {};
  function fallback(reason, cooldown = false) {
    const at = Date.now();
    write("uniteResult", { at, path: net.path, reason, until: cooldown ? at + 60000 : 0 });
    return {};
  }
  let reason = "请求格式或模式不支持";
  try {
    const request = uniteRequest($request.body);
    if (!request) return fallback(reason);
    reason = "新版接口调用失败";
    const result = await fetchUnite(request.body);
    if (!read("preferences")?.unite || network().path !== net.path) return {};
    if (!result.frame) return fallback(result.reason, true);
    reason = "新版响应不兼容";
    const original = legacyReply(result.frame, request);
    if (!original) return fallback(reason);
    reason = "缺少可用的音视频轨道";
    const converted = processResponse(true, { status: 200, body: original, converted: true });
    const at = Date.now();
    write("uniteResult", { at, path: net.path, ms: at - now });
    return { response: { status: 200, headers: { "content-type": "application/grpc" },
      trailers: { "grpc-status": "0" }, body: converted.body || original } };
  } catch {
    // A parse error must pass the original bytes and headers through unchanged.
    return fallback(reason);
  }
}

function processResponse(allowRoutes = true, response = $response) {
  if (response.status !== 200 || !response.body) return {};
  if ($request.url.endsWith("/bilibili.app.view.v1.View/View")) {
    const cleanAds = $argument !== "false";
    const newWindow = isPadPlayer() &&
      JSON.parse($persistentStore.read("SelfSurge.BiliPlayback.preferences") || "null")?.pipNew === true;
    if (!newWindow && !cleanAds) return {};
    const body = grpcFrame(response.body, bytes => viewReply(bytes, newWindow, cleanAds));
    return body && body !== response.body ? { body } : {};
  }
  const live = $request.url.includes("/getRoomPlayInfo");
  const state = playbackState();
  const { choose, record, health, saveRoutes } = manifest(state, live ? "live" : "vod", allowRoutes);
  let body = response.body;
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
    body = grpcFrame(body, bytes => {
      const result = playReply(bytes, choose, $request.url, state.prefs.pipScene);
      if (response.converted) checkDash(result);
      return result;
    });
    if (!body) return {};
  }
  // Never publish an unresolvable local address. Rebuild from the original
  // input on storage failure, retaining PCDN filtering and native fallbacks.
  if (!saveRoutes()) return processResponse(false, response);
  try {
    record(firstLiveHost);
  } catch {
    // A scheduling or storage failure must not undo the PCDN filtering.
    console.log("SelfSurge Bilibili: could not record playback");
  }
  return body === response.body ? {} : { body };
}

// A manifest can contain several qualities with overlapping CDN lists.
// Only offer shortcuts for hosts that the selected track can actually use.
function reliefGroup(state, seen, host) {
  const last = seen.session && routeLog(state)[0];
  let track;
  if (last?.key.startsWith(seen.session)) {
    const session = state.read("route." + seen.session[0]);
    if (session?.id !== seen.session || last.host !== host) return;
    track = session.tracks[parseInt(last.key.slice(-2), 16)]?.map(url => state.media(url));
    if (!track?.length) return;
  }
  const pool = track && state.sourceFor(track)?.pool;
  return seen.groups.find(group => {
    if (!group.hosts.includes(host) && !group.extra?.includes(host)) return false;
    if (!track) return group.hosts.every(name => seen.videoHosts?.includes(name));
    return (!group.extra?.length || group.pool === pool) &&
      group.hosts.every(name => track.some(entry => entry.host === name));
  });
}

// Manual checks and automatic sampling use the same network and content
// guards. Only a playback response can enqueue an automatic job.
async function runProbe(state, manualKind, sample, quickHost) {
  const { net, prefs, metrics, now, read, write, snapshot, network, mayProbe, media, tier, MINUTE } = state;
  const manual = !!manualKind;
  if (manual && metrics.job) return "正在检测，请稍后刷新";
  if (!manual && !metrics.job?.queued) return;
  const kind = manualKind || metrics.job.kind;
  const geoOnly = kind === "geo";
  const seen = manual && !geoOnly && snapshot(kind);
  if (manual && !geoOnly) {
    if (!mayProbe) return "当前网络未开启测速";
    if (!sample || seen?.sample !== sample) return "清单已更新，请确认新清单后再测速";
    if (!seen.groups.length) return "测速样本已过期，请重新打开视频或直播间";
  }
  let groups = manual ? seen?.groups : metrics.job.groups;
  if (quickHost) {
    const group = reliefGroup(state, seen, quickHost);
    if (!group) return "该线路没有可比较的同档样本，请重新打开视频";
    groups = [group];
  }
  const pool = kind === "vod" && groups?.find(group => group.extra?.length)?.pool;
  const audioGroup = !quickHost && prefs.audio && pool && groups.find(group => group.pool === pool && group.audio?.length);
  const job = { kind, id: Math.random(), until: now + 21000, sample: manual ? sample : metrics.job.sample,
    followup: !manual && metrics.job.followup,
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
  const retryMinutes = [2, 30, 360, 1440];

  function sameNetwork() {
    const current = network();
    return current.id === net.id && current.path === net.path;
  }

  function active() {
    if (Date.now() + requestWindow > validUntil || !sameNetwork()) return false;
    const latest = read("preferences");
    return latest?.epoch === prefs.epoch && (net.onWifi || (net.onCell && latest.cellularAuto === true)) &&
      read("metrics")?.job?.id === job.id;
  }

  function result(item, score, detail = {}) {
    const at = Date.now();
    let ttl = score > 0 ? 30 : detail.screened ? 10 : kind === "vod" ? 2 : 5;
    // Count once per route and round, even if the second range fails.
    let failures = score > 0 ? undefined : metrics.routes[item.route]?.failures;
    if (kind === "vod" && score < 0) {
      // Congestion gets two minutes. HTTP denials can be URL-specific,
      // so reserve the longest exclusions for failed media validation.
      if (/^(请求超时|连接失败|HTTP (408|429|5\d\d))$/.test(detail.error)) {
        failures = undefined;
      } else {
        const limit = detail.error.startsWith("HTTP ") ? 2 : retryMinutes.length;
        failures = Math.min((failures || 0) + 1, limit);
        ttl = retryMinutes[failures - 1];
      }
    }
    rows[item.route] = { score, at, until: at + ttl * MINUTE, failures, ...detail };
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
    if (live && reply.status === 200 && length > size) return { error: "不支持分段" };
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

  // Spend at most 16 KiB on one audio type, after the video comparisons.
  // Only test a mirror that passed both ranges for this signature source.
  async function checkAudio(group) {
    validUntil = Math.min(group.until, deadline);
    if (Date.now() + 2 * requestWindow >= validUntil || !active()) return;
    const best = group.extra.filter(host => rows[pool + host]?.score > 0 &&
      !(prefs.vod?.avoid && prefs.vod.target === host))
      .sort((a, b) => rows[pool + b].score - rows[pool + a].score)[0];
    if (!best) return;
    const route = pool + best;
    const audio = metrics.audio ||= {};
    for (const { type, url } of group.audio) {
      if (audio[type]?.route === route && audio[type].until > now) continue;
      const source = media(url);
      if (source.pool !== pool || source.deadline < Date.now() + 15000) continue;
      const mirror = state.mirror(source, best);
      if (!mirror) continue;
      for (const offset of [0, 65536]) {
        if (!active() || !read("preferences")?.audio) return;
        const [a, b] = await Promise.all([range(source, offset, 4096), range(mirror, offset, 4096)]);
        if (a.error || b.error || a.total !== b.total || a.total < 69632 || !sameBytes(a.bytes, b.bytes)) {
          delete audio[type];
          return;
        }
      }
      audio[type] = { route, until: rows[route].until };
      return;
    }
  }

  async function measureVod(candidates) {
    // At most three automatic comparisons of 3 × 64 + 2 × 384 KiB.
    // Wider manual comparisons use half the native-only sample size.
    const small = (manual && !quickHost && !pool ? 128 : 64) * 1024;
    const maxSize = ((quickHost ? 384 : manual ? (pool ? 512 : 1024) : 384) - (audioGroup ? 16 : 0)) * 1024;
    let reference, content;

    function noControl(item) {
      // An unavailable baseline says nothing about a mirror's health.
      if (!metrics.routes[item.route]?.score) result(item, 0, { error: "原生对照失败" });
    }

    function matches(item, row, sample) {
      if (row.error) result(item, -1, row);
      else if (!sample && item.extra) noControl(item);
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
        if (!(item.score > 0)) result(item, 0, { screened: true });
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
      // A fresh winner can keep its timed score for another round. Use
      // that transfer to validate a new mirror even if its cold start lost.
      const fresh = ({ item }) => item.score > 0 && metrics.routes[item.route].until > now + 10 * MINUTE;
      const finalists = manual ? screened : [first, ...others.sort((a, b) =>
        Number(fresh(a)) - Number(fresh(b)) || b.mbps - a.mbps).slice(0, 1)];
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
          if (!(item.score > 0)) result(item, 0, { screened: true });
          return;
        }
        const row = await range(item, small, large);
        if (matches(item, row, content)) result(item, row.mbps);
      });
      return;
    }
    for (const item of candidates) {
      if (item.extra) noControl(item);
    }
  }

  async function checkLive(item) {
    const headers = { Referer: "https://live.bilibili.com/" };
    const res = await get(item.url, { ...headers, Range: "bytes=0-" + (manual ? 32767 : 4095) });
    if ((res?.status !== 200 && res?.status !== 206) || !/^\s*#EXTM3U\b/.test(res.body)) {
      result(item, -1, { error: res.error || (res.status === 200 || res.status === 206 ?
        "列表格式异常" : "HTTP " + Number(res.status)) });
      return;
    }
    result(item, 1, { ms: res.ms, segment: manual ? "无可抽测的同源分片" : undefined });
    if (!manual) return;
    if (!active()) {
      rows[item.route].segment = "未完成分片测速";
      return;
    }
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
    // A server ignoring Range or asking the player to follow a redirect
    // cannot be timed here. Neither proves that playback has failed.
    if (/^(不支持分段|HTTP 3\d\d|HTTP 416)$/.test(segment.error)) {
      rows[item.route].segment = "未抽测分片 · " + segment.error;
    } else if (segment.error) {
      rows[item.route].segment = "分片失败 · " + segment.error;
      rows[item.route].segmentFailed = true;
      rows[item.route].until = Date.now() + 5 * MINUTE;
    } else {
      delete rows[item.route].segment;
      rows[item.route].mbps = segment.mbps;
    }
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

    // Keep a native control, the fastest known alternative and a challenger.
    // Prefer newly discovered names, then the least recently tried mirror.
    const available = extra.filter(item => item.priority < 4 && item.score !== -1);
    const best = native.concat(available).filter(item => item.score > 0).sort(state.compareVod)[0];
    const last = item => metrics.routes[item.route]?.at || 0;
    const preference = item => {
      if (group.discovered?.includes(item.host) || !state.builtins.has(item.host)) return 0;
      const local = item.region === "cn" && !/mirror(?:hwo1|08c)\./.test(item.host);
      return local === (metrics.country === "CN") ? 1 : 2;
    };
    const pending = available.filter(item => item.score == null)
      .sort((a, b) => last(a) - last(b) || preference(a) - preference(b));
    const control = best?.extra ? native.find(item => item.score == null) || native[0] : native[0];
    const selected = [control];
    if (best && best !== control) selected.push(best);
    else if (native[1]) selected.push(native[1]);
    for (const item of pending.concat(native)) {
      if (selected.length === 3) break;
      if (!selected.includes(item)) selected.push(item);
    }
    return selected.sort((a, b) => Number(!!a.extra) - Number(!!b.extra));
  }

  async function automaticVod(candidates) {
    // Extra comparisons spend the reserve without extending the window.
    const supplemental = metrics.vod?.nextAt > now;
    if (supplemental) metrics.vod.reserve--;
    await measureVod(candidates);
    if (!supplemental) {
      const passed = Object.values(rows).filter(row => row.score > 0).length;
      metrics.vod = { nextAt: Date.now() + (passed < 2 ? 2 : 10) * MINUTE, reserve: 2 };
    }

    // A new playback response can replace the snapshot during a comparison.
    // Check once at completion, never wait for the next manifest.
    let sample = job.sample;
    while (metrics.vod.reserve > 0) {
      const cutoff = Date.now() + 2 * requestWindow;
      if (deadline <= cutoff) return;
      const latest = snapshot("vod");
      if (!latest || latest.sample === sample) return;
      const next = latest.groups.find(group => group.due && group.until > cutoff &&
        !group.hosts.some(host => rows[host] || metrics.routes[host]?.score > 0) &&
        !group.extra?.some(host => (rows[group.pool + host] || metrics.routes[group.pool + host])?.score > 0));
      if (!next) return;
      validUntil = Math.min(next.until, deadline);
      const fresh = candidatesFor(next);
      if (fresh.length < 2 || !active()) return;
      sample = latest.sample;
      metrics.vod.reserve--;
      await measureVod(fresh);
    }
  }

  try {
    if (geoOnly || !(metrics.geoUntil > now) || metrics.path !== net.path) {
      const country = await locate();
      if (!sameNetwork() || read("metrics")?.job?.id !== job.id) return "网络已切换，请重新检测";
      if (!country) {
        // A failed lookup cannot confirm a move. Keep the old scores
        // scoped to their previous path and throttle automatic retries.
        metrics.retryPath = net.path;
        metrics.retryAt = Date.now() + 2 * MINUTE;
        return state.country ? "未能更新出口，保留上次结果" : "未能识别出口，请稍后重试";
      }
      delete metrics.retryPath;
      delete metrics.retryAt;
      const restored = country === metrics.country && metrics.geoUntil > now;
      if (country !== metrics.country) {
        metrics.routes = {};
        delete metrics.audio;
        delete metrics.vod;
        delete metrics.live;
      }
      metrics.path = net.path;
      metrics.country = country;
      metrics.geoUntil = Date.now() + 30 * MINUTE;
      write("metrics", metrics);
      if (restored && !manual && groups?.length && groups.every(group => group.hosts.some(host =>
          metrics.routes[group.format ? host + "/" + group.format : host]?.score > 0))) return;
    }
    if (!metrics.country) return "未能识别出口，请稍后重试";
    if (geoOnly) return "已更新出口";
    if (!mayProbe) return "已更新出口，当前网络未开启测速";
    if (!manual && metrics[kind]?.nextAt > now && !(kind === "vod" && metrics.vod.reserve > 0)) return;

    if (!groups?.length) return "已更新出口，暂无可检测的播放清单";
    if (manual) groups.sort(state.byCoverage);
    let remaining = 12;
    for (const group of groups) {
      validUntil = Math.min(group.until, deadline);
      if (group.until <= Date.now() + requestWindow) { partial = true; continue; }
      if (!active()) { partial = true; break; }
      const candidates = candidatesFor(group);
      if (kind === "live") {
        await runConcurrent(candidates.filter(item => !rows[item.route]), checkLive);
        continue;
      }
      if (candidates.length < 2) continue;
      if (quickHost) {
        const current = candidates.find(item => item.host === quickHost);
        const other = item => item.host !== quickHost && (!current?.extra || !item.extra);
        const backup = candidates.find(item => other(item) && item.score !== -1) || candidates.find(other);
        if (current && backup) await measureVod(current.extra ? [backup, current] : [current, backup]);
        break;
      }
      if (!manual) {
        await automaticVod(candidates);
        break;
      }
      // Compare new mirrors only. At most one reference needs to be
      // downloaded again when a second representation adds a single CDN.
      const checked = item => rows[item.route] || (pool && rows[pool + item.host]);
      const fresh = candidates.filter(item => !checked(item));
      if (!fresh.length) continue;
      if (fresh.length === 1 || fresh[0].extra) {
        const control = candidates.find(item => !item.extra && checked(item));
        if (!control) continue;
        fresh.unshift(control);
      }
      if (fresh.length > remaining) partial = true;
      if (remaining < 2) break;
      await measureVod(fresh.slice(0, remaining));
      remaining -= Math.min(remaining, fresh.length);
    }
    if (audioGroup && !partial) await checkAudio(audioGroup);
    if (!sameNetwork()) return "网络已切换，请重新检测";
    const results = Object.values(rows);
    if (partial && !results.length) return "检测已停止，未完成测速";
    const at = Date.now();
    const passed = results.filter(row => row.score > 0).length;
    const retry = kind === "vod" && passed < 2;
    if (kind === "live") {
      const usable = results.some(row => row.score > 0 && !row.segmentFailed);
      metrics.live = { nextAt: at + (usable ? 10 : 5) * MINUTE };
    } else if (manual && !quickHost) {
      // Manual checks neither replenish spent automatic comparisons nor
      // block the next unseen set of hosts for the entire cooldown.
      const reserve = metrics.vod?.nextAt > at ? metrics.vod.reserve || 0 : 3;
      metrics.vod = { nextAt: Math.max(metrics.vod?.nextAt || 0, at + (retry ? 2 : 10) * MINUTE), reserve };
    }
    const recent = Object.entries({ ...metrics.routes, ...rows })
      .sort(([, a], [, b]) => Number(b.until > at) - Number(a.until > at) || b.at - a.at);
    metrics.routes = Object.fromEntries(recent.slice(0, 48));
    if (partial) return kind === "vod" ? "检测未全部完成，已测出 " + passed + " 条线路的速度" : "检测已停止，已保留完成的结果";
    if (manual && snapshot(kind)?.sample !== sample) return "已完成原清单检测，以下显示最近清单的匹配结果";
    if (quickHost) return passed ? "快速复测完成" : "未测出可用备线，请尝试完整测速";
    if (!passed) return "没有通过检测的线路，请查看下方原因或重新打开视频或直播间";
    if (retry) return "只有一条线路测出速度，可查看下方原因或重新测速";
    if (kind === "vod") return "已检测 " + results.length + " 条线路，" + passed + " 条测出速度";
    return "播放列表可达 " + passed + "/" + results.length + "，测出 " +
      results.filter(row => row.mbps).length + " 条线路的分片速度";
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
    // Compute the shared template before adding synthesized mirrors.
    const shared = state.sourceFor(valid);
    const extended = state.verifiedMirrors(valid);
    const key = id + index;
    const log = routeLog(state);
    const prior = log.find(event => event.key === key);
    const host = prior?.host || entries[0].host;
    let current = valid.find(e => e.host === host);
    let rebuilt;
    if (!current && prior?.template != null) {
      // Scores expire long before signatures. Resume a mirror only from the
      // exact template recorded with this route, never from another one.
      const template = Number.isInteger(prior.template) && entries[prior.template];
      if (template?.pool && valid.includes(template)) rebuilt = state.mirror(template, host);
      if (rebuilt && state.redirectable(rebuilt, now + 5000)) current = rebuilt;
    } else current ||= extended.find(e => e.host === host);
    valid.push(...extended.filter(e => e.host !== current?.host));
    if (current?.extra) valid.push(current);
    const requestHeaders = {};
    for (const [name, value] of Object.entries($request.headers || {})) requestHeaders[name.toLowerCase()] = value;
    const range = /^bytes=\d{1,16}-\d{0,16}$/i.test(requestHeaders.range) ? requestHeaders.range : null;
    const conditional = "if-range" in requestHeaders || "if-match" in requestHeaders;
    if (conditional && !current) return gone;
    target = current || target;
    let hold, stall, rescuedAt, rescuedFrom;
    if (!conditional && (!prior || (method === "GET" && range))) {
      // Keep a rescued stream off the line that stalled for a while. An
      // explicit preference for that line still applies.
      const left = prefs.rescue && prior?.rescuedAt > now - 5 * MINUTE ? prior.rescuedFrom : undefined;
      for (const entry of valid) {
        rankVod(entry);
        if (entry !== current && entry.host === left && entry.priority >= 0 && entry.priority < 4) entry.priority = 4;
      }
      const best = valid.sort(compareVod)[0];
      // Only a new Range can move an established stream. A failed host or
      // an explicit user decision takes precedence over the stability window.
      const preference = (best.priority === -1 && current?.priority !== -1) || (prior?.manual && !prefs.vod);
      const stable = !prior?.changedAt || now - prior.changedAt >= MINUTE;
      const faster = best.score > 0 && (!prior || !(current?.score > 0) || best.score >= current.score * 1.3);
      if (!current || current.priority >= 4 || preference || (stable && faster)) target = best;
      else if (best.host !== current.host && best.score > (current.score || 0)) {
        hold = stable ? "threshold" : "stable";
      }

      // Experimental: a player repeating one media range is likely stalled.
      // Try one measured backup once per entry. Track only while it can act.
      if (prefs.rescue && method === "GET" && !prior?.rescuedAt && stable &&
          range && Number(range.slice(6, range.indexOf("-"))) > 0) {
        const backup = valid.find(e => e !== target && e.score > 0 && e.priority < 4 &&
          (target.priority !== -1 || e.priority === -1) && state.redirectable(e, now + 30000));
        if (backup) {
          const last = prior?.stall;
          const count = target === current && last?.range === range && now - last.at <= 20000 ? last.count + 1 : 1;
          if (count >= 3) {
            rescuedFrom = target.host;
            rescuedAt = now;
            target = backup;
            hold = undefined;
          } else stall = { range, count, at: now };
        }
      }
    }

    // Sample the first revisit, different byte ranges and route changes.
    // Only the opt-in retry detector tracks consecutive range requests.
    if (method === "GET") {
      const changed = prior && prior.host !== target.host;
      const different = prior?.different || !!(range && prior?.range && range !== prior.range);
      // Index of the native URL a synthesized mirror was built from.
      const sharedIndex = entries.indexOf(shared);
      const template = !target.extra ? undefined : target === rebuilt ? prior.template :
        sharedIndex >= 0 ? sharedIndex : undefined;
      if (!prior?.again || changed || stall || prior.stall || template !== prior.template || (range && !prior.range) ||
          different !== prior.different || prior.manual !== !!prefs.vod || prior.hold !== hold ||
          now - prior.at >= MINUTE) {
        const event = { key, host: target.host, at: now, again: !!prior, range: prior?.range || range,
          different, hold, changedAt: changed ? now : prior?.changedAt, manual: !!prefs.vod, template, stall,
          rescuedAt: rescuedAt || prior?.rescuedAt, rescuedFrom: rescuedAt ? rescuedFrom : prior?.rescuedFrom };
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
  function vodRow(host, region, route) {
    const row = country && metrics.routes[route];
    return { host, region, speed: scores[route], error: row?.error, screened: row?.screened,
      at: scores[route] != null ? row.at : undefined,
      retryAt: row?.score < 0 ? row.until : undefined };
  }
  const view = {
    country, wifi: net.onWifi, cellular: net.onCell, cellularAuto: prefs.cellularAuto,
    rescue: !!prefs.rescue, audio: !!prefs.audio,
    pipScene: !!prefs.pipScene, pipNew: !!prefs.pipNew, viewAvailable: HAS_VIEW,
    unite: !!prefs.unite, uniteAvailable: HAS_UNITE && GRPC_TRAILERS,
    dynamic: HAS_ROUTE && !!prefs.switchSince, switchAvailable: HAS_ROUTE,
    mayProbe, running: metrics.job?.kind, regions: REGIONS, durations: DURATIONS,
  };
  if (prefs.unite) {
    const last = state.read("uniteResult");
    if (last?.path === net.path) {
      const { at, reason, until, ms } = last;
      view.uniteResult = { at, reason, until, ms };
    }
  }
  for (const kind of KINDS) {
    const seen = snapshot(kind);
    const override = prefs[kind];
    const hosts = Object.entries(seen?.hosts || {}).map(([host, region]) => {
      if (kind === "vod") return vodRow(host, region, host);
      const row = { host, region };
      for (const format of ["ts", "fmp4"]) {
        const route = host + "/" + format;
        if (!scores[route]) continue;
        row[format] = scores[route];
        row[format + "Ms"] = metrics.routes[route].ms;
        row[format + "Mbps"] = metrics.routes[route].mbps;
        row[format + "Note"] = metrics.routes[route].error || metrics.routes[route].segment;
        row[format + "Failed"] = metrics.routes[route].segmentFailed;
        row.at = Math.max(row.at || 0, metrics.routes[route].at);
      }
      return row;
    });
    view[kind] = {
      seenAt: seen?.at, primary: seen?.primary, blocked: seen?.blocked, hosts,
      reason: seen?.reason, canProbe: !!seen?.sample && !!seen.groups.length,
      sample: seen?.sample, probeUntil: seen?.probeUntil,
      override: override && {
        target: override.target, until: override.until, minutes: override.minutes, avoid: override.avoid,
      },
    };
    if (kind === "vod") {
      view.vod.video = seen?.video;
      const pool = seen?.mirrorGroup;
      for (const host of pool?.extra || []) {
        const row = vodRow(host, state.classify(host).region, pool.pool + host);
        row.extra = true;
        row.discovered = pool.discovered?.includes(host);
        row.learned = !state.builtins.has(host);
        hosts.push(row);
      }
      view.vod.fastest = hosts.filter(row => row.speed > 0 && (row.extra || seen.videoHosts?.includes(row.host)))
        .sort((a, b) => b.speed - a.speed || state.tier(a, country) - state.tier(b, country))[0]?.host;
      if (view.dynamic && mayProbe) {
        if (seen?.switchSince === prefs.switchSince) {
          const vod = view.vod;
          vod.routeMode = seen.routeMode;
          // A manual retry changes the scores, not the URLs already handed
          // to the player. Only compare hosts offered on the same track.
          const pairs = seen.groups.map(group => group.hosts.concat((group.extra || [])
            .map(host => group.pool + host).filter(route => scores[route] > 0)));
          if (country && !metrics.job && pairs.length && hosts.some(row => row.at) &&
              pairs.every(pair => pair.filter(host => scores[host] > 0).length < 2)) {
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
          view.vod.redirect = { host: last.host, at: last.at, changedAt: last.changedAt, rescuedAt: last.rescuedAt,
            again: last.again, range: !!last.range, different: last.different, hold: last.hold,
            sameManifest: !!seen?.session && last.key.startsWith(seen.session) };
        }
      }
    }
    for (const row of hosts) {
      row.canPrefer = kind === "live" ? !(row.ts || row.fmp4) ||
        (row.ts > 0 && !row.tsFailed) || (row.fmp4 > 0 && !row.fmp4Failed) :
        !row.retryAt && (!row.extra || row.speed > 0);
    }
    if (kind === "vod" && seen) {
      const last = view.vod.redirect;
      const current = last?.sameManifest ? last.host : seen.primary;
      const pair = current && seen.groups.length && reliefGroup(state, seen, current);
      if (pair) {
        const alternatives = hosts.filter(row => row.host !== current && row.speed > 0 &&
          (row.extra ? pair.extra : pair.hosts)?.includes(row.host));
        view.vod.backup = alternatives.sort((a, b) => b.speed - a.speed)[0]?.host;
        view.vod.canQuick = !view.vod.backup;
      }
    }
    view[kind].checkedAt = Math.max(0, ...hosts.map(row => row.at || 0));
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
  const { prefs, write, now, MINUTE } = state;
  const experiments = { audio: "音频镜像", rescue: "重复请求自动换线",
    pipScene: "移除小窗场景限制", pipNew: "新版小窗", unite: "新版播放接口转换" };
  if (Object.keys(experiments).includes(command?.action) && typeof command.enabled === "boolean") {
    if (command.action === "unite" && command.enabled && !(HAS_UNITE && GRPC_TRAILERS)) {
      return reply(409, "需要 Surge iOS 6.0 及新版播放优化模块", settingsState(state));
    }
    if (command.action === "pipNew" && command.enabled && !HAS_VIEW) {
      return reply(409, "请先更新播放优化模块和外部资源", settingsState(state));
    }
    if (command.action === "rescue" && command.enabled && !(HAS_ROUTE && prefs.switchSince)) {
      return reply(409, "请先开启播放中自动切线", settingsState(state));
    }
    prefs[command.action] = command.enabled;
    if (!write("preferences", prefs)) return reply(500, "未能保存实验设置");
    if (command.action === "unite") write("uniteResult", null);
    const label = experiments[command.action];
    const note = command.action.startsWith("pip") || command.action === "unite" ? "，请重新打开视频测试" : "";
    return reply(200, (command.enabled ? "已开启" : "已关闭") + label + note, settingsState(playbackState()));
  }
  if (command?.action === "quick" || command?.action === "relieve") {
    const current = settingsState(state);
    const { vod } = current;
    const host = vod.redirect?.sameManifest ? vod.redirect.host : vod.primary;
    if (!command.sample || command.sample !== vod.sample || !host || host !== command.host || vod.override) {
      return reply(409, "清单或选线已变化，请刷新后再试", current);
    }
    if (command.action === "quick") {
      if (!vod.canQuick) return reply(409, "请刷新后确认可用备线", current);
      const message = await runProbe(state, "vod", vod.sample, host);
      const updated = settingsState(playbackState());
      return reply(200, message === "快速复测完成" && !updated.vod.backup ?
        "没有测出可用备线，可尝试完整测速" : message, updated);
    }
    if (!vod.backup) return reply(409, "没有已验证的同档备线，请先复测", current);
    prefs.vod = { target: host, minutes: 15, avoid: true, until: now + 15 * MINUTE };
    if (!write("preferences", prefs)) return reply(500, "未能保存偏好，请重试");
    return reply(200, "已暂避该线路 15 分钟，" + (vod.routeMode === "mapped" ?
      "下次请求切线入口时尝试换线" : "重新打开视频后应用"), settingsState(state));
  }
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
  if (command?.action === "geo" || command?.action === "probe") {
    if (command.action === "probe" && !KINDS.includes(command.kind)) return reply(400, "请选择点播或直播");
    const message = await runProbe(state, command.action === "geo" ? "geo" : command.kind, command.sample);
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
    if (avoid || !Object.keys(REGIONS).includes(target)) {
      const current = settingsState(state);
      const row = current[kind].hosts.find(row => row.host === target);
      if (!row || (command.sample && current[kind].sample !== command.sample)) {
        return reply(409, "清单已更新，请重新选择线路", current);
      }
      if (!avoid && !row.canPrefer) {
        return reply(409, "该线路尚未通过检测，请先重新测速", current);
      }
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
  if ($script.name === "SelfSurge-Bili-Unite-v2") {
    if ($script.type !== "http-request" || $request.url !== LEGACY_PLAY) return {};
    return tryUnite().catch(() => ({}));
  }
  if ($script.type === "http-request") return $request.url.startsWith(ROUTE) ? redirect() : settings();
  if ($script.type === "http-response") return processResponse();
  return {};
}

main().then(result => $done(result), () => {
  // Do not log errors containing signed URLs. Leave unsupported responses intact.
  console.log("SelfSurge Bilibili: skipped " + $script.type);
  $done($script.type === "http-request" ? reply(500, "操作失败，请重试") : {});
});
