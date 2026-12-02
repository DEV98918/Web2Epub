const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));

const state = { chapters: [], sourceUrl: '', jobId: null, timer: null };

function setMsg(text, cls = '') {
  const el = $('parseMsg');
  el.textContent = text || '';
  el.className = 'msg ' + cls;
}

async function postJSON(url, data) {
  const resp = await fetch(url, {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(data),
  });
  const body = await resp.json().catch(() => ({}));
  if (!resp.ok || body.ok === false) throw new Error(body.error || `HTTP ${resp.status}`);
  return body;
}

function options() {
  return {
    url: $('url').value.trim(),
    allPages: $('allPages').checked,
    obeyRobots: $('obeyRobots').checked,
    cache: $('cache').checked,
    delay: parseFloat($('delay').value) || 0,
    userAgent: $('userAgent').value.trim(),
    cookie: $('cookie').value.trim(),
  };
}

async function parse() {
  const btn = $('parseBtn');
  btn.disabled = true; btn.textContent = '解析中…';
  setMsg('');
  try {
    const data = await postJSON('/api/parse', options());
    state.chapters = data.chapters;
    state.sourceUrl = data.sourceUrl;
    $('chapterCount').textContent = `共 ${data.chapters.length} 章`;
    if (!$('bookTitle').value.trim()) $('bookTitle').value = data.title || '';
    if (!$('bookAuthor').value.trim()) $('bookAuthor').value = data.author || '';
    $('chapterToolbar').classList.toggle('hidden', data.chapters.length === 0);
    renderChapters();
    $('buildBtn').disabled = data.chapters.length === 0;
    const warnings = [];
    if (data.warning) warnings.push(data.warning);
    if (data.tocPages > 1) warnings.push(`已抓取 ${data.tocPages} 页目录`);
    setMsg(warnings.join('；') || `解析成功：${data.chapters.length} 章`, warnings.length ? 'warn' : 'ok');
  } catch (err) {
    setMsg(err.message, 'error');
  } finally {
    btn.disabled = false; btn.textContent = '解析目录';
  }
}

function renderChapters() {
  const query = ($('search').value || '').trim().toLowerCase();
  const visible = state.chapters.map((c, i) => ({c, i})).filter(({c}) => !query || c.title.toLowerCase().includes(query));
  $('chapterList').innerHTML = visible.map(({c, i}) => `
    <div class="chapter-row">
      <input type="checkbox" data-idx="${i}" ${c.selected ? 'checked' : ''} aria-label="选择章节">
      <span class="idx">${esc(c.number ?? i + 1)}</span>
      <input class="title" type="text" data-idx="${i}" value="${esc(c.title)}" aria-label="章节标题">
      <span class="url" title="${esc(c.url)}">${esc(c.url)}</span>
    </div>`).join('') || '<div class="chapter-row">没有匹配的章节</div>';
}

$('chapterList').addEventListener('change', (e) => {
  if (e.target.matches('input[type="checkbox"]')) {
    state.chapters[Number(e.target.dataset.idx)].selected = e.target.checked;
  }
});
$('chapterList').addEventListener('input', (e) => {
  if (e.target.matches('input.title')) {
    state.chapters[Number(e.target.dataset.idx)].title = e.target.value;
  }
});
$('search').addEventListener('input', renderChapters);

$('chapterToolbar').addEventListener('click', (e) => {
  const act = e.target.dataset.act;
  if (!act) return;
  if (act === 'all') state.chapters.forEach((c) => c.selected = true);
  if (act === 'none') state.chapters.forEach((c) => c.selected = false);
  if (act === 'invert') state.chapters.forEach((c) => c.selected = !c.selected);
  if (act === 'range') {
    const from = parseInt($('rangeFrom').value, 10) || 1;
    const to = parseInt($('rangeTo').value, 10) || state.chapters.length;
    state.chapters.forEach((c, i) => c.selected = (i + 1 >= from && i + 1 <= to));
  }
  renderChapters();
});

function appendLog(text) {
  const el = $('log');
  el.textContent = (el.textContent ? el.textContent + '\n' : '') + text;
  el.scrollTop = el.scrollHeight;
}

async function poll(jobId) {
  if (state.timer) clearInterval(state.timer);
  state.timer = setInterval(async () => {
    try {
      const resp = await fetch('/api/job/' + jobId);
      const job = await resp.json();
      const pct = job.total ? Math.round((job.done / job.total) * 100) : 0;
      $('progressFill').style.width = pct + '%';
      $('progressText').textContent = `${job.done}/${job.total} · ${pct}%`;
      const last = job.log[job.log.length - 1];
      if (last && $('log').dataset.last !== last) {
        appendLog(last);
        $('log').dataset.last = last;
      }
      if (job.status === 'done' || job.status === 'error') {
        clearInterval(state.timer); state.timer = null;
        $('buildBtn').disabled = false;
        if (job.status === 'error') {
          appendLog('错误：' + job.error);
          $('progressText').textContent = '生成失败';
          $('result').className = 'result';
          $('result').innerHTML = `<h3 style="color:var(--err)">生成失败</h3><div class="meta">${esc(job.error)}</div>`;
        } else {
          showResult(job.result);
        }
      }
    } catch (err) {
      appendLog('轮询失败：' + err.message);
    }
  }, 600);
}

function showResult(r) {
  const failed = r.chaptersFailed || [];
  const badChecks = (r.validation?.checks || []).filter((c) => !c.ok);
  $('result').className = 'result';
  $('result').innerHTML = `
    <h3>✓ EPUB 已生成</h3>
    <div class="meta">${esc(r.title)} · ${r.chaptersDone} 章 · 约 ${r.totalChars.toLocaleString()} 字 · 插图 ${r.images} 张</div>
    <div class="meta">文件：${esc(r.filename)}${badChecks.length ? ' · 自检告警：' + badChecks.map((c) => esc(c.name)).join('、') : ' · 自检通过'}</div>
    ${failed.length ? `<div class="fail">${failed.length} 章抓取失败（已跳过）：<br>${failed.slice(0, 8).map((f) => esc(f.title) + ' — ' + esc(f.error)).join('<br>')}</div>` : ''}
    <a href="/api/download/${state.jobId}" download>下载 EPUB</a>`;
}

async function build() {
  const chosen = state.chapters.filter((c) => c.selected);
  if (!chosen.length) { setMsg('请至少勾选一章', 'error'); return; }
  const btn = $('buildBtn');
  btn.disabled = true;
  $('log').textContent = ''; delete $('log').dataset.last;
  $('result').className = 'result hidden';
  $('progressFill').style.width = '0%';
  try {
    const mode = document.querySelector('input[name="mode"]:checked').value;
    const data = await postJSON('/api/build', {
      ...options(),
      chapters: chosen.map((c) => ({title: c.title, url: c.url, urls: c.urls})),
      title: $('bookTitle').value.trim() || '未命名小说',
      author: $('bookAuthor').value.trim(),
      mode,
      workers: parseInt($('workers').value, 10) || 4,
    });
    state.jobId = data.jobId;
    $('progressText').textContent = '排队中';
    poll(data.jobId);
  } catch (err) {
    setMsg(err.message, 'error');
    btn.disabled = false;
  }
}

$('parseBtn').addEventListener('click', parse);
$('buildBtn').addEventListener('click', build);
$('url').addEventListener('keydown', (e) => { if (e.key === 'Enter') parse(); });
