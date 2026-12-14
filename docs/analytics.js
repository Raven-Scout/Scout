/* Scout website: anonymous visit counts, sent to PostHog in its cookieless mode.
   This is the site's only request to another server, and privacy.html#website
   describes it. Keep the two in step: change what this sends, change that page.

   What it sends, per page you open: a page view when it loads and a page leave
   when you go (so PostHog can tell how long a visit lasted). Each holds the
   page's address without its query string or #fragment, any utm_* campaign
   tags, the linking site's domain (never its full URL), the page title, the
   screen width, the browser's user-agent string, and the browser name,
   operating system name and device type (Desktop, Mobile or Tablet) read from
   that string here in the browser. Names only, no version numbers.

   Why read them here: PostHog deletes the user-agent string during cookieless
   processing, before its own parser would run, so without these three fields
   its Browsers / OS / Devices panels stay empty. The names match the ones
   posthog-js uses, so PostHog groups and labels them the usual way.

   Who's who is worked out on PostHog's server, not here. This file stores
   nothing in the browser (no cookies, no localStorage) and sends no ID of its
   own: every event carries PostHog's placeholder ID '$posthog_cookieless'.
   PostHog's ingestion then hashes the day's secret salt + IP address + site
   domain + user agent into an anonymous ID and a session ID, and deletes the IP
   and user agent before storing the event ($geoip_disable also stops it looking
   up a location from the IP). A new salt is made every calendar day and the old
   one deleted a few days later, so the same browser gets a new ID tomorrow: we
   can count unique visitors per day and follow one visit from page to page, but
   never recognise a returning visitor or link one day to the next. No
   timestamp is sent: PostHog dates each event when it arrives, so a wrong
   client clock can't misdate it or pick the wrong day's salt.

   This needs "Cookieless tracking" on in the PostHog project (Settings > Web
   analytics). With it off, PostHog drops these events at ingestion: they show
   in Live events but never reach Web analytics.

   It sends nothing when: the browser asks not to be tracked (Do Not Track or
   Global Privacy Control), the page isn't served from the live site (a local
   preview or file://), or POSTHOG_KEY is empty. No PostHog script: this file is
   the whole client. */
(function () {
  var POSTHOG_KEY = 'phc_w32gYfKcEpFCFsKvtYG48CQA7kauyZUaSafK38rbGHKj'; /* public project key (safe to publish) */
  var POSTHOG_HOST = 'https://us.i.posthog.com'; /* the project's region: us. (an EU project would be eu.) */
  var LIVE_HOST = 'raven-scout.github.io';

  var nav = window.navigator || {};
  var loc = window.location;
  if (!POSTHOG_KEY || loc.hostname !== LIVE_HOST) return;
  if (nav.doNotTrack === '1' || window.doNotTrack === '1' || nav.globalPrivacyControl === true) return;
  if (!window.fetch) return;

  /* Coarse browser / OS / device type from the user agent, following
     posthog-js's names and check order (user-agent-utils.ts) for the common
     cases. Anything unrecognised is 'Other'. An iPad asking for desktop sites
     says "Macintosh", so a Mac with a touch screen counts as an iPad. */
  function client(ua, touch) {
    function has(s) { return ua.indexOf(s) !== -1; }
    var browser =
      has(' OPR/') ? 'Opera' :
      has('SamsungBrowser') ? 'Samsung Internet' :
      has('Edg/') || has('Edge') ? 'Microsoft Edge' :
      has('Vivaldi/') ? 'Vivaldi' :
      has('YaBrowser/') ? 'Yandex' :
      has('DuckDuckGo/') || has('Ddg/') ? 'DuckDuckGo' :
      has('CriOS') ? 'Chrome iOS' :
      has('Chrome') ? 'Chrome' :
      has('Android') && has('Safari') ? 'Android Mobile' :
      has('FxiOS') ? 'Firefox iOS' :
      has('Brave/') ? 'Brave' :
      has('Safari') && has('Version/') ? (has('Mobile') ? 'Mobile Safari' : 'Safari') :
      has('Firefox') ? 'Firefox' :
      'Other';
    var ipad = has('iPad') || (has('Macintosh') && touch > 1);
    var os =
      has('Windows') ? 'Windows' :
      ipad || has('iPhone') || has('iPod') ? 'iOS' :
      has('Android') ? 'Android' :
      has('CrOS') ? 'Chrome OS' :
      has('Mac OS X') ? 'Mac OS X' :
      has('Linux') ? 'Linux' :
      'Other';
    var device =
      ipad || (has('Android') && !has('Mobile')) ? 'Tablet' :
      has('iPhone') || has('iPod') || has('Android') || has('Mobile') ? 'Mobile' :
      'Desktop';
    return { $browser: browser, $os: os, $device_type: device };
  }

  var props = {
    $current_url: loc.origin + loc.pathname,
    $host: loc.host,
    $pathname: loc.pathname,
    $title: document.title,
    $screen_width: window.screen ? window.screen.width : undefined,
    $raw_user_agent: nav.userAgent || '',
    $lib: 'scout-site',
    $cookieless_mode: true,
    $geoip_disable: true,
    $process_person_profile: false
  };

  var c = client(nav.userAgent || '', nav.maxTouchPoints || 0);
  props.$browser = c.$browser;
  props.$os = c.$os;
  props.$device_type = c.$device_type;

  var ref = '';
  try { ref = document.referrer ? new URL(document.referrer).hostname : ''; } catch (e) {}
  if (ref === loc.hostname) ref = '';
  props.$referrer = ref ? 'https://' + ref : '$direct';
  props.$referring_domain = ref || '$direct';

  try {
    new URLSearchParams(loc.search).forEach(function (v, k) {
      if (/^utm_(source|medium|campaign|term|content)$/.test(k)) props[k] = v.slice(0, 200);
    });
  } catch (e) {}

  function send(event) {
    try {
      window.fetch(POSTHOG_HOST + '/i/v0/e/', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          api_key: POSTHOG_KEY,
          event: event,
          distinct_id: '$posthog_cookieless',
          properties: props
        }),
        keepalive: true,
        credentials: 'omit',
        referrerPolicy: 'no-referrer'
      }).catch(function () {});
    } catch (e) {}
  }

  send('$pageview');

  /* One page leave per page view, on pagehide (fires for closing the tab,
     following a link and going back alike). A page restored from the
     back/forward cache doesn't reload, so count that as a fresh page view. */
  var left = false;
  window.addEventListener('pagehide', function () {
    if (left) return;
    left = true;
    send('$pageleave');
  });
  window.addEventListener('pageshow', function (e) {
    if (!e.persisted) return;
    left = false;
    send('$pageview');
  });
})();
