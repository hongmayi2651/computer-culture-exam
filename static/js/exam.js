/* 考试页逻辑：答题卡导航、服务端剩余时间倒计时、答案收集、交卷、实操题上传 */
(function () {
  'use strict';
  var app = document.getElementById('exam-app');
  if (!app) return;
  var paperId = app.dataset.paperId;
  var total = parseInt(app.dataset.total, 10) || 0;
  // 剩余时间由服务端按开考时刻计算，刷新页面不会重置
  var remaining = parseInt(app.dataset.remainingSeconds, 10) || 0;
  var submitted = false;

  /* ---------- 答题卡导航 ---------- */
  var cards = Array.prototype.slice.call(document.querySelectorAll('.question-card[data-qid]'));
  var navBox = document.getElementById('question-nav');
  cards.forEach(function (card, i) {
    var chip = document.createElement('button');
    chip.type = 'button';
    chip.className = 'nav-chip';
    chip.textContent = String(i + 1);
    chip.title = '第 ' + (i + 1) + ' 题';
    chip.addEventListener('click', function () {
      card.scrollIntoView({ behavior: 'smooth', block: 'center' });
      card.classList.remove('flash-card');
      void card.offsetWidth;
      card.classList.add('flash-card');
    });
    navBox.appendChild(chip);
  });

  var opNav = document.getElementById('op-nav');
  document.querySelectorAll('.op-card').forEach(function (card) {
    if (!opNav) return;
    var chip = document.createElement('button');
    chip.type = 'button';
    chip.className = 'nav-chip nav-chip-op';
    var short = card.dataset.opId.replace('op-', '').toUpperCase();
    chip.textContent = short.length > 4 ? short.slice(0, 4) : short;
    chip.title = card.querySelector('.op-title').textContent;
    chip.addEventListener('click', function () {
      card.scrollIntoView({ behavior: 'smooth', block: 'center' });
    });
    opNav.appendChild(chip);
  });

  /* ---------- 作答状态 ---------- */
  function isAnswered(card) {
    if (card.dataset.type === 'fill') {
      var input = card.querySelector('input[type=text]');
      return !!(input && input.value.trim());
    }
    return card.querySelectorAll('input:checked').length > 0;
  }

  function refreshState() {
    var done = 0;
    cards.forEach(function (card, i) {
      var ok = isAnswered(card);
      navBox.children[i].classList.toggle('done', ok);
      if (ok) done++;
    });
    document.getElementById('answered-count').textContent = String(done);
  }

  document.querySelectorAll('.question-card input').forEach(function (input) {
    input.addEventListener('change', function () {
      var label = input.closest('label.option');
      if (label) label.classList.toggle('selected', input.checked);
      if (input.type === 'radio' && input.checked) {
        var card = input.closest('.question-card');
        card.querySelectorAll('label.option').forEach(function (l) {
          if (l !== label) l.classList.remove('selected');
        });
      }
      refreshState();
    });
    if (input.type === 'text') {
      input.addEventListener('input', refreshState);
    }
  });

  /* ---------- 实操题上传（一题可传多个文件） ---------- */
  document.querySelectorAll('.op-card').forEach(function (card) {
    var opId = card.dataset.opId;
    var input = card.querySelector('.op-file');
    var btn = card.querySelector('.op-upload-btn');
    var status = card.querySelector('.op-status');
    var list = card.querySelector('.op-files');

    function refreshStatus() {
      var n = list ? list.querySelectorAll('li').length : 0;
      if (n > 0) {
        status.textContent = '已上传 ' + n + ' 个文件';
        status.className = 'op-status ok';
      } else {
        status.textContent = '未上传';
        status.className = 'op-status';
      }
    }

    function addRow(name) {
      if (!list) { return; }
      var li = document.createElement('li');
      var span = document.createElement('span');
      span.className = 'op-file-name';
      span.textContent = name;
      var del = document.createElement('button');
      del.type = 'button';
      del.className = 'op-file-del';
      del.title = '删除该文件';
      del.textContent = '删除';
      del.addEventListener('click', function () {
        if (!confirm('确定删除已上传的“' + name + '”吗？')) { return; }
        del.disabled = true;
        fetch('/exam/' + paperId + '/upload/' + opId + '/remove', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ display_name: name })
        }).then(function (res) {
          return res.json().then(function (d) {
            if (!res.ok) { throw new Error(d.error || '删除失败'); }
            return d;
          });
        }).then(function (d) {
          if (d.files) { renderFiles(d.files); } else { li.remove(); refreshStatus(); }
        }).catch(function (e) {
          alert(e.message);
          del.disabled = false;
        });
      });
      li.appendChild(span);
      li.appendChild(del);
      list.appendChild(li);
    }

    function renderFiles(names) {
      if (!list) { return; }
      list.textContent = '';
      names.forEach(addRow);
      refreshStatus();
    }

    /* 把模板里已渲染的文件列表接管过来，补上删除按钮的事件 */
    if (list) {
      var existed = [];
      list.querySelectorAll('.op-file-name').forEach(function (s) { existed.push(s.textContent); });
      renderFiles(existed);
    }

    btn.addEventListener('click', function () {
      var picked = input.files ? Array.prototype.slice.call(input.files) : [];
      if (!picked.length) { alert('请先选择要上传的文件'); return; }
      btn.disabled = true;
      status.textContent = '上传中…';
      status.className = 'op-status';
      var fails = [];
      var latestFiles = null;
      var nextIndex = 0;
      var concurrency = Math.min(3, picked.length);
      function uploadOne(file) {
        var fd = new FormData();
        fd.append('file', file);
        return fetch('/exam/' + paperId + '/upload/' + opId, { method: 'POST', body: fd })
          .then(function (res) {
            return res.json().then(function (d) {
              if (!res.ok) { throw new Error(d.error || '上传失败'); }
              return d;
            });
          })
          .then(function (d) {
            if (d.files) {
              /* 并发上传返回顺序可能乱序，只采用包含文件最多的那份列表 */
              if (!latestFiles || d.files.length >= latestFiles.length) {
                latestFiles = d.files;
                renderFiles(latestFiles);
              }
            } else {
              addRow(d.display_name);
              refreshStatus();
            }
          })
          .catch(function (e) {
            fails.push(file.name + '：' + e.message);
          });
      }
      function worker() {
        if (nextIndex >= picked.length) { return Promise.resolve(); }
        var file = picked[nextIndex++];
        return uploadOne(file).then(worker);
      }
      var workers = [];
      for (var w = 0; w < concurrency; w++) { workers.push(worker()); }
      Promise.all(workers).then(function () {
        input.value = '';
        refreshStatus();
        if (fails.length) { alert('以下文件上传失败\n' + fails.join('\n')); }
      }).finally(function () { btn.disabled = false; });
    });
  });

  /* ---------- 答案收集与交卷 ---------- */
  function collectAnswers() {
    var answers = {};
    cards.forEach(function (card) {
      var qid = card.dataset.qid;
      var type = card.dataset.type;
      var val = null;
      if (type === 'multiple') {
        var arr = Array.prototype.slice.call(card.querySelectorAll('input:checked')).map(function (i) { return i.value; });
        if (arr.length) val = arr;
      } else if (type === 'fill') {
        var v = card.querySelector('input[type=text]').value.trim();
        if (v) val = v;
      } else {
        var checked = card.querySelector('input:checked');
        if (checked) val = checked.value;
      }
      if (val !== null) answers[qid] = val;
    });
    return answers;
  }

  var mask = document.getElementById('timeup-mask');
  var maskSub = document.getElementById('timeup-sub');
  var retryBtn = document.getElementById('retry-btn');

  function doSubmit(auto) {
    if (submitted) return;
    var answers = collectAnswers();
    var answeredCount = Object.keys(answers).length;
    if (!auto && answeredCount < total) {
      if (!window.confirm('还有 ' + (total - answeredCount) + ' 题未作答，确定交卷吗？')) return;
    }
    submitted = true;
    var btn = document.getElementById('submit-btn');
    if (btn) { btn.disabled = true; btn.textContent = '交卷中…'; }
    if (auto && mask) {
      mask.hidden = false;
      maskSub.textContent = '正在自动交卷…';
      if (retryBtn) retryBtn.hidden = true;
    }
    fetch('/exam/' + paperId + '/submit', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ answers: answers })
    })
      .then(function (res) {
        return res.json().then(function (d) {
          if (!res.ok) throw new Error(d.error || '交卷失败');
          return d;
        });
      })
      .then(function (d) { window.location.href = d.redirect; })
      .catch(function (e) {
        submitted = false;
        if (btn) { btn.disabled = false; btn.textContent = '交卷'; }
        if (auto && mask) {
          maskSub.textContent = '自动交卷失败：' + e.message + '，请手动重试';
          if (retryBtn) retryBtn.hidden = false;
        } else {
          alert(e.message);
        }
      });
  }

  document.getElementById('submit-btn').addEventListener('click', function () { doSubmit(false); });
  if (retryBtn) {
    retryBtn.addEventListener('click', function () {
      retryBtn.hidden = true;
      doSubmit(true);
    });
  }

  window.addEventListener('beforeunload', function (e) {
    if (!submitted) { e.preventDefault(); e.returnValue = ''; }
  });

  /* ---------- 计时（剩余秒数来自服务端） ---------- */
  function fmt(sec) {
    var m = Math.floor(sec / 60);
    var s = sec % 60;
    return (m < 10 ? '0' : '') + m + ':' + (s < 10 ? '0' : '') + s;
  }

  var timerEl = document.getElementById('timer');
  if (remaining > 0 && timerEl) {
    timerEl.textContent = fmt(remaining);
    var tick = setInterval(function () {
      remaining--;
      if (remaining <= 0) {
        clearInterval(tick);
        timerEl.textContent = '00:00';
        doSubmit(true);
        return;
      }
      timerEl.textContent = fmt(remaining);
      if (remaining < 300) timerEl.classList.add('danger');
    }, 1000);
  }

  /* ---------- 心跳：每 10 秒把答案落盘 + 上报状态（服务端据此做监考看板） ---------- */
  var saveHint = document.getElementById('save-hint');
  var heartbeatSeconds = 10;

  function syncTimer(serverRemaining) {
    if (typeof serverRemaining !== 'number' || serverRemaining < 0) { return; }
    if (!timerEl) { return; }
    if (Math.abs(serverRemaining - remaining) > 3) {
      remaining = serverRemaining;
      timerEl.textContent = fmt(remaining);
    }
  }

  function markSaved(text) {
    if (!saveHint) { return; }
    saveHint.textContent = text;
    saveHint.classList.add('ok');
  }

  function sendHeartbeat(visible) {
    if (submitted) { return; }
    fetch('/exam/' + paperId + '/heartbeat', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ answers: collectAnswers(), visible: visible })
    }).then(function (res) {
      return res.json().then(function (d) {
        if (!res.ok) { return null; }
        return d;
      });
    }).then(function (d) {
      if (!d) {
        if (saveHint) { saveHint.textContent = '自动保存暂停'; saveHint.classList.remove('ok'); }
        return;
      }
      syncTimer(d.remaining);
      markSaved(d.saved_at ? '已保存 ' + String(d.saved_at).slice(11) : '已保存');
    }).catch(function () {
      if (saveHint) { saveHint.textContent = '网络异常，暂未保存'; saveHint.classList.remove('ok'); }
    });
  }

  function beacon(visible) {
    if (submitted) { return; }
    try {
      var body = new Blob([JSON.stringify({ answers: collectAnswers(), visible: visible })],
                          { type: 'application/json' });
      navigator.sendBeacon('/exam/' + paperId + '/heartbeat', body);
    } catch (e) { /* 浏览器不支持就靠下一次心跳 */ }
  }

  var hbTimer = setInterval(function () {
    sendHeartbeat(document.visibilityState === 'visible');
  }, heartbeatSeconds * 1000);

  document.addEventListener('visibilitychange', function () {
    sendHeartbeat(document.visibilityState === 'visible');
  });

  /* 关页面/切走前用 beacon 补一次，尽量把最后几道题的答案留在服务端 */
  window.addEventListener('pagehide', function () { beacon(false); });

  refreshState();
  sendHeartbeat(true);
  if (saveHint) { saveHint.textContent = '答案自动保存'; saveHint.classList.remove('ok'); }
})();
