const $ = id => document.getElementById(id);
let weeks = [];
let lastActivity = Date.now();
let lastHeartbeat = Date.now();
let heartbeatBusy = false;
let expired = false;
function signInAgain() { window.location.assign('login?expired=1'); }
async function heartbeat() {
  if (heartbeatBusy || expired) return;
  heartbeatBusy = true;
  try {
    const response = await fetch('api/session', {cache:'no-store'});
    if (response.status === 401) { expired = true; signInAgain(); return; }
    if (response.ok) lastHeartbeat = Date.now();
  } catch { /* The next interaction can retry. */ }
  finally { heartbeatBusy = false; }
}
function recordActivity() {
  if (expired) return;
  lastActivity = Date.now();
  $('session-warning').hidden = true;
  if (lastActivity - lastHeartbeat >= 60000) heartbeat();
}
for (const eventName of ['keydown', 'pointerdown', 'pointermove', 'scroll', 'touchstart']) {
  document.addEventListener(eventName, recordActivity, {passive:true});
}
$('stay-signed-in').addEventListener('click', () => { recordActivity(); heartbeat(); });
setInterval(async () => {
  if (expired) return;
  const idle = Date.now() - lastActivity;
  if (idle >= 15 * 60000) {
    expired = true;
    try { await fetch('logout', {method:'POST'}); } catch { /* Server timeout also expires the session. */ }
    signInAgain();
  } else $('session-warning').hidden = idle < 13 * 60000;
}, 10000);
async function json(response) {
  const data = await response.json();
  if (response.status === 401) { expired = true; signInAgain(); throw new Error('Your session ended. Sign in again.'); }
  if (!response.ok) throw new Error(data.error || `Request failed (HTTP ${response.status})`);
  return data;
}
fetch('api/weeks').then(json).then(data => {
  weeks = data.weeks;
  for (const item of weeks) {
    const option = document.createElement('option');
    option.value = item.week;
    option.textContent = item.title;
    $('week').append(option);
  }
}).catch(error => { $('status').textContent = `Course prompts could not load: ${error.message}`; });
$('week').addEventListener('change', () => {
  const item = weeks.find(w => w.week === Number($('week').value));
  $('assignment-prompt').textContent = item?.prompt || '';
});
$('coach').addEventListener('click', async () => {
  $('status').textContent = '';
  const week = Number($('week').value);
  const draft = $('draft').value.trim();
  if (!weeks.some(w => w.week === week)) { $('status').textContent = 'Choose the assignment week first.'; return; }
  if (!draft) { $('status').textContent = 'Paste your draft first.'; return; }
  $('coach').disabled = true;
  $('spinner').hidden = false;
  $('button-label').textContent = 'Thinking…';
  $('status').textContent = 'Reading your draft and preparing revision ideas…';
  try {
    const data = await fetch('api/coach', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({week,draft})}).then(json);
    $('what-works').textContent = data.what_works;
    $('priorities').replaceChildren();
    for (const item of data.revision_priorities) {
      const box = document.createElement('article');
      const heading = document.createElement('h4'); heading.textContent = item.focus;
      const observed = document.createElement('p'); observed.textContent = item.in_your_draft;
      const action = document.createElement('p'); action.textContent = item.try_this;
      box.append(heading, observed, action); $('priorities').append(box);
    }
    $('technical-example').textContent = data.technical_connection_example;
    $('reflection-question').textContent = data.reflection_question;
    $('empty').hidden = true;
    $('result').hidden = false;
    $('status').textContent = 'Revision ideas ready. Keep the details true to your own experience.';
  } catch (error) { $('status').textContent = error.message || 'The coach could not respond. Try again.'; }
  finally { $('coach').disabled = false; $('spinner').hidden = true; $('button-label').textContent = 'Get revision ideas'; }
});
