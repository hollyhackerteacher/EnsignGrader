(() => {
  const warning = document.getElementById('session-warning');
  const account = document.getElementById('account-name');
  const refreshSpacing = 5000;
  let deadline = Date.now() + 1800000;
  let lastActivityRequest = -Infinity;
  let activityTimer;
  let expiryTimer;
  let warningTimer;
  let ended = false;
  let requests = Promise.resolve();

  function signInAgain() {
    ended = true;
    location.replace('/login?expired=1');
  }

  function updateTimers(remaining) {
    clearTimeout(expiryTimer);
    clearTimeout(warningTimer);
    expiryTimer = setTimeout(() => checkSession(), remaining + 100);
    if (warning) {
      warning.hidden = remaining > 120000;
      if (warning.hidden) warningTimer = setTimeout(() => { warning.hidden = false; }, remaining - 120000);
    }
  }

  function checkSession(activity = false) {
    requests = requests.then(async () => {
      if (ended) return;
      const checkedAt = Date.now();
      try {
        const response = await fetch('/api/session', {
          cache: 'no-store', signal: AbortSignal.timeout(5000),
          ...(activity ? {method: 'POST', headers: {'X-Ensign-Activity': '1'}} : {}),
        });
        if (response.status === 401) return signInAgain();
        if (!response.ok) throw new Error('Session check failed');
        const data = await response.json();
        if (account) account.textContent = `Signed in as ${data.user}`;
        deadline = checkedAt + data.remaining_ms;
        updateTimers(Math.max(0, deadline - Date.now()));
      } catch {
        if (Date.now() >= deadline) return signInAgain();
        clearTimeout(expiryTimer);
        expiryTimer = setTimeout(() => checkSession(), Math.min(refreshSpacing, deadline - Date.now()));
      }
    });
  }

  function recordActivity(event) {
    if (!event.isTrusted || ended || activityTimer !== undefined) return;
    const send = () => {
      activityTimer = undefined;
      lastActivityRequest = Date.now();
      checkSession(true);
    };
    const delay = refreshSpacing - (Date.now() - lastActivityRequest);
    if (delay <= 0) send();
    else activityTimer = setTimeout(send, delay);
  }

  for (const name of ['pointerdown', 'keydown', 'wheel', 'touchmove', 'input']) {
    document.addEventListener(name, recordActivity, {passive: true});
  }
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) checkSession();
  });
  window.addEventListener('pageshow', event => {
    if (event.persisted) checkSession();
  });
  checkSession();
})();
