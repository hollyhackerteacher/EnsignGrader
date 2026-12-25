const $ = id => document.getElementById(id);
const pageParams = new URLSearchParams(location.search);
const requestedBatch = /^[0-9a-f]{32}$/.test(pageParams.get('batch')) ? pageParams.get('batch') : null;
const reviewPage = requestedBatch && /^[1-9]\d{0,2}$/.test(pageParams.get('row'));
const reviewPosition = reviewPage ? Number(pageParams.get('row')) : null;
let sessionEnded = false;
function signInAgain() { window.location.assign('/login?expired=1'); }
let lastResult = null;
let lastGradedSubmission = null;
let lastGradedDocument = null;
let totalEdited = false;
let weeks = [];
let rubric = null;
let rubricRequest = 0;
let gradingActive = false;
let gradeTimer = null;
let modelCheckState = 'pending';
let deepResult = null;
let deepActive = false;
let modelAvailable = false;
let statusChecking = false;
function updateModelButtons() {
  $('grade').disabled = !modelAvailable || !rubric || gradingActive || deepActive;
  $('deepen').disabled = !modelAvailable || deepActive || !lastGradedSubmission || lastResult?.week === 8;
}
function modelStatusUrl() { return Number($('week').value) === 8 ? '/api/model-status?model=deep' : '/api/model-status'; }
function setModelStatus(available, title, detail) {
  modelAvailable = available;
  $('model-status').className = `model-status ${available ? 'online' : 'offline'}`;
  $('model-status-title').textContent = title;
  $('model-status-detail').textContent = detail;
  updateModelButtons();
}
async function refreshModelStatus() {
  if (statusChecking || sessionEnded) return modelAvailable;
  statusChecking = true;
  $('check-model').disabled = true;
  const requestedUrl = modelStatusUrl();
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 9000);
  try {
    const response = await fetch(requestedUrl, {cache:'no-store', signal:controller.signal});
    if (requestedUrl !== modelStatusUrl()) return modelAvailable;
    if (response.status === 401) { sessionEnded = true; signInAgain(); return false; }
    const data = await response.json();
    if (response.ok) {
      setModelStatus(true, 'Grading model available', `${data.model} is reachable from the VPS. You can grade submissions.`);
      return true;
    }
    setModelStatus(false, 'Grading model unavailable', data.error || `Connection check failed (HTTP ${response.status}).`);
    return false;
  } catch (error) {
    setModelStatus(false, 'Grading model unavailable', 'The VPS could not confirm the model connection. Check Ollama on the AIPC and its Tailscale connection, then choose Check again.');
    return false;
  } finally {
    clearTimeout(timeout);
    statusChecking = false;
    $('check-model').disabled = false;
    if (requestedUrl !== modelStatusUrl()) refreshModelStatus();
  }
}
$('check-model').addEventListener('click', refreshModelStatus);
refreshModelStatus();
setInterval(refreshModelStatus, 30000);
async function readJson(response) {
  if (response.status === 401) { sessionEnded = true; signInAgain(); throw new Error('Session expired. Sign in again.'); }
  let data;
  try { data = await response.json(); }
  catch {
    const error = new Error(`The server returned HTTP ${response.status} without a readable error message.`);
    error.httpStatus = response.status;
    throw error;
  }
  if (!response.ok) {
    const error = new Error(data.error || `Request failed (HTTP ${response.status}).`);
    error.httpStatus = response.status;
    error.code = data.code;
    throw error;
  }
  return data;
}
function showGradeError(title, detail) {
  $('grade-error-title').textContent = title;
  $('grade-error-detail').textContent = detail;
  $('grade-error').hidden = false;
}
function elapsedText(seconds) { return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`; }
async function checkModelConnection() {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 10000);
  try {
    const response = await fetch(modelStatusUrl(), {signal:controller.signal});
    const data = await response.json();
    if (!gradingActive) return;
    if (response.status === 401) { sessionEnded = true; signInAgain(); return; }
    if (!response.ok) {
      modelCheckState = 'problem';
      setModelStatus(false, 'Grading model unavailable', data.error || `Connection check failed (HTTP ${response.status}).`);
      showGradeError('Model connection warning', `${data.error || `Model check returned HTTP ${response.status}.`} The grading request is still waiting for a response.`);
    } else {
      modelCheckState = 'reachable';
      setModelStatus(true, 'Grading model available', `${data.model} is reachable from the VPS. You can grade submissions.`);
      $('grade-progress-detail').textContent = `${data.model} is reachable. Waiting for the grading response…`;
    }
  } catch (error) {
    if (gradingActive) {
      modelCheckState = 'problem';
      setModelStatus(false, 'Grading model unavailable', 'The connection check timed out. Check Ollama on the AIPC and Tailscale.');
      showGradeError('Connection check failed', 'The app could not verify Ollama while grading. Check that the AIPC, Ollama, and Tailscale are running. The grading request is still waiting.');
    }
  } finally { clearTimeout(timeout); }
}
function startGradeProgress() {
  gradingActive = true;
  modelCheckState = 'pending';
  $('grade').disabled = true;
  $('grade-spinner').hidden = false;
  $('grade-label').textContent = 'Grading…';
  $('grade-error').hidden = true;
  $('grade-progress').hidden = false;
  $('grade-progress-detail').textContent = 'Waiting for the model response…';
  const started = Date.now();
  let checked = false;
  const tick = () => {
    const seconds = Math.floor((Date.now() - started) / 1000);
    $('grade-elapsed').textContent = elapsedText(seconds);
    if (seconds >= 12 && !checked) { checked = true; checkModelConnection(); }
    if (modelCheckState === 'pending' && seconds >= 30) $('grade-progress-detail').textContent = 'This is taking longer than usual. Checking the model connection…';
    if (modelCheckState === 'reachable' && seconds >= 45) $('grade-progress-detail').textContent = 'The model is reachable, but the grading response is taking longer than usual…';
    if (seconds >= 120) $('grade-progress-detail').textContent = 'Still waiting for the server. A model timeout or retry may be in progress…';
  };
  tick();
  gradeTimer = setInterval(tick, 1000);
}
function finishGradeProgress() {
  gradingActive = false;
  clearInterval(gradeTimer);
  gradeTimer = null;
  updateModelButtons();
  $('grade-spinner').hidden = true;
  $('grade-label').textContent = 'Generate draft feedback →';
  $('grade-progress').hidden = true;
}
async function loadSelectedRubric(week = 1) {
  const request = ++rubricRequest;
  rubric = null;
  updateModelButtons();
  try {
    const data = await readJson(await fetch(`/api/rubric?week=${week}`, {cache:'no-store'}));
    if (request !== rubricRequest) return;
    rubric = data;
    $('rubric-heading').textContent = `${data.assignment} rubric · 40 points`;
    $('student-instructions').textContent = rubric.instructions;
    $('rubric-summary').replaceChildren();
    for (const criterion of rubric.criteria) {
    const section = document.createElement('section'); section.className = 'rubric-criterion';
    const heading = document.createElement('h3'); heading.textContent = `${criterion.name} · ${criterion.max_points} points`;
    const description = document.createElement('p'); description.textContent = criterion.description;
    const ratings = document.createElement('p'); ratings.className = 'hint';
    ratings.textContent = `Rating bands: ${criterion.ratings.map(r => `${r.name} up to ${r.points}`).join(' · ')}`;
    section.append(heading, description, ratings); $('rubric-summary').append(section);
    }
    updateModelButtons();
  } catch (error) { if (request === rubricRequest) showGradeError('Rubric unavailable', error.message || 'Could not load the rubric. Refresh the page and try again.'); }
}
if (!reviewPage) loadSelectedRubric();
if (!reviewPage) fetch('/api/weeks').then(readJson).then(data => {
  weeks = data.weeks;
  for (const item of weeks) {
    const option = document.createElement('option');
    option.value = item.week;
    option.textContent = item.prompt.trim() ? item.title : `${item.title} · prompt pending`;
    option.disabled = !item.prompt.trim();
    $('week').append(option);
    $('ponder-batch-week').append(option.cloneNode(true));
  }
}).catch(error => { showGradeError('Course prompts unavailable', error.message || 'Could not load course prompts. Refresh the page and try again.'); });
$('week').addEventListener('change', () => {
  const item = weeks.find(w => w.week === Number($('week').value));
  $('assignment-prompt').value = item?.prompt || '';
  $('design-upload').hidden = item?.week !== 8;
  if (item?.week !== 8) $('document').value = '';
  loadSelectedRubric(item?.week || 1);
  refreshModelStatus();
});
async function encodedDocument(file) {
  if (file.size > 10 * 1024 * 1024) throw new Error('Document must be 10 MB or smaller.');
  if (!/\.(pdf|docx)$/i.test(file.name)) throw new Error('Choose a PDF or Word .docx document.');
  const bytes = new Uint8Array(await file.arrayBuffer());
  let binary = '';
  for (let i = 0; i < bytes.length; i += 32768) binary += String.fromCharCode(...bytes.subarray(i, i + 32768));
  return {name:file.name, base64:btoa(binary)};
}
$('grade').addEventListener('click', async () => {
  if (deepActive || gradingActive) return;
  $('status').textContent = '';
  $('grade-error').hidden = true;
  $('result').hidden = true;
  if (!rubric) { showGradeError('Rubric unavailable', 'The shared rubric has not loaded. Refresh the page and try again.'); return; }
  const week = Number($('week').value);
  if (!weeks.some(w => w.week === week && w.prompt.trim())) { showGradeError('Choose a week', 'Select a course week with a saved prompt.'); return; }
  const submission = $('submission').value.trim();
  const file = $('document').files[0];
  if (!submission && !(week === 8 && file)) { showGradeError('Submission needed', 'Paste a submission or upload the student document.'); return; }
  startGradeProgress();
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 300000);
  try {
    const documentData = week === 8 && file ? await encodedDocument(file) : null;
    const response = await fetch('/api/grade', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({week,submission,document:documentData}), signal:controller.signal});
    const data = await readJson(response);
    paintPonderResult(data, submission, {documentData});
  } catch (error) {
    if (error.code === 'MODEL_ERROR' || error.httpStatus === 502) refreshModelStatus();
    if (error.name === 'AbortError') showGradeError('Grading timed out', 'No grading response arrived within five minutes. Check that Ollama is running on the AIPC and that the VPS can reach it through Tailscale.');
    else if (error.code === 'MODEL_ERROR' || error.httpStatus === 502) showGradeError('Model response failed', `${error.message} Check Ollama on the AIPC and the Tailscale connection, then try again.`);
    else if (error instanceof TypeError) showGradeError('Network connection failed', 'The browser could not reach EnsignGrader. Check your connection and refresh the page.');
    else showGradeError('Grading failed', error.message || 'An unexpected error occurred.');
  } finally { clearTimeout(timeout); finishGradeProgress(); }
});
function paintJudgmentCalls(data) {
  const panel = $('judgment-panel');
  const list = $('judgment-calls');
  list.replaceChildren();
  const calls = Array.isArray(data.judgment_calls) ? data.judgment_calls : [];
  panel.hidden = calls.length === 0;
  for (const call of calls) {
    const card = document.createElement('article'); card.className = 'judgment-call';
    const heading = document.createElement('h4');
    heading.textContent = `${call.area} · ${call.recommended_points}/${call.possible_points}`;
    const question = document.createElement('p'); question.textContent = call.question;
    const source = document.createElement('p'); source.className = 'judgment-source';
    source.textContent = call.page || 'Submitted text';
    const excerpt = document.createElement('blockquote'); excerpt.textContent = call.excerpt;
    card.append(heading, question, source, excerpt);
    const field = $('submission');
    if (!field.hidden && Number.isInteger(call.source_start) && Number.isInteger(call.source_end)
        && field.value.slice(call.source_start, call.source_end) === call.excerpt) {
      const locate = document.createElement('button');
      locate.type = 'button'; locate.className = 'secondary';
      locate.textContent = 'Show in submission';
      locate.addEventListener('click', () => {
        field.focus(); field.setSelectionRange(call.source_start, call.source_end);
        field.scrollIntoView({behavior:'smooth', block:'center'});
      });
      card.append(locate);
    }
    list.append(card);
  }
}

function paintPonderResult(data, submission, {student, displayName, finalized, documentData} = {}) {
  $('grade-error').hidden = true;
  lastResult = data;
  lastGradedSubmission = finalized ? null : submission || '[uploaded document]';
  lastGradedDocument = finalized ? null : documentData || null;
  rubric = data.rubric || rubric;
  $('rubric-heading').textContent = `${rubric.assignment} rubric · 40 points`;
  $('student-instructions').textContent = rubric.instructions || '';
  $('submission').readOnly = Boolean(reviewPage);
  $('student-feedback').readOnly = Boolean(finalized);
  deepResult = null;
  $('deep-result').hidden = true;
  $('deep-error').hidden = true;
  $('deep-status').textContent = '';
  updateModelButtons();
  $('result-grade-label').textContent = finalized ? 'Final grade' : 'Recommended grade';
  $('primary-model').textContent = finalized ? '' : `· ${data.model}`;
  $('result-week').textContent = displayName ? data.assignment_title + ' / ' + displayName : data.assignment_title;
  $('score').textContent = `${finalized ? finalized.final_total : data.recommended_total} / ${data.possible_total} points`;
  $('summary').textContent = data.summary;
  $('student-feedback').value = finalized ? finalized.feedback ?? '' : data.student_feedback;
  $('copy-status').textContent = '';
  $('criteria').replaceChildren();
  for (const item of data.criteria) {
    const section = document.createElement('section'); section.className = 'criterion';
    const heading = document.createElement('h3');
    const criterion = rubric.criteria.find(c => c.name === item.name);
    heading.textContent = `${item.name} · ${item.points}/${criterion.max_points}${item.rating ? ` · ${item.rating}` : ''}`;
    const feedback = document.createElement('p'); feedback.textContent = item.feedback;
    section.append(heading, feedback); $('criteria').append(section);
  }
  paintJudgmentCalls(data);
  $('review-areas').replaceChildren();
  for (const [index, item] of data.criteria.entries()) {
    const criterion = rubric.criteria.find(c => c.name === item.name);
    const label = document.createElement('label');
    label.textContent = `${criterion.name} rating`;
    label.htmlFor = `review-rating-${index}`;
    const select = document.createElement('select');
    select.id = label.htmlFor;
    select.dataset.name = criterion.name;
    for (const rating of criterion.ratings) {
      const option = document.createElement('option');
      option.value = rating.name;
      option.dataset.points = rating.points;
      option.textContent = rating.name;
      select.append(option);
    }
    select.value = item.rating;
    const scoreLabel = document.createElement('label');
    scoreLabel.textContent = `${criterion.name} points you gave`;
    scoreLabel.htmlFor = `review-points-${index}`;
    const points = document.createElement('input');
    points.id = scoreLabel.htmlFor;
    points.type = 'number'; points.min = '0'; points.max = criterion.max_points; points.step = '1';
    points.value = item.points;
    points.dataset.name = criterion.name;
    points.className = 'review-points';
    select.addEventListener('change', () => { points.value = Math.round(Number(select.selectedOptions[0].dataset.points)); updateFinalScore(); });
    points.addEventListener('input', updateFinalScore);
    $('review-areas').append(label, select, scoreLabel, points);
  }
  $('review-note').value = '';
  if (!finalized) reviewStudent.refresh(student || '', displayName || '').catch(error => { $('review-status').textContent = error.message; });
  $('review-status').textContent = data.storage_warning || '';
  $('save-review').hidden = Boolean(finalized);
  $('save-review').disabled = !data.record_id || Boolean(finalized);
  $('review-student').hidden = Boolean(finalized);
  totalEdited = false;
  if (finalized) {
    for (const item of finalized.final_scores || []) {
      const select = [...$('review-areas').querySelectorAll('select')].find(input => input.dataset.name === item.name);
      const points = [...$('review-areas').querySelectorAll('.review-points')].find(input => input.dataset.name === item.name);
      if (select) { select.value = item.rating; select.disabled = true; }
      if (points) { points.value = item.points; points.disabled = true; }
    }
    totalEdited = true;
    $('final-total').value = finalized.final_total;
    $('review-note').value = finalized.note || '';
    $('review-status').textContent = 'Finalized at ' + finalized.final_total + '/' + data.possible_total + '.';
  }
  $('final-total').disabled = Boolean(finalized);
  $('review-note').readOnly = Boolean(finalized);
  updateFinalScore();
  $('result').hidden = false;
  $('deep-review-panel').hidden = Boolean(finalized) || data.week === 8;
  if (!reviewPage) $('result').scrollIntoView({behavior:'smooth'});
}
function showDeepResult(data) {
  $('deep-score').textContent = `${data.recommended_total} / ${data.possible_total} points`;
  $('deep-summary').textContent = data.summary;
  $('deep-feedback').textContent = data.student_feedback;
  $('deep-criteria').replaceChildren();
  for (const item of data.criteria) {
    const section = document.createElement('section'); section.className = 'criterion';
    const heading = document.createElement('h4');
    const criterion = rubric.criteria.find(c => c.name === item.name);
    heading.textContent = `${item.name} · ${item.points}/${criterion?.max_points ?? '?'}${item.rating ? ` · ${item.rating}` : ''}`;
    const feedback = document.createElement('p'); feedback.textContent = item.feedback;
    section.append(heading, feedback); $('deep-criteria').append(section);
  }
  $('deep-result').hidden = false;
}
$('deepen').addEventListener('click', async () => {
  if (deepActive || gradingActive || !lastResult || !lastGradedSubmission) return;
  deepActive = true;
  $('deepen').disabled = true;
  $('grade').disabled = true;
  $('save-review').disabled = true;
  $('deep-spinner').hidden = false;
  $('deep-label').textContent = 'Reviewing…';
  $('deep-error').hidden = true;
  $('deep-result').hidden = true;
  $('deep-status').textContent = 'Qwen 3.5 27B is reviewing the same submission…';
  $('deep-elapsed').hidden = false;
  const started = Date.now();
  const tick = () => { $('deep-elapsed').textContent = elapsedText(Math.floor((Date.now() - started) / 1000)); };
  tick();
  const timer = setInterval(tick, 1000);
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 420000);
  const original = lastResult;
  try {
    const response = await fetch('/api/deepen', {method:'POST', headers:{'Content-Type':'application/json'},
      body:JSON.stringify({week:original.week, submission:lastGradedSubmission}), signal:controller.signal});
    const data = await readJson(response);
    if (lastResult !== original) return;
    deepResult = data;
    lastResult.deep_result = data;
    showDeepResult(data);
    $('deep-status').textContent = 'Second opinion ready. Your original draft is still the saved recommendation.';
  } catch (error) {
    $('deep-error-detail').textContent = error.name === 'AbortError'
      ? 'No response arrived within seven minutes. Check Ollama and the AIPC connection, then retry.'
      : error.message || 'The model did not return a usable review.';
    $('deep-error').hidden = false;
    $('deep-status').textContent = '';
  } finally {
    clearInterval(timer); clearTimeout(timeout);
    deepActive = false;
    updateModelButtons();
    $('save-review').disabled = !lastResult?.record_id || !lastGradedSubmission;
    $('deep-spinner').hidden = true;
    $('deep-label').textContent = 'Run deeper review again';
    $('deep-elapsed').hidden = true;
  }
});
$('use-deep').addEventListener('click', () => {
  if (!deepResult || !lastGradedSubmission) return;
  $('student-feedback').value = deepResult.student_feedback;
  lastResult.student_feedback = deepResult.student_feedback;
  for (const item of deepResult.criteria) {
    const select = [...$('review-areas').querySelectorAll('select')].find(input => input.dataset.name === item.name);
    const points = [...$('review-areas').querySelectorAll('.review-points')].find(input => input.dataset.name === item.name);
    if (select && [...select.options].some(option => option.value === item.rating)) select.value = item.rating;
    if (points) points.value = item.points;
  }
  totalEdited = false;
  updateFinalScore();
  $('review-status').textContent = 'Qwen suggestions copied into your editable decision. Review them before finalizing.';
  $('copy-status').textContent = '';
  document.querySelector('.teacher-review')?.scrollIntoView({behavior:'smooth'});
});
function updateFinalScore() {
  const total = [...$('review-areas').querySelectorAll('.review-points')].reduce((sum, input) =>
    sum + Number(input.value || 0), 0);
  $('final-score').textContent = `Area score sum: ${total} / ${rubric.criteria.reduce((sum, c) => sum + c.max_points, 0)}`;
  if (!totalEdited) $('final-total').value = total;
  $('score-mismatch').textContent = $('final-total').value !== '' && Number($('final-total').value) !== total
    ? 'Your entered total differs from the area sum. The entered total will be used for overall trends.' : '';
}
$('final-total').addEventListener('input', () => { totalEdited = true; updateFinalScore(); });
const reviewStudent = studentPicker($('review-student'), '/video');
$('save-review').addEventListener('click', async () => {
  if (!lastResult?.record_id) return;
  const ratings = Object.fromEntries([...$('review-areas').querySelectorAll('select')].map(select => [select.dataset.name, select.value]));
  const pointInputs = [...$('review-areas').querySelectorAll('.review-points')];
  if (pointInputs.some(input => input.value === '' || !Number.isInteger(Number(input.value)) || Number(input.value) < 0 || Number(input.value) > Number(input.max))) {
    $('review-status').textContent = 'Enter whole points within each area’s range.'; return;
  }
  const scores = Object.fromEntries(pointInputs.map(input => [input.dataset.name, Number(input.value)]));
  const total = Number($('final-total').value);
  if ($('final-total').value === '' || !Number.isInteger(total) || total < 0 || total > lastResult.possible_total) {
    $('review-status').textContent = 'Enter a whole-number final total from 0 to 40.'; return;
  }
  $('save-review').disabled = true;
  $('review-status').textContent = 'Saving…';
  try {
    const student_id = await reviewStudent.selected();
    const response = await fetch('/api/review', {method:'POST', headers:{'Content-Type':'application/json'},
      body:JSON.stringify({record_id:lastResult.record_id, ratings, scores, total, note:$('review-note').value, student_id, feedback:$('student-feedback').value})});
    const decision = await readJson(response);
    lastResult.final_decision = decision;
    if (reviewPage) {
      window.location.replace(ponderBatchUrl(requestedBatch));
      return;
    }
    const originalText = lastGradedSubmission === '[uploaded document]' ? '' : lastGradedSubmission;
    const textUnchanged = $('submission').value.trim() === originalText;
    const documentUnchanged = !lastGradedDocument || $('document').files[0]?.name === lastGradedDocument.name;
    if (textUnchanged) $('submission').value = '';
    if (documentUnchanged && lastGradedDocument) $('document').value = '';
    if (textUnchanged && documentUnchanged) {
      $('review-status').textContent = `Finalized at ${decision.total} / ${lastResult.possible_total}. The submission box is clear for the next student.`;
      $('submission').focus();
    } else {
      $('review-status').textContent = `Finalized at ${decision.total} / ${lastResult.possible_total}. Text entered since grading was preserved.`;
    }
    lastGradedSubmission = null;
    lastGradedDocument = null;
    updateModelButtons();
    refreshFinalizedGrades();
  } catch (error) { $('review-status').textContent = error.message; }
  finally { $('save-review').disabled = Boolean(lastResult?.final_decision); }
});
$('download').addEventListener('click', () => {
  if (!lastResult) return;
  const url = URL.createObjectURL(new Blob([JSON.stringify(lastResult, null, 2)], {type:'application/json'}));
  const link = document.createElement('a'); link.href = url; link.download = 'ensign-feedback.json'; link.click(); URL.revokeObjectURL(url);
});
$('student-feedback').addEventListener('input', () => {
  if (lastResult) lastResult.student_feedback = $('student-feedback').value;
  $('copy-status').textContent = '';
});
$('copy-feedback').addEventListener('click', async () => {
  const feedback = $('student-feedback').value.trim();
  if (!feedback) { $('copy-status').textContent = 'There is no feedback to copy.'; return; }
  try {
    if (navigator.clipboard?.writeText) await navigator.clipboard.writeText(feedback);
    else { $('student-feedback').select(); if (!document.execCommand('copy')) throw new Error('Copy failed'); }
    $('copy-status').textContent = 'Student feedback copied.';
  } catch { $('copy-status').textContent = 'Copy failed. Select the feedback text and copy it manually.'; }
});
let finalizedRefreshBusy = false;
async function refreshFinalizedGrades() {
  if (finalizedRefreshBusy || sessionEnded) return;
  finalizedRefreshBusy = true;
  try {
    const data = await readJson(await fetch('/api/recent-finalized', {cache:'no-store'}));
    const rows = document.createDocumentFragment();
    for (const item of data.grades) {
      const row = document.createElement('tr');
      const time = document.createElement('td');
      const week = document.createElement('td');
      const score = document.createElement('td');
      time.textContent = new Date(item.reviewed_at * 1000).toLocaleString(undefined, {dateStyle:'short', timeStyle:'medium'});
      week.textContent = item.week === 8 ? item.assignment_title : `Week ${item.week}`;
      score.textContent = `${item.final_total} / 40`;
      row.append(time, week, score);
      rows.append(row);
    }
    $('finalized-rows').replaceChildren(rows);
    $('finalized-table').hidden = data.grades.length === 0;
    $('finalized-status').textContent = data.grades.length === 0
      ? 'No grades finalized in the last 24 hours.'
      : `${data.grades.length} finalized grade${data.grades.length === 1 ? '' : 's'} recorded here in the last 24 hours, newest first.`;
  } catch (error) {
    $('finalized-status').textContent = `Could not load finalized grades: ${error.message}`;
  } finally { finalizedRefreshBusy = false; }
}
if (!reviewPage) refreshFinalizedGrades();
$('summarize').addEventListener('click', async () => {
  refreshFinalizedGrades();
  $('summarize').disabled = true;
  $('summarize').textContent = 'Summarizing…';
  $('trends-status').textContent = '';
  $('trends-result').hidden = true;
  try {
    const data = await readJson(await fetch('/api/trends', {method:'POST'}));
    $('trends-count').textContent = `${data.submission_count} submissions · ${data.reviewed_count} instructor-reviewed · average ${data.average_total}/${data.possible_total} (${data.average_percent}%)`;
    $('trends-areas').replaceChildren();
    for (const area of data.areas) {
      const line = document.createElement('p');
      line.textContent = `${area.name}: average ${area.average}/${area.possible}`;
      $('trends-areas').append(line);
    }
    $('trends-ranges').replaceChildren();
    for (const band of data.score_ranges) {
      const line = document.createElement('p');
      line.textContent = `${band.range} points: ${band.count} submission${band.count === 1 ? '' : 's'}`;
      $('trends-ranges').append(line);
    }
    $('trends-summary').textContent = data.teacher_summary;
    $('trends-feedback').value = data.canvas_feedback;
    $('trends-copy-status').textContent = '';
    $('trends-result').hidden = false;
  } catch (error) { $('trends-status').textContent = error.message; }
  finally { $('summarize').disabled = false; $('summarize').textContent = 'Summarize last 24 hours'; }
});
$('copy-trends').addEventListener('click', async () => {
  const paragraph = $('trends-feedback').value.trim();
  if (!paragraph) return;
  try {
    if (navigator.clipboard?.writeText) await navigator.clipboard.writeText(paragraph);
    else { $('trends-feedback').select(); if (!document.execCommand('copy')) throw new Error('Copy failed'); }
    $('trends-copy-status').textContent = 'Canvas announcement copied.';
  } catch { $('trends-copy-status').textContent = 'Copy failed. Select the announcement text and copy it manually.'; }
});

let activePonderBatch = null;
let ponderPoll;
let ponderBatchRequest = 0;
const pendingPonderActions = new Set();

function ponderBatchUrl(id, position) {
  const query = new URLSearchParams({batch:id});
  if (position) query.set('row', position);
  return '/?' + query + (position ? '' : '#ponder-batch-panel');
}

function ponderRowPath(id, position, action = '') {
  return '/api/ponder-batches/' + id + '/rows/' + position + (action ? '/' + action : '');
}

async function postPonderAction(path, body) {
  return readJson(await fetch(path, {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)}));
}

async function loadPonderBatches(id = activePonderBatch) {
  const response = await fetch('/api/ponder-batches');
  const data = await readJson(response);
  const select = $('ponder-batch-existing');
  select.replaceChildren(new Option('Choose a batch',''),
    ...data.batches.map((item,index) => new Option(item.title + ' / Batch ' + (data.batches.length - index), item.id)));
  if (id) select.value = id;
}

function addPonderCell(row, value, heading = false) {
  const cell = document.createElement(heading ? 'th' : 'td');
  if (heading) cell.scope = 'row';
  cell.textContent = value;
  row.append(cell);
  return cell;
}

async function openPonderDraft(id, position) {
  const notice = $('ponder-review-notice');
  try {
    const draft = await readJson(await fetch(ponderRowPath(id, position)));
    const finalized = draft.final_total != null;
    $('ponder-review-assignment').textContent = draft.result.assignment_title;
    $('ponder-review-name').textContent = draft.name;
    document.title = draft.name + ' · Ponder review';
    $('submission').value = draft.submission;
    $('submission-label').textContent = finalized ? 'Submission text cleared after finalization' : 'Written submission';
    $('submission').hidden = finalized;
    $('ponder-review-prompt').hidden = !draft.result.assignment_prompt;
    $('ponder-review-prompt-text').textContent = draft.result.assignment_prompt || '';
    $('ponder-review-state').replaceChildren(batchStatusBadge(draft,'ready',Boolean(draft.warning)));
    const canvas = $('ponder-review-canvas');
    canvas.hidden = !finalized;
    canvas.textContent = draft.canvas_submitted_at ? 'Undo Canvas status' : 'Mark submitted to Canvas';
    canvas.onclick = async () => {
      canvas.disabled = true;
      try {
        await postPonderAction(ponderRowPath(id, position, 'canvas-submission'), {submitted:!draft.canvas_submitted_at});
        await openPonderDraft(id, position);
      } catch (error) { notice.textContent = error.message; }
      finally { canvas.disabled = false; }
    };
    $('save-review').textContent = 'Finalize grade';
    $('deep-review-panel').hidden = finalized;
    paintPonderResult(draft.result, draft.submission, {
      student: draft.student_id, displayName: draft.name,
      finalized: finalized ? draft : null,
    });
    $('ponder-review-columns').hidden = false;
    notice.textContent = finalized ? '' : draft.warning || '';
  } catch (error) {
    notice.textContent = error.message;
  }
}

async function copyPonderBatchFeedback(id, position) {
  const result = await readJson(await fetch(ponderRowPath(id, position, 'feedback')));
  try {
    await navigator.clipboard.writeText(result.feedback);
    return 'Student feedback copied.';
  } catch {
    const dialog = $('ponder-feedback-dialog');
    const field = $('ponder-feedback-text');
    field.value = result.feedback;
    if (!dialog.open) dialog.showModal();
    field.focus();
    field.select();
    return 'Student feedback selected.';
  }
}

function addPonderAction(container, label, name, id, position, execute, refresh = true) {
  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'secondary';
  button.textContent = label;
  button.setAttribute('aria-label', label + ' for ' + name);
  const key = id + '/' + position;
  button.disabled = pendingPonderActions.has(key);
  button.addEventListener('click', async () => {
    if (pendingPonderActions.has(key)) return;
    pendingPonderActions.add(key);
    button.disabled = true;
    const status = $('ponder-batch-action-status');
    status.textContent = refresh ? 'Updating ' + name + '…' : 'Copying feedback for ' + name + '…';
    try {
      const message = await execute();
      if (activePonderBatch !== id) return;
      status.textContent = message;
    } catch (error) {
      if (activePonderBatch === id) status.textContent = error.message;
    } finally {
      pendingPonderActions.delete(key);
      if (activePonderBatch === id && (refresh || !button.isConnected)) await refreshPonderBatch(id);
      button.disabled = false;
    }
  });
  container.append(button);
}

async function refreshPonderBatch(id) {
  const request = ++ponderBatchRequest;
  clearTimeout(ponderPoll);
  activePonderBatch = id;
  if (!id) {
    $('ponder-batch-table').hidden = true;
    $('ponder-batch-status').textContent = '';
    return;
  }
  try {
    const batch = await readJson(await fetch('/api/ponder-batches/' + id));
    if (request !== ponderBatchRequest) return;
    const list = $('ponder-batch-rows');
    list.replaceChildren();
    const ready = batch.rows.filter(row => row.state === 'ready').length;
    const finalized = batch.rows.filter(row => row.final_total != null).length;
    const submitted = batch.rows.filter(row => row.canvas_submitted_at).length;
    const failures = batch.rows.filter(row => row.state === 'error').length;
    $('ponder-batch-status').textContent = batch.title + ' / ' + ready + ' of ' + batch.rows.length + ' drafted'
      + (finalized > submitted ? ' / ' + (finalized - submitted) + ' finalized' : '')
      + (submitted ? ' / ' + submitted + ' submitted to Canvas' : '') + (failures ? ' / ' + failures + ' need attention' : '');
    for (const row of batchRowsInReviewOrder(batch.rows)) {
      const item = document.createElement('tr');
      addPonderCell(item, row.name, true);
      const status = addPonderCell(item, '');
      status.append(batchStatusBadge(row, row.state, Boolean(row.warning)));
      if (row.warning || row.error) {
        const message = document.createElement('p');
        message.className = 'hint';
        message.textContent = row.error || row.warning;
        status.append(message);
      }
      const score = row.final_total ?? row.proposed;
      addPonderCell(item, score == null ? '—' : score + '/' + batch.possible);
      const action = addPonderCell(item, '');
      const buttons = document.createElement('div');
      buttons.className = 'batch-actions';
      action.append(buttons);
      const addAction = (label, execute, refresh) => addPonderAction(buttons, label, row.name, id, row.position, execute, refresh);
      if (row.state === 'ready') {
        const link = document.createElement('a');
        link.className = 'secondary ponder-row-link';
        link.textContent = row.final_total == null ? 'Review' : 'View';
        link.setAttribute('aria-label', link.textContent + ' ' + row.name);
        link.href = ponderBatchUrl(id, row.position);
        buttons.append(link);
        if (row.can_finalize) {
          addAction('Finalize', async () => {
            const result = await postPonderAction(ponderRowPath(id, row.position, 'finalize'), {total:row.proposed});
            return row.name + ' finalized at ' + result.total + '/' + batch.possible + '.';
          });
        } else if (row.final_total != null) {
          if (row.has_feedback) addAction('Copy feedback', () => copyPonderBatchFeedback(id, row.position), false);
          const submitted = !row.canvas_submitted_at;
          addAction(submitted ? 'Mark submitted to Canvas' : 'Undo Canvas status', async () => {
            await postPonderAction(ponderRowPath(id, row.position, 'canvas-submission'), {submitted});
            return submitted ? 'Marked ' + row.name + ' as submitted to Canvas.' : 'Cleared Canvas status for ' + row.name + '.';
          });
        }
      } else if (row.state === 'error' && row.can_retry) {
        addAction('Retry', async () => {
          await postPonderAction(ponderRowPath(id, row.position), {});
          return 'Queued ' + row.name + ' for another attempt.';
        });
      }
      list.append(item);
    }
    $('ponder-batch-table').hidden = false;
    if (batch.rows.some(row => ['queued','processing'].includes(row.state)) && !document.hidden) {
      ponderPoll = setTimeout(() => refreshPonderBatch(id),4000);
    }
  } catch (error) {
    if (request === ponderBatchRequest) $('ponder-batch-status').textContent = error.message;
  }
}

$('ponder-batch-form').addEventListener('submit', async event => {
  event.preventDefault();
  const button = $('ponder-batch-start');
  const status = $('ponder-batch-status');
  const file = $('ponder-batch-file').files[0];
  if (!file || file.size > 50 * 1024 ** 2 || !/\.zip$/i.test(file.name)) {
    status.textContent = 'Choose a Canvas submissions ZIP up to 50 MB.';
    return;
  }
  button.disabled = true;
  status.textContent = 'Reading Canvas submissions…';
  try {
    const result = await readJson(await fetch('/api/ponder-batches',{
      method:'POST', headers:{'Content-Type':'application/octet-stream','X-Ensign-Week':$('ponder-batch-week').value},
      body:file,
    }));
    $('ponder-batch-file').value = '';
    history.replaceState(null, '', ponderBatchUrl(result.id));
    await loadPonderBatches(result.id);
    await refreshPonderBatch(result.id);
  } catch (error) {
    status.textContent = error.message;
  } finally {
    button.disabled = false;
  }
});

$('ponder-batch-existing').addEventListener('change', event => {
  const id = event.target.value;
  $('ponder-batch-action-status').textContent = '';
  history.replaceState(null, '', id ? ponderBatchUrl(id) : '/');
  refreshPonderBatch(id);
});
$('ponder-batch-panel').addEventListener('toggle', async event => {
  if (!event.currentTarget.open) return;
  try { await loadPonderBatches(); }
  catch (error) { $('ponder-batch-status').textContent = error.message; }
});
document.addEventListener('visibilitychange', () => {
  if (!document.hidden && activePonderBatch) refreshPonderBatch(activePonderBatch);
});

if (reviewPage) {
  for (const section of document.querySelectorAll('[data-ponder-home]')) section.hidden = true;
  const columns = $('ponder-review-columns');
  columns.append($('submission-card'), $('result'));
  $('ponder-back-to-batch').href = ponderBatchUrl(requestedBatch);
  $('ponder-review-page').hidden = false;
  $('ponder-review-notice').textContent = 'Loading the submission…';
  openPonderDraft(requestedBatch, reviewPosition);
} else if (requestedBatch) {
  $('ponder-batch-panel').open = true;
  refreshPonderBatch(requestedBatch);
}
