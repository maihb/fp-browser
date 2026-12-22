/* Downloads drawer: files a workspace's browser saved on the server.
   文件名由网页决定，不可信：只用 textContent 和 DOM 赋值，不要拼进 innerHTML 或 onclick。 */
let filesEnvId = null;
let filesTimer = null;
let filesSig = '';

function fmtFileSize(n) {
  if (n < 1024) return n + ' B';
  const units = ['KB', 'MB', 'GB', 'TB'];
  let v = n / 1024;
  let i = 0;
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
  return v.toFixed(v < 10 ? 1 : 0) + ' ' + units[i];
}

function openDownloads(id) {
  closeRowMenu();
  const p = state.profiles.find(x => x.id === id);
  if (!p) return;
  filesEnvId = id;
  filesSig = '';
  document.getElementById('filesTitle').textContent = '下载文件 · ' + p.name;
  document.getElementById('filesHint').textContent = '正在读取…';
  document.getElementById('filesList').replaceChildren();
  document.getElementById('filesBackdrop').classList.add('open');
  document.getElementById('filesDrawer').classList.add('open');
  document.getElementById('filesDrawer').setAttribute('aria-hidden', 'false');
  clearInterval(filesTimer);
  filesTimer = setInterval(() => { if (!document.hidden) loadDownloads(); }, 3000);
  loadDownloads();
}

function closeDownloads() {
  clearInterval(filesTimer);
  filesTimer = null;
  filesEnvId = null;
  document.getElementById('filesBackdrop').classList.remove('open');
  document.getElementById('filesDrawer').classList.remove('open');
  document.getElementById('filesDrawer').setAttribute('aria-hidden', 'true');
  document.getElementById('filesList').replaceChildren();
}

function downloadsUrl(id, name) {
  return 'api/profiles/' + encodeURIComponent(id) + '/downloads' + (name == null ? '' : '/' + encodeURIComponent(name));
}

async function loadDownloads() {
  const id = filesEnvId;
  if (!id) return;
  try {
    const data = await api(downloadsUrl(id));
    if (filesEnvId !== id) return;
    // 没有变化就不重画，免得正要点的按钮被换掉。
    const sig = JSON.stringify(data.files);
    if (sig === filesSig) return;
    filesSig = sig;
    document.getElementById('filesHint').textContent = data.files.length ? '' : '还没有下载过文件。在这个环境里下载的文件会出现在这里。';
    document.getElementById('filesList').replaceChildren(...data.files.map(f => buildFileRow(id, f)));
  } catch (e) {
    if (filesEnvId !== id) return;
    filesSig = '';
    document.getElementById('filesHint').textContent = '读取失败：' + e.message;
  }
}

function buildFileRow(id, f) {
  const row = document.createElement('div');
  row.className = 'file-row';

  const info = document.createElement('div');
  info.className = 'file-info';
  const name = document.createElement('div');
  name.className = 'file-name';
  name.textContent = f.name;
  const meta = document.createElement('div');
  meta.className = 'file-meta';
  const when = new Date(f.mtime * 1000).toLocaleString('zh-CN', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit' });
  meta.textContent = fmtFileSize(f.size) + ' · ' + when + (f.partial ? ' · 未下载完' : '');
  info.append(name, meta);
  row.append(info);

  if (!f.partial) {
    const save = document.createElement('a');
    save.className = 'btn btn-sm';
    save.href = './' + downloadsUrl(id, f.name);
    save.setAttribute('download', '');
    save.textContent = '存到本机';
    row.append(save);
  }
  const del = document.createElement('button');
  del.type = 'button';
  del.className = 'btn btn-sm btn-danger-hover';
  del.textContent = '删除';
  del.addEventListener('click', () => removeDownload(id, f.name));
  row.append(del);
  return row;
}

async function removeDownload(id, name) {
  if (!confirm('删除“' + name + '”？删除后无法恢复。')) return;
  try {
    await api(downloadsUrl(id, name), { method: 'DELETE' });
    toast('已删除');
  } catch (e) {
    toast(e.message);
  }
  loadDownloads();
}
