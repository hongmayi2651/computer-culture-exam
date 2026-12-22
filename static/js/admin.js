/* 教师后台逻辑：班级管理、题库、操作题库（含素材）、选题组卷、发布收卷、成绩批改、统计 */
(function () {
  'use strict';
  var csrf = document.querySelector('meta[name="csrf-token"]').content;
  var settings = JSON.parse(document.getElementById('settings-data').textContent);
  var typeLabels = JSON.parse(document.getElementById('type-labels-data').textContent);
  var moduleNames = JSON.parse(document.getElementById('module-names-data').textContent);
  var TYPE_ORDER = ['single', 'multiple', 'judge', 'fill'];
  var editingId = null;
  var editingOid = null;
  var gradeRecordId = null;
  var currentMaterial = null;

  function api(method, url, body) {
    var opts = { method: method, headers: { 'X-CSRF-Token': csrf } };
    if (body !== undefined) {
      opts.headers['Content-Type'] = 'application/json';
      opts.body = JSON.stringify(body);
    }
    return fetch(url, opts).then(function (res) {
      return res.json().then(function (data) {
        if (!res.ok) {
          var msg = data.error || ('请求失败 ' + res.status);
          if (data.errors && data.errors.length) msg += '\n' + data.errors.join('\n');
          throw new Error(msg);
        }
        return data;
      });
    });
  }

  function apiUpload(url, file) {
    var fd = new FormData();
    fd.append('file', file);
    return fetch(url, { method: 'POST', headers: { 'X-CSRF-Token': csrf }, body: fd })
      .then(function (res) {
        return res.json().then(function (data) {
          if (!res.ok) {
            var msg = data.error || ('上传失败 ' + res.status);
            if (data.errors && data.errors.length) msg += '\n' + data.errors.join('\n');
            throw new Error(msg);
          }
          return data;
        });
      });
  }

  function toast(msg, ok) {
    var el = document.getElementById('toast-box');
    if (!el) { el = document.createElement('div'); el.id = 'toast-box'; document.body.appendChild(el); }
    var t = document.createElement('div');
    t.className = 'toast ' + (ok === false ? 'toast-err' : 'toast-ok');
    t.textContent = msg;
    el.appendChild(t);
    setTimeout(function () { t.remove(); }, 3200);
  }

  function td(text, cls) {
    var d = document.createElement('td');
    if (cls) d.className = cls;
    d.textContent = text;
    return d;
  }

  function linkBtn(label, fn, danger) {
    var b = document.createElement('button');
    b.type = 'button';
    b.className = 'link-btn' + (danger ? ' danger' : '');
    b.textContent = label;
    b.addEventListener('click', fn);
    return b;
  }

  document.querySelectorAll('.tab').forEach(function (t) {
    t.addEventListener('click', function () {
      document.querySelectorAll('.tab').forEach(function (x) { x.classList.remove('active'); });
      document.querySelectorAll('.tab-panel').forEach(function (x) { x.classList.remove('active'); });
      t.classList.add('active');
      var name = t.dataset.tab;
      document.getElementById('tab-' + name).classList.add('active');
      if (name === 'students') loadStudents();
      if (name === 'exam') loadExamState();
      if (name === 'live') { loadLive(); startLiveTimer(); }
      if (name === 'records') { loadExportOptions(); loadRecords(); }
      if (name === 'stats') loadStats();
      if (name === 'operations') loadOperations();
      if (name === 'paper') loadPaper();
      if (name !== 'live') stopLiveTimer();
    });
  });

  /* ================= 班级与学生 ================= */
  function renderClasses(classes) {
    var box = document.getElementById('class-chips');
    box.textContent = '';
    if (!classes.length) {
      var hint = document.createElement('span');
      hint.className = 'td-dim';
      hint.textContent = '暂无班级，请添加或通过名单导入自动创建';
      box.appendChild(hint);
    }
    classes.forEach(function (c) {
      var chip = document.createElement('span');
      chip.className = 'class-chip';
      chip.appendChild(document.createTextNode(c));
      var x = document.createElement('button');
      x.type = 'button';
      x.className = 'class-chip-del';
      x.title = '删除班级';
      x.textContent = '×';
      x.addEventListener('click', function () {
        if (!window.confirm('确定删除班级「' + c + '」吗？（班级下有学生时不能删除）')) return;
        api('POST', '/api/admin/classes/delete', { name: c }).then(function (d) {
          toast('已删除班级'); renderClasses(d.classes); loadStudents();
        }).catch(function (e) { toast(e.message, false); });
      });
      chip.appendChild(x);
      box.appendChild(chip);
    });
    ['sf-class', 'fr-class'].forEach(function (id) {
      var sel = document.getElementById(id);
      var cur = sel.value;
      sel.textContent = '';
      var all = document.createElement('option');
      all.value = ''; all.textContent = '全部班级';
      sel.appendChild(all);
      classes.forEach(function (c) {
        var o = document.createElement('option');
        o.value = c; o.textContent = c;
        sel.appendChild(o);
      });
      if (classes.indexOf(cur) !== -1) sel.value = cur;
    });
  }

  function loadStudents() {
    api('GET', '/api/admin/students').then(function (data) {
      renderClasses(data.classes);
      var kw = document.getElementById('sf-kw').value.trim().toLowerCase();
      var cls = document.getElementById('sf-class').value;
      var tb = document.getElementById('student-tbody');
      tb.textContent = '';
      var shown = 0;
      data.students.forEach(function (s) {
        if (cls && s.class !== cls) return;
        if (kw && (s.id + s.name).toLowerCase().indexOf(kw) === -1) return;
        shown++;
        var tr = document.createElement('tr');
        tr.appendChild(td(s.id, 'mono'));
        tr.appendChild(td(s.name));
        tr.appendChild(td(s.class));
        var act = document.createElement('td');
        act.className = 'td-actions';
        act.appendChild(linkBtn('删除', function () {
          if (!window.confirm('确定移除学生 ' + s.name + '（' + s.id + '）吗？')) return;
          api('DELETE', '/api/admin/students/' + encodeURIComponent(s.id)).then(function () {
            toast('已移除'); loadStudents();
          }).catch(function (e) { toast(e.message, false); });
        }, true));
        tr.appendChild(act);
        tb.appendChild(tr);
      });
      document.getElementById('student-total').textContent =
        '共 ' + data.total + ' 名学生' + (shown !== data.total ? '（当前显示 ' + shown + ' 名）' : '');
    }).catch(function (e) { toast(e.message, false); });
  }

  document.getElementById('btn-add-class').addEventListener('click', function () {
    var inp = document.getElementById('new-class');
    var name = inp.value.trim();
    if (!name) { toast('请输入班级名称', false); return; }
    api('POST', '/api/admin/classes', { name: name }).then(function (d) {
      toast('已添加班级'); inp.value = ''; renderClasses(d.classes);
    }).catch(function (e) { toast(e.message, false); });
  });

  function showImportResult(d) {
    var el = document.getElementById('import-result');
    var parts = ['新增 ' + d.added + ' 人', '更新 ' + d.updated + ' 人'];
    if (d.classes_added && d.classes_added.length) parts.push('新班级：' + d.classes_added.join('、'));
    if (d.errors && d.errors.length) parts.push('忽略 ' + d.errors.length + ' 行（' + d.errors[0] + '）');
    el.textContent = parts.join('；');
    loadStudents();
  }

  document.getElementById('btn-import-text').addEventListener('click', function () {
    var text = document.getElementById('import-text').value;
    if (!text.trim()) { toast('请粘贴学生名单', false); return; }
    api('POST', '/api/admin/students/import', { text: text }).then(function (d) {
      toast('导入完成'); showImportResult(d);
      document.getElementById('import-text').value = '';
    }).catch(function (e) { toast(e.message, false); });
  });

  document.getElementById('import-file').addEventListener('change', function () {
    var f = this.files && this.files[0];
    if (!f) return;
    apiUpload('/api/admin/students/import_file', f).then(function (d) {
      toast('文件导入完成'); showImportResult(d);
    }).catch(function (e) { toast(e.message, false); });
    this.value = '';
  });

  document.getElementById('sf-class').addEventListener('change', loadStudents);
  document.getElementById('sf-kw').addEventListener('input', loadStudents);

  /* ================= 理论题库 ================= */
  function loadQuestions() {
    var p = new URLSearchParams();
    var m = document.getElementById('f-module').value;
    var t = document.getElementById('f-type').value;
    var kw = document.getElementById('f-kw').value.trim();
    if (m) p.set('module', m);
    if (t) p.set('type', t);
    if (kw) p.set('q', kw);
    api('GET', '/api/admin/questions?' + p.toString()).then(function (data) {
      var tb = document.getElementById('q-tbody');
      tb.textContent = '';
      data.questions.forEach(function (q) {
        var tr = document.createElement('tr');
        tr.appendChild(td(q.id, 'td-dim mono'));
        tr.appendChild(td(moduleNames[q.module] || q.module));
        tr.appendChild(td(typeLabels[q.type] || q.type));
        var stemTd = document.createElement('td');
        var stem = document.createElement('span');
        stem.className = 'stem-clip';
        stem.textContent = q.stem;
        stem.title = q.stem;
        stemTd.appendChild(stem);
        tr.appendChild(stemTd);
        tr.appendChild(td('★'.repeat(q.difficulty), 'td-dim'));
        var act = document.createElement('td');
        act.className = 'td-actions';
        act.appendChild(linkBtn('编辑', function () { openQModal(q); }));
        act.appendChild(linkBtn('删除', function () {
          if (!window.confirm('确定删除试题 ' + q.id + ' 吗？')) return;
          api('DELETE', '/api/admin/questions/' + q.id).then(function () { toast('已删除'); loadQuestions(); }).catch(function (e) { toast(e.message, false); });
        }, true));
        tr.appendChild(act);
        tb.appendChild(tr);
      });
      document.getElementById('q-total').textContent = '共 ' + data.total + ' 题';
    }).catch(function (e) { toast(e.message, false); });
  }

  function renderQOptions(q) {
    var wrap = document.getElementById('qf-options');
    wrap.textContent = '';
    var type = document.getElementById('qf-type').value;
    var n = type === 'single' ? 4 : (type === 'multiple' ? 6 : 0);
    var opts = (q && q.options) || [];
    for (var i = 0; i < n; i++) {
      var row = document.createElement('div');
      row.className = 'opt-edit-row';
      var letter = document.createElement('span');
      letter.className = 'letter';
      letter.textContent = 'ABCDEF'[i];
      var inp = document.createElement('input');
      inp.className = 'inp';
      inp.dataset.optIndex = String(i);
      inp.value = opts[i] || '';
      row.appendChild(letter);
      row.appendChild(inp);
      wrap.appendChild(row);
    }
    var note = document.createElement('div');
    note.className = 'form-note';
    if (type === 'judge') note.textContent = '判断题选项固定为：正确 / 错误';
    if (type === 'fill') note.textContent = '填空题无选项，请在“答案”中直接填写（多个可接受答案用 | 分隔）';
    if (type === 'multiple') note.textContent = '多选题填写 4~6 个选项（至少 4 个），并勾选全部正确答案';
    wrap.appendChild(note);
  }

  function renderQAnswer(q) {
    var wrap = document.getElementById('qf-answer');
    wrap.textContent = '';
    var type = document.getElementById('qf-type').value;
    var ans = q ? q.answer : null;
    if (type === 'single') {
      var sel = document.createElement('select');
      sel.className = 'inp';
      sel.id = 'qa-select';
      ['A', 'B', 'C', 'D'].forEach(function (l) {
        var o = document.createElement('option');
        o.value = l; o.textContent = l;
        sel.appendChild(o);
      });
      if (typeof ans === 'string') sel.value = ans;
      wrap.appendChild(sel);
    } else if (type === 'multiple') {
      ['A', 'B', 'C', 'D', 'E', 'F'].forEach(function (l) {
        var lab = document.createElement('label');
        lab.className = 'check-inline';
        var c = document.createElement('input');
        c.type = 'checkbox'; c.value = l; c.className = 'qa-check';
        if (Array.isArray(ans) && ans.indexOf(l) !== -1) c.checked = true;
        lab.appendChild(c);
        lab.appendChild(document.createTextNode(' ' + l));
        wrap.appendChild(lab);
      });
    } else if (type === 'judge') {
      ['正确', '错误'].forEach(function (v) {
        var lab = document.createElement('label');
        lab.className = 'check-inline';
        var c = document.createElement('input');
        c.type = 'radio'; c.name = 'qa-judge'; c.value = v;
        if (ans === v) c.checked = true;
        lab.appendChild(c);
        lab.appendChild(document.createTextNode(' ' + v));
        wrap.appendChild(lab);
      });
    } else {
      var inp = document.createElement('input');
      inp.className = 'inp';
      inp.id = 'qa-fill';
      inp.value = Array.isArray(ans) ? ans.join('|') : (ans || '');
      wrap.appendChild(inp);
    }
  }

  function openQModal(q) {
    editingId = q ? q.id : null;
    document.getElementById('q-modal-title').textContent = q ? '编辑试题 ' + q.id : '新增试题';
    document.getElementById('qf-module').value = q ? q.module : (document.getElementById('f-module').value || 'computer_basics');
    document.getElementById('qf-type').value = q ? q.type : 'single';
    document.getElementById('qf-stem').value = q ? q.stem : '';
    document.getElementById('qf-explanation').value = q ? (q.explanation || '') : '';
    document.getElementById('qf-difficulty').value = q ? String(q.difficulty) : '2';
    renderQOptions(q);
    renderQAnswer(q);
    document.getElementById('q-modal').hidden = false;
    document.getElementById('qf-stem').focus();
  }

  function collectQForm() {
    var type = document.getElementById('qf-type').value;
    var stem = document.getElementById('qf-stem').value.trim();
    if (!stem) { toast('题干不能为空', false); return null; }
    var q = {
      module: document.getElementById('qf-module').value,
      type: type, stem: stem,
      explanation: document.getElementById('qf-explanation').value.trim(),
      difficulty: parseInt(document.getElementById('qf-difficulty').value, 10)
    };
    if (type === 'single') {
      q.options = [0, 1, 2, 3].map(function (i) {
        return document.querySelector('#qf-options input[data-opt-index="' + i + '"]').value.trim();
      });
      if (q.options.some(function (o) { return !o; })) { toast('请填写全部 4 个选项', false); return null; }
      q.answer = document.getElementById('qa-select').value;
    } else if (type === 'multiple') {
      q.options = [0, 1, 2, 3, 4, 5].map(function (i) {
        return document.querySelector('#qf-options input[data-opt-index="' + i + '"]').value.trim();
      }).filter(Boolean);
      if (q.options.length < 4) { toast('多选题至少填写 4 个选项', false); return null; }
      q.answer = Array.prototype.slice.call(document.querySelectorAll('.qa-check:checked')).map(function (c) { return c.value; });
      if (q.answer.length < 2) { toast('多选题至少勾选 2 个正确答案', false); return null; }
      var maxLetter = 'ABCDEF'[q.options.length - 1];
      if (q.answer.some(function (a) { return a > maxLetter; })) { toast('勾选的答案超出已填选项范围', false); return null; }
    } else if (type === 'judge') {
      q.options = ['正确', '错误'];
      var sel = document.querySelector('input[name="qa-judge"]:checked');
      if (!sel) { toast('请选择判断题答案', false); return null; }
      q.answer = sel.value;
    } else {
      q.options = [];
      var v = document.getElementById('qa-fill').value.trim();
      if (!v) { toast('请填写填空题答案', false); return null; }
      var parts = v.split('|').map(function (s) { return s.trim(); }).filter(Boolean);
      q.answer = parts.length > 1 ? parts : v;
    }
    return q;
  }

  document.getElementById('btn-refresh-q').addEventListener('click', loadQuestions);
  document.getElementById('f-module').addEventListener('change', loadQuestions);
  document.getElementById('f-type').addEventListener('change', loadQuestions);
  document.getElementById('btn-add-q').addEventListener('click', function () { openQModal(null); });
  document.getElementById('qf-type').addEventListener('change', function () { renderQOptions(null); renderQAnswer(null); });
  document.getElementById('q-modal-cancel').addEventListener('click', function () { document.getElementById('q-modal').hidden = true; });
  document.getElementById('q-form').addEventListener('submit', function (e) {
    e.preventDefault();
    var q = collectQForm();
    if (!q) return;
    var req = editingId ? api('PUT', '/api/admin/questions/' + editingId, q) : api('POST', '/api/admin/questions', q);
    req.then(function () {
      toast(editingId ? '已保存修改' : '已新增试题');
      document.getElementById('q-modal').hidden = true;
      loadQuestions();
    }).catch(function (err) { toast(err.message, false); });
  });

  /* ================= 操作题库（含素材） ================= */
  function loadOperations() {
    var p = new URLSearchParams();
    var m = document.getElementById('fo-module').value;
    var kw = document.getElementById('fo-kw').value.trim();
    if (m) p.set('module', m);
    if (kw) p.set('q', kw);
    api('GET', '/api/admin/operations?' + p.toString()).then(function (data) {
      var tb = document.getElementById('o-tbody');
      tb.textContent = '';
      data.operations.forEach(function (op) {
        var tr = document.createElement('tr');
        tr.appendChild(td(op.id, 'td-dim mono'));
        tr.appendChild(td(moduleNames[op.module] || op.module));
        tr.appendChild(td(op.title));
        tr.appendChild(td(String((op.requirements || []).length) + ' 条', 'td-dim'));
        tr.appendChild(td(String(op.max_points), 'td-dim'));
        tr.appendChild(td(op.submit_type === 'screenshot' ? '截图' : '文件', 'td-dim'));
        var matTd = document.createElement('td');
        matTd.className = 'td-dim';
        matTd.textContent = op.attachment ? ('有：' + op.attachment.display_name) : '无';
        if (op.attachment) matTd.classList.add('material-ok');
        tr.appendChild(matTd);
        var act = document.createElement('td');
        act.className = 'td-actions';
        act.appendChild(linkBtn('编辑', function () { openOModal(op); }));
        act.appendChild(linkBtn('删除', function () {
          if (!window.confirm('确定删除实操题 ' + op.id + ' 吗？（其素材附件也会删除）')) return;
          api('DELETE', '/api/admin/operations/' + op.id).then(function () { toast('已删除'); loadOperations(); }).catch(function (e) { toast(e.message, false); });
        }, true));
        tr.appendChild(act);
        tb.appendChild(tr);
      });
      document.getElementById('o-total').textContent = '共 ' + data.total + ' 题';
    }).catch(function (e) { toast(e.message, false); });
  }

  function setMaterialUI(op) {
    currentMaterial = (op && op.attachment) || null;
    document.getElementById('of-material-name').textContent =
      currentMaterial ? (currentMaterial.display_name + '（' + Math.round(currentMaterial.size / 1024) + ' KB）') : '无素材';
    document.getElementById('of-material-delete').hidden = !currentMaterial;
    document.getElementById('of-material-file').value = '';
    document.getElementById('of-material-upload').disabled = true;
  }

  function openOModal(op) {
    editingOid = op ? op.id : null;
    document.getElementById('o-modal-title').textContent = op ? '编辑实操题 ' + op.id : '新增实操题';
    document.getElementById('of-module').value = op ? op.module : (document.getElementById('fo-module').value || 'word2010');
    document.getElementById('of-submit').value = op ? op.submit_type : 'file';
    document.getElementById('of-title').value = op ? op.title : '';
    document.getElementById('of-task').value = op ? op.task : '';
    document.getElementById('of-reqs').value = op ? (op.requirements || []).join('\n') : '';
    document.getElementById('of-points').value = op ? op.max_points : 10;
    setMaterialUI(op);
    document.getElementById('o-modal').hidden = false;
  }

  function collectOForm() {
    var op = {
      module: document.getElementById('of-module').value,
      submit_type: document.getElementById('of-submit').value,
      title: document.getElementById('of-title').value.trim(),
      task: document.getElementById('of-task').value.trim(),
      requirements: document.getElementById('of-reqs').value.split('\n').map(function (s) { return s.trim(); }).filter(Boolean),
      max_points: parseFloat(document.getElementById('of-points').value)
    };
    if (!op.title) { toast('标题不能为空', false); return null; }
    if (!op.task) { toast('任务要求不能为空', false); return null; }
    if (!op.requirements.length) { toast('评分要点至少一条，每行一条', false); return null; }
    if (!(op.max_points >= 1 && op.max_points <= 30)) { toast('参考分值须为 1~30', false); return null; }
    return op;
  }

  document.getElementById('of-material-file').addEventListener('change', function () {
    document.getElementById('of-material-upload').disabled = !(this.files && this.files[0]);
  });

  document.getElementById('of-material-upload').addEventListener('click', function () {
    if (!editingOid) { toast('请先保存题目，再上传素材', false); return; }
    var f = document.getElementById('of-material-file').files[0];
    if (!f) return;
    apiUpload('/api/admin/operations/' + editingOid + '/material', f).then(function (d) {
      toast('素材已上传');
      setMaterialUI({ attachment: d.attachment });
      loadOperations();
    }).catch(function (e) { toast(e.message, false); });
  });

  document.getElementById('of-material-delete').addEventListener('click', function () {
    if (!editingOid || !currentMaterial) return;
    if (!window.confirm('确定删除该素材附件吗？')) return;
    api('DELETE', '/api/admin/operations/' + editingOid + '/material').then(function () {
      toast('素材已删除'); setMaterialUI(null); loadOperations();
    }).catch(function (e) { toast(e.message, false); });
  });

  document.getElementById('btn-refresh-o').addEventListener('click', loadOperations);
  document.getElementById('fo-module').addEventListener('change', loadOperations);
  document.getElementById('btn-add-o').addEventListener('click', function () { openOModal(null); });
  document.getElementById('o-modal-cancel').addEventListener('click', function () { document.getElementById('o-modal').hidden = true; });
  document.getElementById('o-form').addEventListener('submit', function (e) {
    e.preventDefault();
    var op;
    try {
      op = collectOForm();
    } catch (err) {
      toast('表单读取失败：' + err.message, false);
      return;
    }
    if (!op) return;
    var isEdit = !!editingOid;
    var btn = document.querySelector('#o-form button[type="submit"]');
    var label = btn.textContent;
    btn.disabled = true;
    btn.textContent = '保存中…';
    var req = isEdit ? api('PUT', '/api/admin/operations/' + editingOid, op)
                     : api('POST', '/api/admin/operations', op);
    req.then(function (d) {
      if (isEdit) {
        document.getElementById('o-modal').hidden = true;
        toast('已保存修改：' + editingOid);
      } else {
        editingOid = d.id;
        document.getElementById('o-modal-title').textContent = '编辑实操题 ' + d.id;
        document.getElementById('of-material-name').textContent = '无素材（可直接上传）';
        toast('已新增实操题 ' + d.id + '，可继续上传素材，完成后点“关闭”');
      }
      loadOperations();
    }).catch(function (err) {
      toast(err.message, false);
    }).finally(function () {
      btn.disabled = false;
      btn.textContent = label;
    });
  });

  /* ================= 选题组卷（试卷库 + 逐题分值） ================= */
  var qMap = {};
  var opMap = {};
  var papersList = [];
  var curPaper = { id: null, name: "期末考试试卷", theory: {}, ops: {} };
  var currentSel = null;
  var paperDirty = false;
  var paperLoadedOnce = false;
  var pickQSet = new Set();
  var pickOpSet = new Set();

  function fy(v) { return String(Math.round(v * 10) / 10); }
  function sumScores(map) {
    var s = 0;
    Object.keys(map).forEach(function (k) { s += parseFloat(map[k]) || 0; });
    return Math.round(s * 10) / 10;
  }
  function theoryTotal() { return sumScores(curPaper.theory); }
  function opTotal() { return sumScores(curPaper.ops); }

  function updatePaperBar() {
    document.getElementById('paper-summary-text').textContent =
      '理论 ' + Object.keys(curPaper.theory).length + ' 题 / ' + fy(theoryTotal()) + ' 分 · 实操 ' +
      Object.keys(curPaper.ops).length + ' 题 / ' + fy(opTotal()) + ' 分 · 总分 ' +
      fy(theoryTotal() + opTotal()) + ' 分' + (paperDirty ? ' · 未保存的修改' : '');
  }

  function renderPaperSelect() {
    var sel = document.getElementById('paper-select');
    sel.textContent = '';
    var ph = document.createElement('option');
    ph.value = '';
    ph.textContent = '新建试卷…';
    sel.appendChild(ph);
    papersList.forEach(function (p) {
      var o = document.createElement('option');
      o.value = p.id;
      o.textContent = p.name + '（理论' + p.theory_count + '题/' + fy(p.theory_total) +
        '分 · 实操' + p.op_count + '题/' + fy(p.op_total) + '分 · 共' + fy(p.total) + '分）';
      sel.appendChild(o);
    });
    sel.value = curPaper.id || '';
  }

  function loadPapersData() {
    return api('GET', '/api/admin/papers').then(function (d) {
      papersList = d.papers || [];
      renderPaperSelect();
      return papersList;
    });
  }

  function loadPaper() {
    Promise.all([api('GET', '/api/admin/papers'),
                 api('GET', '/api/admin/questions'),
                 api('GET', '/api/admin/operations')]).then(function (arr) {
      papersList = arr[0].papers || [];
      qMap = {};
      arr[1].questions.forEach(function (q) { qMap[q.id] = q; });
      opMap = {};
      arr[2].operations.forEach(function (o) { opMap[o.id] = o; });
      paperLoadedOnce = true;
      if (papersList.length) {
        loadPaperById(papersList[0].id);
      } else {
        newPaperState();
      }
    }).catch(function (e) { toast(e.message, false); });
  }

  function loadPaperById(id) {
    api('GET', '/api/admin/papers/' + encodeURIComponent(id)).then(function (d) {
      var p = d.paper;
      var th = {}, op = {};
      (p.theory || []).forEach(function (e) { th[e.id] = e.score; });
      (p.operations || []).forEach(function (e) { op[e.id] = e.score; });
      curPaper = { id: p.id, name: p.name || '未命名试卷', theory: th, ops: op };
      paperDirty = false;
      currentSel = null;
      document.getElementById('paper-name').value = curPaper.name;
      renderPaperSelect();
      renderStructure();
      renderDetail();
      updatePaperBar();
    }).catch(function (e) { toast(e.message, false); });
  }

  function newPaperState() {
    curPaper = { id: null, name: '期末考试试卷', theory: {}, ops: {} };
    paperDirty = true;
    currentSel = null;
    document.getElementById('paper-name').value = curPaper.name;
    renderPaperSelect();
    renderStructure();
    renderDetail();
    updatePaperBar();
    document.getElementById('paper-name').focus();
  }

  function sectionBlock(title, items, scores, kind) {
    var sec = document.createElement('div');
    sec.className = 'structure-section';
    var head = document.createElement('div');
    head.className = 'section-head';
    var name = document.createElement('span');
    name.className = 'section-name';
    name.textContent = title;
    var subtotal = 0;
    items.forEach(function (it) { subtotal += parseFloat(scores[it.id]) || 0; });
    var meta = document.createElement('span');
    meta.className = 'section-meta';
    meta.textContent = '共 ' + items.length + ' 题，' + fy(subtotal) + ' 分';
    head.appendChild(name);
    head.appendChild(meta);
    sec.appendChild(head);
    items.forEach(function (it, i) {
      var btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'paper-item' + (currentSel && currentSel.kind === kind && currentSel.id === it.id ? ' active' : '');
      var no = document.createElement('span');
      no.className = 'pi-no';
      no.textContent = String(i + 1);
      var txt = document.createElement('span');
      txt.className = 'pi-text';
      txt.textContent = (kind === 'q' ? it.stem : it.title).replace(/\s+/g, ' ').slice(0, 24);
      var pts = document.createElement('span');
      pts.className = 'pi-pts';
      pts.textContent = fy(scores[it.id]) + '分';
      btn.appendChild(no);
      btn.appendChild(txt);
      btn.appendChild(pts);
      btn.addEventListener('click', function () {
        currentSel = { kind: kind, id: it.id };
        renderStructure();
        renderDetail();
      });
      sec.appendChild(btn);
    });
    return sec;
  }

  function renderStructure() {
    var side = document.getElementById('paper-structure');
    side.textContent = '';
    var any = false;
    TYPE_ORDER.forEach(function (t) {
      var items = Object.keys(curPaper.theory).map(function (id) { return qMap[id]; })
        .filter(function (q) { return q && q.type === t; })
        .sort(function (a, b) { return a.id < b.id ? -1 : 1; });
      if (!items.length) return;
      any = true;
      side.appendChild(sectionBlock(typeLabels[t] || t, items, curPaper.theory, 'q'));
    });
    var ops = Object.keys(curPaper.ops).map(function (id) { return opMap[id]; })
      .filter(Boolean).sort(function (a, b) { return a.id < b.id ? -1 : 1; });
    if (ops.length) {
      any = true;
      side.appendChild(sectionBlock('实操题', ops, curPaper.ops, 'op'));
    }
    if (!any) {
      var empty = document.createElement('div');
      empty.className = 'editor-empty-side';
      empty.innerHTML = '试卷为空<br>点击上方“选择题库题目”添加';
      side.appendChild(empty);
    }
  }

  function detailChip(text, cls) {
    var s = document.createElement('span');
    s.className = 'detail-chip' + (cls ? ' ' + cls : '');
    s.textContent = text;
    return s;
  }

  function renderDetail() {
    var box = document.getElementById('paper-detail');
    box.textContent = '';
    if (!currentSel) {
      var e = document.createElement('div');
      e.className = 'editor-empty';
      e.textContent = (Object.keys(curPaper.theory).length || Object.keys(curPaper.ops).length)
        ? '点击左侧题目查看详情并设置分值' : '试卷为空，点击“选择题库题目”开始组卷。';
      box.appendChild(e);
      return;
    }
    var kind = currentSel.kind;
    var item = kind === 'q' ? qMap[currentSel.id] : opMap[currentSel.id];
    var scoreMap = kind === 'q' ? curPaper.theory : curPaper.ops;
    if (!item || !(item.id in scoreMap)) {
      currentSel = null;
      renderDetail();
      return;
    }
    var curScore = parseFloat(scoreMap[item.id]) || 0;
    var head = document.createElement('div');
    head.className = 'detail-head';
    if (kind === 'q') {
      head.appendChild(detailChip(typeLabels[item.type] || item.type, 'chip-blue'));
      head.appendChild(detailChip('本题 ' + fy(curScore) + ' 分'));
      head.appendChild(detailChip('难度 ' + '★'.repeat(item.difficulty), 'chip-dim'));
    } else {
      head.appendChild(detailChip('实操题', 'chip-blue'));
      head.appendChild(detailChip('本题 ' + fy(curScore) + ' 分'));
      head.appendChild(detailChip('参考分 ' + item.max_points, 'chip-dim'));
    }
    head.appendChild(detailChip(moduleNames[item.module] || item.module, 'chip-dim'));
    box.appendChild(head);

    if (kind === 'q') {
      var stem = document.createElement('div');
      stem.className = 'detail-stem';
      stem.textContent = item.stem;
      box.appendChild(stem);
      if (item.options && item.options.length) {
        var correct = [];
        if (item.type === 'judge') correct = [item.answer === '正确' ? 'A' : 'B'];
        else if (Array.isArray(item.answer)) correct = item.answer;
        else correct = [item.answer];
        var opts = document.createElement('div');
        opts.className = 'detail-options';
        item.options.forEach(function (o, idx) {
          var letter = 'ABCDEF'[idx];
          var row = document.createElement('div');
          row.className = 'detail-option' + (correct.indexOf(letter) !== -1 ? ' is-correct' : '');
          var l = document.createElement('span');
          l.className = 'do-letter';
          l.textContent = letter;
          var t = document.createElement('span');
          t.className = 'do-text';
          t.textContent = o;
          row.appendChild(l);
          row.appendChild(t);
          if (correct.indexOf(letter) !== -1) {
            var m = document.createElement('span');
            m.className = 'do-mark';
            m.textContent = '正确答案';
            row.appendChild(m);
          }
          opts.appendChild(row);
        });
        box.appendChild(opts);
      }
      if (item.explanation) {
        var ex = document.createElement('div');
        ex.className = 'detail-explain';
        ex.textContent = '解析：' + item.explanation;
        box.appendChild(ex);
      }
    } else {
      var title = document.createElement('div');
      title.className = 'detail-stem';
      title.textContent = item.title;
      box.appendChild(title);
      if (item.task) {
        var task = document.createElement('pre');
        task.className = 'detail-task';
        task.textContent = item.task;
        box.appendChild(task);
      }
      if (item.requirements && item.requirements.length) {
        var rq = document.createElement('div');
        rq.className = 'detail-reqs';
        var h = document.createElement('b');
        h.textContent = '评分要点';
        rq.appendChild(h);
        var ul = document.createElement('ul');
        item.requirements.forEach(function (r) {
          var li = document.createElement('li');
          li.textContent = r;
          ul.appendChild(li);
        });
        rq.appendChild(ul);
        box.appendChild(rq);
      }
      var mat = document.createElement('div');
      mat.className = 'detail-material' + (item.attachment ? ' has' : '');
      mat.textContent = item.attachment ? ('素材附件：' + item.attachment.display_name) : '未上传素材附件';
      box.appendChild(mat);
    }

    var scoreRow = document.createElement('div');
    scoreRow.className = 'detail-score';
    var sl = document.createElement('span');
    sl.textContent = '本题分值';
    var si = document.createElement('input');
    si.className = 'inp inp-score';
    si.type = 'number';
    si.min = '0.5';
    si.max = '100';
    si.step = '0.5';
    si.value = fy(curScore);
    si.addEventListener('change', function () {
      var v = parseFloat(si.value);
      if (!(v >= 0.5 && v <= 100)) {
        toast('分值须在 0.5~100 之间', false);
        si.value = fy(curScore);
        return;
      }
      v = Math.round(v * 10) / 10;
      scoreMap[item.id] = v;
      paperDirty = true;
      si.value = fy(v);
      renderStructure();
      updatePaperBar();
    });
    var su = document.createElement('span');
    su.textContent = '分（0.5~100，可单独设置）';
    scoreRow.appendChild(sl);
    scoreRow.appendChild(si);
    scoreRow.appendChild(su);
    box.appendChild(scoreRow);

    var actions = document.createElement('div');
    actions.className = 'detail-actions';
    var edit = document.createElement('button');
    edit.type = 'button';
    edit.className = 'btn btn-ghost btn-sm';
    edit.textContent = '编辑本题';
    edit.addEventListener('click', function () {
      if (kind === 'q') openQModal(item); else openOModal(item);
    });
    var rm = document.createElement('button');
    rm.type = 'button';
    rm.className = 'btn btn-ghost btn-sm danger-text';
    rm.textContent = '从试卷移除';
    rm.addEventListener('click', function () {
      delete scoreMap[item.id];
      currentSel = null;
      paperDirty = true;
      renderStructure();
      renderDetail();
      updatePaperBar();
    });
    actions.appendChild(edit);
    actions.appendChild(rm);
    box.appendChild(actions);
  }

  /* ---- 选题弹窗 ---- */
  function openPickQ() {
    pickQSet = new Set();
    document.getElementById('pick-q-modal').hidden = false;
    loadPickQ();
  }

  function loadPickQ() {
    var p = new URLSearchParams();
    var m = document.getElementById('pk-module').value;
    var t = document.getElementById('pk-type').value;
    var kw = document.getElementById('pk-kw').value.trim();
    if (m) p.set('module', m);
    if (t) p.set('type', t);
    if (kw) p.set('q', kw);
    api('GET', '/api/admin/questions?' + p.toString()).then(function (data) {
      var tb = document.getElementById('pk-tbody');
      tb.textContent = '';
      data.questions.forEach(function (q) {
        var tr = document.createElement('tr');
        var checkTd = document.createElement('td');
        checkTd.className = 'col-check';
        var cb = document.createElement('input');
        cb.type = 'checkbox';
        var added = q.id in curPaper.theory;
        cb.checked = added || pickQSet.has(q.id);
        cb.disabled = added;
        if (added) tr.className = 'row-added';
        cb.addEventListener('change', function () {
          if (cb.checked) pickQSet.add(q.id); else pickQSet.delete(q.id);
          updatePickCount('q');
        });
        checkTd.appendChild(cb);
        tr.appendChild(checkTd);
        tr.appendChild(td(q.id, 'td-dim mono'));
        tr.appendChild(td(moduleNames[q.module] || q.module));
        tr.appendChild(td(typeLabels[q.type] || q.type));
        var stemTd = document.createElement('td');
        var s = document.createElement('span');
        s.className = 'stem-clip';
        s.textContent = q.stem;
        s.title = q.stem;
        stemTd.appendChild(s);
        tr.appendChild(stemTd);
        tb.appendChild(tr);
      });
      document.getElementById('pk-check-all').checked = false;
      updatePickCount('q');
    }).catch(function (e) { toast(e.message, false); });
  }

  function openPickOp() {
    pickOpSet = new Set();
    document.getElementById('pick-op-modal').hidden = false;
    loadPickOp();
  }

  function loadPickOp() {
    var p = new URLSearchParams();
    var m = document.getElementById('po-module').value;
    var kw = document.getElementById('po-kw').value.trim();
    if (m) p.set('module', m);
    if (kw) p.set('q', kw);
    api('GET', '/api/admin/operations?' + p.toString()).then(function (data) {
      var tb = document.getElementById('po-tbody');
      tb.textContent = '';
      data.operations.forEach(function (op) {
        var tr = document.createElement('tr');
        var checkTd = document.createElement('td');
        checkTd.className = 'col-check';
        var cb = document.createElement('input');
        cb.type = 'checkbox';
        var added = op.id in curPaper.ops;
        cb.checked = added || pickOpSet.has(op.id);
        cb.disabled = added;
        if (added) tr.className = 'row-added';
        cb.addEventListener('change', function () {
          if (cb.checked) pickOpSet.add(op.id); else pickOpSet.delete(op.id);
          updatePickCount('op');
        });
        checkTd.appendChild(cb);
        tr.appendChild(checkTd);
        tr.appendChild(td(op.id, 'td-dim mono'));
        tr.appendChild(td(moduleNames[op.module] || op.module));
        tr.appendChild(td(op.title));
        tr.appendChild(td(String(op.max_points), 'td-dim'));
        tr.appendChild(td(op.attachment ? '有' : '无', 'td-dim'));
        tb.appendChild(tr);
      });
      document.getElementById('po-check-all').checked = false;
      updatePickCount('op');
    }).catch(function (e) { toast(e.message, false); });
  }

  function updatePickCount(kind) {
    if (kind === 'q') {
      document.getElementById('pk-count').textContent =
        '已选 ' + pickQSet.size + ' 题（已在试卷中的不可重复添加）';
    } else {
      document.getElementById('po-count').textContent =
        '已选 ' + pickOpSet.size + ' 题（已在试卷中的不可重复添加）';
    }
  }

  function collectPaperBody() {
    var th = [], op = [];
    Object.keys(curPaper.theory).forEach(function (id) {
      th.push({ id: id, score: parseFloat(curPaper.theory[id]) });
    });
    Object.keys(curPaper.ops).forEach(function (id) {
      op.push({ id: id, score: parseFloat(curPaper.ops[id]) });
    });
    return {
      id: curPaper.id,
      name: document.getElementById('paper-name').value.trim(),
      theory: th,
      operations: op
    };
  }

  function savePaper(silent) {
    return api('POST', '/api/admin/papers', collectPaperBody()).then(function (d) {
      curPaper.id = d.paper.id;
      curPaper.name = d.paper.name;
      paperDirty = false;
      document.getElementById('paper-name').value = curPaper.name;
      return loadPapersData().then(function () {
        renderPaperSelect();
        updatePaperBar();
        if (!silent) {
          toast('试卷已保存：理论 ' + d.summary.theory_count + ' 题 / ' + fy(d.summary.theory_total) +
            ' 分，实操 ' + d.summary.op_count + ' 题 / ' + fy(d.summary.op_total) +
            ' 分，总分 ' + fy(d.summary.total) + ' 分');
        }
        return d;
      });
    });
  }

  document.getElementById('paper-name').addEventListener('input', function () {
    curPaper.name = this.value;
    paperDirty = true;
    updatePaperBar();
  });

  document.getElementById('paper-select').addEventListener('change', function () {
    if (this.value) {
      loadPaperById(this.value);
    } else {
      newPaperState();
    }
  });

  document.getElementById('btn-new-paper').addEventListener('click', function () {
    if (paperDirty && !window.confirm('当前试卷有未保存的修改，确定新建空白试卷吗？')) return;
    newPaperState();
  });

  document.getElementById('btn-delete-paper').addEventListener('click', function () {
    if (!curPaper.id) { newPaperState(); return; }
    if (!window.confirm('确定删除试卷「' + curPaper.name + '」吗？')) return;
    api('DELETE', '/api/admin/papers/' + encodeURIComponent(curPaper.id)).then(function () {
      toast('试卷已删除');
      return loadPapersData().then(function (list) {
        if (list.length) loadPaperById(list[0].id); else newPaperState();
      });
    }).catch(function (e) { toast(e.message, false); });
  });

  document.getElementById('btn-pick-q').addEventListener('click', openPickQ);
  document.getElementById('btn-pick-op').addEventListener('click', openPickOp);

  document.getElementById('pk-cancel').addEventListener('click', function () {
    document.getElementById('pick-q-modal').hidden = true;
  });
  document.getElementById('po-cancel').addEventListener('click', function () {
    document.getElementById('pick-op-modal').hidden = true;
  });

  document.getElementById('pk-add').addEventListener('click', function () {
    if (!pickQSet.size) { toast('请先勾选题目', false); return; }
    pickQSet.forEach(function (id) { if (!(id in curPaper.theory)) curPaper.theory[id] = 2; });
    paperDirty = true;
    document.getElementById('pick-q-modal').hidden = true;
    renderStructure();
    updatePaperBar();
    toast('已加入 ' + pickQSet.size + ' 道理论题（默认每题 2 分，可在右侧修改）');
  });

  document.getElementById('po-add').addEventListener('click', function () {
    if (!pickOpSet.size) { toast('请先勾选题目', false); return; }
    pickOpSet.forEach(function (id) {
      if (!(id in curPaper.ops)) {
        curPaper.ops[id] = parseFloat((opMap[id] || {}).max_points) || 10;
      }
    });
    paperDirty = true;
    document.getElementById('pick-op-modal').hidden = true;
    renderStructure();
    updatePaperBar();
    toast('已加入 ' + pickOpSet.size + ' 道实操题（默认按参考分，可在右侧修改）');
  });

  document.getElementById('pk-check-all').addEventListener('change', function () {
    var checked = this.checked;
    document.querySelectorAll('#pk-tbody input[type=checkbox]').forEach(function (cb) {
      if (cb.disabled) return;
      cb.checked = checked;
      var id = cb.closest('tr').children[1].textContent;
      if (checked) pickQSet.add(id); else pickQSet.delete(id);
    });
    updatePickCount('q');
  });

  document.getElementById('po-check-all').addEventListener('change', function () {
    var checked = this.checked;
    document.querySelectorAll('#po-tbody input[type=checkbox]').forEach(function (cb) {
      if (cb.disabled) return;
      cb.checked = checked;
      var id = cb.closest('tr').children[1].textContent;
      if (checked) pickOpSet.add(id); else pickOpSet.delete(id);
    });
    updatePickCount('op');
  });

  document.getElementById('pk-module').addEventListener('change', loadPickQ);
  document.getElementById('pk-type').addEventListener('change', loadPickQ);
  document.getElementById('pk-kw').addEventListener('input', function () {
    clearTimeout(window._pkTimer);
    window._pkTimer = setTimeout(loadPickQ, 300);
  });
  document.getElementById('po-module').addEventListener('change', loadPickOp);
  document.getElementById('po-kw').addEventListener('input', function () {
    clearTimeout(window._poTimer);
    window._poTimer = setTimeout(loadPickOp, 300);
  });

  document.getElementById('btn-save-paper').addEventListener('click', function () {
    savePaper(false).catch(function (e) { toast(e.message, false); });
  });

  document.getElementById('btn-preview-paper').addEventListener('click', function () {
    var openIt = function () { window.open('/admin/paper/preview?id=' + encodeURIComponent(curPaper.id), '_blank'); };
    if (!curPaper.id || paperDirty) {
      savePaper(true).then(function () { toast('已自动保存，正在打开预览'); openIt(); })
        .catch(function (e) { toast(e.message, false); });
    } else {
      openIt();
    }
  });

  /* ================= 考试发布 ================= */
  function fillSettings() {
    document.getElementById('set-duration').value = settings.exam.duration_minutes;
    document.getElementById('set-pass').value = settings.exam.pass_score;
    // 口令不再回传明文（后台可能被投屏），只提示是否已设置，留空表示不修改
    var sp = document.getElementById('set-switch-pwd');
    sp.value = '';
    sp.placeholder = settings.exam.switch_password_set ? '已设置，留空则不修改' : '未设置（默认 147147）';
  }

  var aiModelOptions = [];

  function fillModelSelect(select, options, current, emptyLabel) {
    select.textContent = '';
    var empty = document.createElement('option');
    empty.value = '';
    empty.textContent = emptyLabel;
    select.appendChild(empty);
    var seen = {};
    options.forEach(function (m) {
      if (seen[m]) return;
      seen[m] = true;
      var o = document.createElement('option');
      o.value = m;
      o.textContent = m;
      select.appendChild(o);
    });
    if (current && !seen[current]) {
      var cur = document.createElement('option');
      cur.value = current;
      cur.textContent = current + '（当前已保存）';
      select.appendChild(cur);
    }
    select.value = current || '';
  }

  function fillAiSettings() {
    var ai = settings.ai || {};
    var enabled = document.getElementById('ai-enabled');
    if (!enabled) return;
    enabled.checked = !!ai.enabled;
    document.getElementById('ai-base-url').value = ai.base_url || '';
    document.getElementById('ai-timeout').value = ai.timeout || 90;
    var keyInput = document.getElementById('ai-api-key');
    keyInput.value = '';
    keyInput.placeholder = ai.api_key_set ? '已设置，留空则不修改' : '未设置，填写 API Key';
    fillModelSelect(document.getElementById('ai-model'), aiModelOptions, ai.model || '',
      '请先点击“拉取模型”选择模型');
    fillModelSelect(document.getElementById('ai-vision-model'), aiModelOptions, ai.vision_model || '',
      '（留空：使用上面的模型）');
    document.getElementById('ai-models-hint').textContent =
      aiModelOptions.length ? ('已获取 ' + aiModelOptions.length + ' 个模型，可在下拉框中选择') : '';
  }
  fillAiSettings();

  function publishPaper(p) {
    var className = document.getElementById('publish-class').value;
    var scope = className ? '班级：' + className : '全部班级';
    if (!window.confirm('发布试卷「' + p.name + '」？\n范围：' + scope +
        '\n\n发布后符合范围的学生即可凭准考证号进入考试。')) return;
    api('POST', '/api/admin/exam/publish', { paper_id: p.id, class_name: className }).then(function (d) {
      toast('考试已发布：「' + p.name + '」（' + scope + '，理论 ' +
        d.counts.theory + ' 题、实操 ' + d.counts.operations + ' 题）');
      loadExamState();
    }).catch(function (e) { toast(e.message, false); });
  }

  function renderPaperLibrary(d) {
    var box = document.getElementById('paper-lib-list');
    box.textContent = '';
    if (!d.papers.length) {
      var hint = document.createElement('div');
      hint.className = 'td-dim';
      hint.style.padding = '10px 4px';
      hint.textContent = '暂无已保存的试卷，请先到“选题组卷”中组卷并保存。';
      box.appendChild(hint);
      return;
    }
    var running = d.state.status === 'running';
    d.papers.forEach(function (p) {
      var row = document.createElement('div');
      var isCurrent = running && d.current_paper && d.current_paper.id === p.id;
      row.className = 'paper-lib-row' + (isCurrent ? ' active' : '');
      var main = document.createElement('div');
      main.className = 'paper-lib-main';
      var name = document.createElement('div');
      name.className = 'paper-lib-name';
      name.textContent = p.name;
      var meta = document.createElement('div');
      meta.className = 'paper-lib-meta';
      meta.textContent = '理论 ' + p.theory_count + ' 题 / ' + fy(p.theory_total) + ' 分 · 实操 ' +
        p.op_count + ' 题 / ' + fy(p.op_total) + ' 分 · 总分 ' + fy(p.total) +
        ' 分 · 更新于 ' + (p.updated_at || '—');
      main.appendChild(name);
      main.appendChild(meta);
      row.appendChild(main);
      if (isCurrent) {
        var tag = document.createElement('span');
        tag.className = 'paper-lib-tag';
        tag.textContent = '本场考试使用中';
        row.appendChild(tag);
      }
      var acts = document.createElement('div');
      acts.className = 'paper-lib-actions';
      var pv = document.createElement('a');
      pv.className = 'btn btn-ghost btn-sm';
      pv.href = '/admin/paper/preview?id=' + encodeURIComponent(p.id);
      pv.target = '_blank';
      pv.rel = 'noopener';
      pv.textContent = '预览';
      var pub = document.createElement('button');
      pub.type = 'button';
      pub.className = 'btn btn-green btn-sm';
      pub.textContent = '发布此试卷';
      pub.disabled = running;
      if (running) pub.title = '考试进行中，请先收卷';
      pub.addEventListener('click', function () { publishPaper(p); });
      acts.appendChild(pv);
      acts.appendChild(pub);
      row.appendChild(acts);
      box.appendChild(row);
    });
  }

  function loadExamState() {
    Promise.all([api('GET', '/api/admin/exam/state'), api('GET', '/api/admin/papers')])
      .then(function (arr) {
        var d = arr[0];
        d.papers = arr[1].papers || [];
        var st = d.state;
        var classSelect = document.getElementById('publish-class');
        var selectedClass = st.status === 'running' ? (st.class_name || '') : classSelect.value;
        classSelect.textContent = '';
        var allClasses = document.createElement('option');
        allClasses.value = '';
        allClasses.textContent = '全部班级';
        classSelect.appendChild(allClasses);
        (d.classes || []).forEach(function (name) {
          var option = document.createElement('option');
          option.value = name;
          option.textContent = name;
          classSelect.appendChild(option);
        });
        classSelect.value = selectedClass;
        classSelect.disabled = st.status === 'running';
        var badge = document.getElementById('publish-badge');
        badge.className = 'publish-badge status-' + st.status;
        badge.textContent = d.status_label;
        var stats = d.stats;
        document.getElementById('publish-stats').innerHTML =
          '<span>学生 <b>' + stats.students + '</b> 人</span>' +
          '<span>班级 <b>' + stats.classes + '</b> 个</span>' +
          '<span>本场已交卷 <b>' + stats.submitted + '</b> 份</span>' +
          '<span>考试中（未交卷）<b>' + stats.open_papers + '</b> 人</span>' +
          '<span>本场待批改 <b>' + stats.pending_grade + '</b> 份</span>';
        renderPaperLibrary(d);
        var closeBtn = document.getElementById('btn-close-exam');
        var note = document.getElementById('publish-note');
        if (st.status === 'running') {
          closeBtn.hidden = false;
          note.textContent = '考试进行中（发布于 ' + (st.published_at || '') + '，试卷「' +
            ((d.current_paper || {}).name || '—') + '」，范围：' +
            (st.class_name || '全部班级') + '）。收卷后所有未交卷学生将按当前作答自动交卷，' +
            '且学生不能查看试卷、答案与成绩。';
        } else {
          closeBtn.hidden = true;
          note.textContent = st.status === 'closed'
            ? '上次收卷时间：' + (st.closed_at || '') + '。已提交的成绩保留；可在上方试卷库选择试卷再次发布。'
            : '请在上方试卷库中选择一份已保存的试卷，点击“发布此试卷”开考。';
        }
        settings = { exam: d.settings, ai: settings.ai || {} };
        fillSettings();
      }).catch(function (e) { toast(e.message, false); });
  }

  document.getElementById('btn-close-exam').addEventListener('click', function () {
    if (!window.confirm('确定收卷并结束考试吗？\n\n收卷后：\n· 所有未交卷学生将按当前作答自动交卷（未作答按 0 分）\n· 学生不能查看试卷、答案与成绩\n\n此操作不可撤销。')) return;
    api('POST', '/api/admin/exam/close').then(function (d) {
      toast('已收卷，自动交卷 ' + d.auto_submitted + ' 人');
      loadExamState();
    }).catch(function (e) { toast(e.message, false); });
  });

  document.getElementById('btn-save-settings').addEventListener('click', function () {
    var switchPwd = document.getElementById('set-switch-pwd').value.trim();
    if (switchPwd && switchPwd.length < 4) { toast('换号确认口令至少 4 位', false); return; }
    var payload = {
      duration_minutes: parseInt(document.getElementById('set-duration').value, 10),
      pass_score: parseInt(document.getElementById('set-pass').value, 10)
    };
    if (switchPwd) { payload.switch_password = switchPwd; }
    api('POST', '/api/admin/config', payload).then(function () {
      toast(switchPwd ? '考试设置与换号口令已保存' : '考试设置已保存（换号口令未改动）');
      settings.exam.duration_minutes = payload.duration_minutes;
      settings.exam.pass_score = payload.pass_score;
      if (switchPwd) { settings.exam.switch_password_set = true; }
      fillSettings();
    }).catch(function (e) { toast(e.message, false); });
  });

  document.getElementById('btn-save-pwd').addEventListener('click', function () {
    var cur = document.getElementById('set-cur-pwd').value;
    var p1 = document.getElementById('set-new-pwd').value;
    var p2 = document.getElementById('set-new-pwd2').value;
    if (!p1) { toast('新密码不能为空', false); return; }
    if (p1 !== p2) { toast('两次输入的新密码不一致', false); return; }
    api('POST', '/api/admin/config', { current_password: cur, new_password: p1 }).then(function () {
      toast('密码已修改');
      document.getElementById('set-cur-pwd').value = '';
      document.getElementById('set-new-pwd').value = '';
      document.getElementById('set-new-pwd2').value = '';
    }).catch(function (e) { toast(e.message, false); });
  });

  document.getElementById('btn-fetch-models').addEventListener('click', function () {
    var baseUrl = document.getElementById('ai-base-url').value.trim();
    var key = document.getElementById('ai-api-key').value.trim();
    if (!baseUrl) { toast('请先填写 API 地址（Base URL）', false); return; }
    var btn = this;
    var modelSel = document.getElementById('ai-model');
    var visionSel = document.getElementById('ai-vision-model');
    var curModel = modelSel.value || (settings.ai || {}).model || '';
    var curVision = visionSel.value || (settings.ai || {}).vision_model || '';
    btn.disabled = true;
    btn.textContent = '拉取中…';
    api('POST', '/api/admin/ai/models', { base_url: baseUrl, api_key: key }).then(function (d) {
      aiModelOptions = d.models || [];
      var keepModel = aiModelOptions.indexOf(curModel) !== -1 ? curModel : '';
      var keepVision = aiModelOptions.indexOf(curVision) !== -1 ? curVision : '';
      fillModelSelect(modelSel, aiModelOptions, keepModel, '请选择模型');
      fillModelSelect(visionSel, aiModelOptions, keepVision, '（留空：使用上面的模型）');
      document.getElementById('ai-models-hint').textContent =
        '已获取 ' + aiModelOptions.length + ' 个模型，可在下拉框中选择';
      toast('已拉取 ' + aiModelOptions.length + ' 个模型，请选择后保存');
    }).catch(function (e) {
      toast(e.message, false);
    }).finally(function () {
      btn.disabled = false;
      btn.textContent = '拉取模型';
    });
  });

  document.getElementById('btn-save-ai').addEventListener('click', function () {
    var enabled = document.getElementById('ai-enabled').checked;
    var payload = {
      enabled: enabled,
      base_url: document.getElementById('ai-base-url').value.trim(),
      model: document.getElementById('ai-model').value.trim(),
      vision_model: document.getElementById('ai-vision-model').value.trim(),
      timeout: parseInt(document.getElementById('ai-timeout').value, 10) || 90
    };
    if (enabled && !payload.base_url) { toast('启用 AI 前请填写 API 地址', false); return; }
    if (enabled && !payload.model) { toast('启用 AI 前请先拉取并选择模型', false); return; }
    var key = document.getElementById('ai-api-key').value.trim();
    if (key) { payload.api_key = key; }
    api('POST', '/api/admin/ai/config', payload).then(function (d) {
      toast('AI 设置已保存');
      settings.ai = d.ai;
      fillAiSettings();
    }).catch(function (e) { toast(e.message, false); });
  });

  /* ================= 实时监考 ================= */
  var liveTimer = null;
  var liveData = null;
  var liveRefreshedAt = '';

  var LIVE_STATUS = {
    examining: ['考试中', 'live-ok'],
    submitted: ['已交卷', 'live-dim'],
    pending: ['未登录', 'live-dim'],
    absent: ['缺考', 'live-bad'],
    overtime: ['超时未交', 'live-bad']
  };

  function mmss(sec) {
    if (sec === null || sec === undefined) { return '—'; }
    var neg = sec < 0;
    sec = Math.abs(sec);
    var m = Math.floor(sec / 60);
    var s = sec % 60;
    var t = (m < 10 ? '0' : '') + m + ':' + (s < 10 ? '0' : '') + s;
    return neg ? '超 ' + t : t;
  }

  function silentText(sec) {
    if (sec === null || sec === undefined) { return '—'; }
    if (sec < 60) { return sec + ' 秒'; }
    return Math.floor(sec / 60) + ' 分钟';
  }

  function renderLiveStats(d) {
    var s = d.stats;
    var box = document.getElementById('live-stats');
    box.textContent = '';
    var items = [
      ['应考', s.students, ''],
      ['考试中', s.examining, ''],
      ['已交卷', s.submitted, 'ok'],
      ['在线', s.online, 'ok'],
      ['未登录', s.pending, 'dim'],
      ['缺考', s.absent, 'dim']
    ];
    items.forEach(function (it) {
      var card = document.createElement('div');
      card.className = 'live-stat' + (it[2] ? ' ' + it[2] : '');
      var lb = document.createElement('span');
      lb.className = 'live-stat-label';
      lb.textContent = it[0];
      var num = document.createElement('span');
      num.className = 'live-stat-num';
      num.textContent = String(it[1]);
      card.appendChild(lb);
      card.appendChild(num);
      box.appendChild(card);
    });
  }

  function renderLiveAlert(d) {
    var box = document.getElementById('live-alert');
    var msgs = [];
    if (d.stats.silent > 0) {
      msgs.push(d.stats.silent + ' 名考生超过 ' + Math.round(d.silent_warn_seconds / 60) + ' 分钟没有心跳（可能已关闭页面或断网）');
    }
    if (d.stats.same_ip > 0) {
      msgs.push(d.stats.same_ip + ' 台机器上出现过多个准考证号（注意换号替考）');
    }
    if (d.stats.switch_events > 0) {
      msgs.push('本场已有 ' + d.stats.switch_events + ' 次换号放行，见页面底部流水');
    }
    if (d.stats.overtime > 0) {
      msgs.push(d.stats.overtime + ' 人已超时仍未交卷');
    }
    box.textContent = '';
    if (!msgs.length) { box.hidden = true; return; }
    box.hidden = false;
    msgs.forEach(function (m) {
      var line = document.createElement('div');
      line.textContent = '· ' + m;
      box.appendChild(line);
    });
  }

  function forceSubmit(row) {
    if (!row.paper_id) { return; }
    if (!window.confirm('强制交卷：' + row.name + '（' + row.student_id + '）\n\n将按服务端已保存的答案判分，之后该学号不能再进入考试。确定吗？')) return;
    api('POST', '/api/admin/live/' + row.paper_id + '/submit').then(function () {
      toast('已为 ' + row.name + ' 强制交卷');
      loadLive();
    }).catch(function (e) { toast(e.message, false); });
  }

  function unlockMachine(row) {
    var target = row.ip;
    if (!target) { return; }
    if (!window.confirm('解除本机登记：' + target + '\n\n解除后这台机器不再绑定任何考生，换人登录无需口令。确定吗？')) return;
    api('POST', '/api/admin/live/unlock', { ip: target }).then(function (d) {
      toast(d.removed ? '已解除 ' + target + ' 的本机登记' : '该机器没有登记记录');
      loadLive();
    }).catch(function (e) { toast(e.message, false); });
  }

  function renderLiveRows(d) {
    var tb = document.getElementById('live-tbody');
    tb.textContent = '';
    var online = d.online_seconds || 45;
    d.rows.forEach(function (r) {
      var tr = document.createElement('tr');
      tr.className = 'live-row-' + r.status;
      tr.appendChild(td(r.student_id, 'mono'));
      tr.appendChild(td(r.name));
      tr.appendChild(td(r.class_name, 'td-dim'));

      var stTd = document.createElement('td');
      var pill = document.createElement('span');
      var meta = LIVE_STATUS[r.status] || ['未知', 'live-dim'];
      pill.className = 'live-pill ' + meta[1];
      pill.textContent = meta[0];
      stTd.appendChild(pill);
      tr.appendChild(stTd);

      var ipTd = document.createElement('td');
      ipTd.className = 'mono';
      ipTd.textContent = r.ip || '—';
      if (r.same_ip && r.same_ip.length) {
        var flag = document.createElement('span');
        flag.className = 'live-flag warn';
        flag.textContent = ' 共用';
        flag.title = '同一 IP 上还有：' + r.same_ip.join('、');
        ipTd.appendChild(flag);
      }
      if (r.multi_ip) {
        var flag2 = document.createElement('span');
        flag2.className = 'live-flag warn';
        flag2.textContent = ' 多机';
        flag2.title = '该学号出现在 ' + r.ips.join('、');
        ipTd.appendChild(flag2);
      }
      if (r.ip_switched) {
        var flag3 = document.createElement('span');
        flag3.className = 'live-flag bad';
        flag3.textContent = ' 换过号';
        ipTd.appendChild(flag3);
      }
      tr.appendChild(ipTd);

      tr.appendChild(td(r.total_q ? (r.answered + ' / ' + r.total_q) : '—', r.total_q && r.answered >= r.total_q ? 'live-ok-text' : ''));
      tr.appendChild(td(r.ops_total ? (r.ops_done + ' / ' + r.ops_total) : '—', 'td-dim'));
      tr.appendChild(td(r.status === 'submitted' ? '用时 ' + Math.round((r.duration_used || 0) / 60) + ' 分' : mmss(r.remaining), ''));

      var silTd = document.createElement('td');
      if (r.status === 'submitted') {
        silTd.textContent = '—';
        silTd.className = 'td-dim';
      } else {
        silTd.textContent = silentText(r.silent);
        if (r.silent !== null && r.silent > d.silent_warn_seconds) { silTd.className = 'live-bad-text'; }
        else if (r.silent !== null && r.silent <= online) { silTd.className = 'live-ok-text'; }
      }
      tr.appendChild(silTd);

      var reloadTd = document.createElement('td');
      reloadTd.className = 'td-dim';
      reloadTd.textContent = r.reloads ? (r.reloads + ' 次') : '—';
      if (r.reloads) { reloadTd.title = '刷新 ' + r.reloads + ' 次，离开页面 ' + r.leaves + ' 次'; }
      tr.appendChild(reloadTd);

      var act = document.createElement('td');
      act.className = 'td-actions';
      if (r.status === 'examining' || r.status === 'overtime') {
        act.appendChild(linkBtn('强制交卷', function () { forceSubmit(r); }, true));
      }
      if (r.status === 'submitted' && r.record_id) {
        act.appendChild(linkBtn('查看', function () { window.open('/review/' + r.record_id, '_blank'); }));
      }
      if (r.ip) {
        act.appendChild(linkBtn('解锁本机', function () { unlockMachine(r); }));
      }
      tr.appendChild(act);
      tb.appendChild(tr);
    });
    document.getElementById('live-total').textContent =
      '共 ' + d.rows.length + ' 人 · 平均用时 ' + d.stats.avg_used + ' 分钟 · 上次刷新 ' + liveRefreshedAt;
  }

  function renderLiveSwitch(events) {
    var tb = document.getElementById('live-switch-tbody');
    tb.textContent = '';
    if (!events.length) {
      var tr = document.createElement('tr');
      var cell = document.createElement('td');
      cell.colSpan = 5;
      cell.className = 'td-dim';
      cell.textContent = '本场暂无换号记录';
      tr.appendChild(cell);
      tb.appendChild(tr);
      return;
    }
    events.forEach(function (e) {
      var tr = document.createElement('tr');
      tr.appendChild(td(e.at || '', 'td-dim'));
      tr.appendChild(td(e.ip || '', 'mono'));
      tr.appendChild(td((e.from_name || '—') + '（' + (e.from_id || '') + '）'));
      tr.appendChild(td((e.to_name || '') + '（' + (e.to_id || '') + '）'));
      tr.appendChild(td(e.from_submitted ? '已交卷' : '未交卷', e.from_submitted ? 'live-bad-text' : 'td-dim'));
      tb.appendChild(tr);
    });
  }

  function renderLive(d) {
    document.getElementById('live-title').textContent = '实时监考 · ' + (d.title || '未发布考试');
    var sub = '';
    var scope = d.class_name || '全部班级';
    if (d.status === 'running') sub = '场次 ' + (d.session_id || '') + ' · ' +
      scope + ' · 发布于 ' + (d.published_at || '');
    else if (d.status === 'closed') sub = '场次 ' + (d.session_id || '') + ' · ' + scope +
      ' · 已收卷（' + (d.closed_at || '') + '），本页为收卷时状态';
    else sub = '考试未发布，以下为最近名单状态';
    document.getElementById('live-sub').textContent = sub;
    renderLiveStats(d);
    renderLiveAlert(d);
    renderLiveRows(d);
    renderLiveSwitch(d.switch_events || []);
  }

  function loadLive() {
    return api('GET', '/api/admin/live').then(function (d) {
      liveData = d;
      liveRefreshedAt = new Date().toTimeString().slice(0, 8);
      renderLive(d);
    }).catch(function (e) { toast(e.message, false); });
  }

  function startLiveTimer() {
    stopLiveTimer();
    liveTimer = setInterval(function () {
      if (document.visibilityState === 'hidden') { return; }
      if (!document.getElementById('live-auto').checked) { return; }
      loadLive();
    }, 10000);
  }

  function stopLiveTimer() {
    if (liveTimer) { clearInterval(liveTimer); liveTimer = null; }
  }

  document.getElementById('btn-refresh-live').addEventListener('click', function () { loadLive(); });

  document.getElementById('live-auto').addEventListener('change', function () {
    if (document.getElementById('live-auto').checked) { startLiveTimer(); loadLive(); } else { stopLiveTimer(); }
  });

  document.getElementById('btn-live-csv').addEventListener('click', function () {
    if (!liveData) { toast('还没有加载到监考数据', false); return; }
    var head = ['学号', '姓名', '班级', '状态', 'IP', '答题数', '总题数', '实操已传', '实操总数',
                '开考', '剩余(秒)', '静默(秒)', '刷新次数', '交卷时间', '用时(分)', '超时', '强制收卷'];
    var lines = [head.join(',')];
    liveData.rows.forEach(function (r) {
      var st = (LIVE_STATUS[r.status] || ['未知'])[0];
      lines.push([r.student_id, r.name, r.class_name, st, r.ip, r.answered, r.total_q,
                  r.ops_done, r.ops_total, r.started_at,
                  r.remaining === null ? '' : r.remaining,
                  r.silent === null ? '' : r.silent, r.reloads, r.submitted_at,
                  r.duration_used === null ? '' : Math.round(r.duration_used / 60),
                  r.overtime ? '是' : '否', r.auto_closed ? '是' : '否'].join(','));
    });
    var blob = new Blob(['\ufeff' + lines.join('\r\n')], { type: 'text/csv;charset=utf-8' });
    var a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = '实时监考-' + liveRefreshedAt.replace(/:/g, '') + '.csv';
    document.body.appendChild(a);
    a.click();
    setTimeout(function () { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
  });

  /* ================= 成绩管理 ================= */
  function loadExportOptions() {
    api('GET', '/api/admin/export/options').then(function (data) {
      var classSelect = document.getElementById('fr-class');
      var sessionSelect = document.getElementById('fr-session');
      var classValue = classSelect.value;
      var sessionValue = sessionSelect.value;
      classSelect.textContent = '';
      var allClasses = document.createElement('option');
      allClasses.value = '';
      allClasses.textContent = '全部班级';
      classSelect.appendChild(allClasses);
      data.classes.forEach(function (name) {
        var option = document.createElement('option');
        option.value = name;
        option.textContent = name;
        classSelect.appendChild(option);
      });
      classSelect.value = classValue;

      sessionSelect.textContent = '';
      var allSessions = document.createElement('option');
      allSessions.value = '';
      allSessions.textContent = '全部考试场次';
      sessionSelect.appendChild(allSessions);
      data.sessions.forEach(function (exam) {
        var option = document.createElement('option');
        option.value = exam.session_id;
        option.textContent = (exam.title || '考试') + ' · ' +
          (exam.published_at || exam.session_id) + ' · ' + exam.count + ' 人已交卷';
        sessionSelect.appendChild(option);
      });
      sessionSelect.value = sessionValue;
    }).catch(function (e) { toast(e.message, false); });
  }

  function loadRecords() {
    var kw = document.getElementById('fr-search').value.trim();
    var cls = document.getElementById('fr-class').value;
    var sessionId = document.getElementById('fr-session').value;
    var p = new URLSearchParams();
    if (kw) p.set('q', kw);
    if (cls) p.set('class', cls);
    if (sessionId) p.set('session_id', sessionId);
    api('GET', '/api/admin/records?' + p.toString()).then(function (data) {
      var tb = document.getElementById('r-tbody');
      tb.textContent = '';
      data.records.forEach(function (r) {
        var tr = document.createElement('tr');
        tr.appendChild(td(r.student_id, 'mono'));
        var nameTd = td(r.name);
        if (r.manual_count) {
          tr.className = 'row-manual';
          var flag = document.createElement('span');
          flag.className = 'manual-flag';
          flag.textContent = '需人工核对 ' + r.manual_count + ' 题';
          nameTd.appendChild(document.createTextNode(' '));
          nameTd.appendChild(flag);
        }
        tr.appendChild(nameTd);
        tr.appendChild(td(r.class_name));
        tr.appendChild(td(String(r.score)));
        var opTd = document.createElement('td');
        if (r.op_count) {
          opTd.textContent = r.graded ? String(r.op_sum) : '待批改';
          if (!r.graded) opTd.className = 'pending';
        } else {
          opTd.textContent = '—';
          opTd.className = 'td-dim';
        }
        tr.appendChild(opTd);
        var totalTd = document.createElement('td');
        if (r.graded) {
          var pill = document.createElement('span');
          pill.className = 'score-pill ' + (r.pass ? 'pass' : 'fail');
          pill.textContent = String(r.final_score);
          totalTd.appendChild(pill);
        } else {
          totalTd.textContent = '待批改';
          totalTd.className = 'pending';
        }
        tr.appendChild(totalTd);
        tr.appendChild(td(r.op_count ? (r.uploaded_count + '/' + r.op_count) : '—', 'td-dim'));
        tr.appendChild(td(r.created, 'td-dim'));
        var act = document.createElement('td');
        act.className = 'td-actions';
        if (r.op_count) {
          act.appendChild(linkBtn('批改', function () { openGradeModal(r.id); }));
        }
        act.appendChild(linkBtn('查看', function () { window.open('/review/' + r.id, '_blank'); }));
        act.appendChild(linkBtn('删除', function () {
          if (!window.confirm('确定删除该成绩记录吗？')) return;
          api('POST', '/api/admin/record/' + r.id + '/delete').then(function () { toast('已删除'); loadRecords(); }).catch(function (e) { toast(e.message, false); });
        }, true));
        tr.appendChild(act);
        tb.appendChild(tr);
      });
      document.getElementById('r-total').textContent = '共 ' + data.records.length + ' 条记录';
    }).catch(function (e) { toast(e.message, false); });
  }

  document.getElementById('fr-search').addEventListener('input', function () {
    clearTimeout(window._recTimer);
    window._recTimer = setTimeout(loadRecords, 300);
  });
  document.getElementById('fr-class').addEventListener('change', loadRecords);
  document.getElementById('fr-session').addEventListener('change', loadRecords);
  document.getElementById('btn-refresh-r').addEventListener('click', loadRecords);
  document.getElementById('btn-export-data').addEventListener('click', function () {
    var params = new URLSearchParams();
    var cls = document.getElementById('fr-class').value;
    var sessionId = document.getElementById('fr-session').value;
    if (cls) params.set('class', cls);
    if (sessionId) params.set('session_id', sessionId);
    if (!cls && !sessionId) {
      toast('请先选择一个班级或考试场次', false);
      return;
    }
    window.location.href = '/admin/export/candidates.zip?' + params.toString();
  });

  document.getElementById('btn-ai-class').addEventListener('click', function () {
    var cls = document.getElementById('fr-class').value;
    var sessionId = document.getElementById('fr-session').value;
    if (!cls && !sessionId) {
      toast('请先选择一个班级或考试场次，再执行 AI 预评', false);
      return;
    }
    if (!window.confirm('对当前筛选范围内“尚未批改”的实操题执行 AI 预评并自动写入分数？\n范围：' +
      (cls || '全部班级') + ' / ' + (sessionId ? '所选场次' : '全部场次') +
      '\n\n已有分数的题目会跳过；AI 分数可在批改弹窗中修改。')) return;
    api('POST', '/api/admin/ai/jobs', { scope: 'class', class_name: cls, session_id: sessionId, overwrite: false })
      .then(function (d) {
        toast('已开始 AI 预评，共 ' + d.job.total + ' 题' + (d.job.skipped ? '，跳过 ' + d.job.skipped + ' 题' : ''));
        watchAiJob(d.job.id, 'AI 预评');
      }).catch(function (e) { toast(e.message, false); });
  });

  var IMAGE_EXTS = ['jpg', 'jpeg', 'png', 'bmp', 'gif'];

  function opFiles(op) {
    if (op.files && op.files.length) { return op.files; }
    if (op.filename) {
      return [{ filename: op.filename, display_name: op.display_name, size: op.size }];
    }
    return [];
  }

  function fmtSize(bytes) {
    if (!bytes) { return ''; }
    return (bytes / 1024 / 1024 >= 1)
      ? (bytes / 1024 / 1024).toFixed(1) + ' MB'
      : Math.max(1, Math.round(bytes / 1024)) + ' KB';
  }

  function openNative(recordId, opId, index, name) {
    api('POST', '/api/admin/open/' + recordId + '/' + opId + '/' + index).then(function () {
      toast('已在本机打开：' + (name || '学生成果'));
    }).catch(function (e) { toast(e.message, false); });
  }

  function buildPreview(recordId, op) {
    var wrap = document.createElement('div');
    wrap.className = 'grade-op-file';
    var files = opFiles(op);
    if (!files.length) {
      wrap.textContent = '学生未上传成果文件';
      wrap.style.color = '#B05E00';
      return wrap;
    }
    var grid = document.createElement('div');
    grid.className = 'preview-grid';
    files.forEach(function (f, idx) {
      var cell = document.createElement('div');
      cell.className = 'preview-cell';
      var cap = document.createElement('div');
      cap.className = 'preview-cap';
      cap.textContent = (idx + 1) + '. ' + (f.display_name || f.filename);
      var size = document.createElement('span');
      size.className = 'td-dim';
      size.textContent = ' ' + fmtSize(f.size);
      cap.appendChild(size);
      cell.appendChild(cap);

      var previewUrl = '/admin/preview/' + recordId + '/' + op.op_id + '/' + idx;
      var downloadUrl = '/admin/upload/' + recordId + '/' + op.op_id + '/' + idx;
      var ext = (f.filename || '').split('.').pop().toLowerCase();

      if (IMAGE_EXTS.indexOf(ext) !== -1) {
        var img = document.createElement('img');
        img.className = 'preview-image';
        img.src = previewUrl;
        img.alt = f.display_name || '学生上传图片';
        img.loading = 'lazy';
        var link = document.createElement('a');
        link.href = previewUrl;
        link.target = '_blank';
        link.rel = 'noopener';
        link.appendChild(img);
        cell.appendChild(link);
      } else if (ext === 'pdf') {
        var frame = document.createElement('iframe');
        frame.className = 'preview-frame';
        frame.src = previewUrl;
        frame.title = 'PDF 预览';
        cell.appendChild(frame);
      } else if (ext === 'txt') {
        var frame2 = document.createElement('iframe');
        frame2.className = 'preview-frame preview-frame-text';
        frame2.src = previewUrl;
        frame2.title = '文本预览';
        cell.appendChild(frame2);
      } else {
        var note = document.createElement('div');
        note.className = 'preview-note';
        note.textContent = '该类型文件（' + ext.toUpperCase() + '）浏览器无法直接显示：点“打开”用本机默认程序查看，或下载后批改。';
        cell.appendChild(note);
      }

      var actions = document.createElement('div');
      actions.className = 'preview-actions';
      var openBtn = document.createElement('button');
      openBtn.type = 'button';
      openBtn.className = 'btn btn-primary btn-sm';
      openBtn.textContent = '打开';
      openBtn.title = '用本机默认程序打开（Word / Excel / PowerPoint / 看图软件）';
      openBtn.addEventListener('click', function () { openNative(recordId, op.op_id, idx, f.display_name); });
      actions.appendChild(openBtn);
      var dl = document.createElement('a');
      dl.className = 'link';
      dl.href = downloadUrl;
      dl.textContent = '下载';
      actions.appendChild(dl);
      var open = document.createElement('a');
      open.className = 'link';
      open.href = previewUrl;
      open.target = '_blank';
      open.rel = 'noopener';
      open.textContent = '新窗口查看';
      actions.appendChild(open);
      cell.appendChild(actions);
      grid.appendChild(cell);
    });
    wrap.appendChild(grid);
    return wrap;
  }

  function openGradeModal(recordId) {
    gradeRecordId = recordId;
    api('GET', '/api/admin/record/' + recordId).then(function (data) {
      var rec = data.record;
      document.getElementById('g-modal-title').textContent =
        '批改实操题 · ' + rec.name + '（' + rec.student_id + ' · ' + rec.class_name + '，理论 ' + rec.score + ' 分）';
      var body = document.getElementById('g-body');
      body.textContent = '';
      (rec.operations || []).forEach(function (op) {
        var box = document.createElement('div');
        box.className = 'grade-op';
        var head = document.createElement('div');
        head.className = 'grade-op-head';
        var title = document.createElement('span');
        title.className = 'grade-op-title';
        title.textContent = op.title;
        var max = document.createElement('span');
        max.className = 'grade-op-max';
        max.textContent = '满分 ' + op.max_points + ' 分';
        var aiGrade = op.ai_grade || {};
        var manualPending = !!(aiGrade.needs_manual && !aiGrade.confirmed && op.graded_by === 'ai');
        var manualConfirmed = !!(aiGrade.needs_manual && aiGrade.confirmed);
        if (op.graded_by === 'ai') { max.textContent += ' · AI 评分'; }
        if (manualPending) {
          max.textContent += ' · 需人工核对';
          max.className += ' manual-text';
        } else if (manualConfirmed) {
          max.textContent += ' · 已人工核对';
        }
        head.appendChild(title);
        head.appendChild(max);
        var aiBtn = document.createElement('button');
        aiBtn.type = 'button';
        aiBtn.className = 'btn btn-ghost btn-sm';
        aiBtn.textContent = 'AI 预评本题';
        aiBtn.addEventListener('click', function () {
          if (!window.confirm('对该题执行 AI 预评并自动写入分数？（保存前可手动修改）')) return;
          aiBtn.disabled = true;
          aiBtn.textContent = 'AI 分析中…';
          api('POST', '/api/admin/ai/grade-op', { record_id: recordId, op_id: op.op_id }).then(function (d) {
            toast(d.auto_zero
              ? '未上传成果文件，已记 0 分（可修改后保存）'
              : 'AI 已评分：' + d.score + ' / ' + op.max_points + ' 分（可修改后保存）' +
                (d.needs_manual ? '，部分内容需人工核对' : ''));
            openGradeModal(recordId);
          }).catch(function (e) {
            aiBtn.disabled = false;
            aiBtn.textContent = 'AI 预评本题';
            toast(e.message, false);
          });
        });
        head.appendChild(aiBtn);
        box.appendChild(head);
        box.appendChild(buildPreview(recordId, op));
        var task = document.createElement('div');
        task.className = 'grade-op-task';
        task.textContent = op.task;
        box.appendChild(task);
        var requirements = op.requirements || [];
        var rubricScores = Array.isArray(op.rubric_scores) ? op.rubric_scores : [];
        if (op.score !== null && op.score !== undefined && !rubricScores.length) {
          var legacyNote = document.createElement('div');
          legacyNote.className = 'grade-op-task';
          legacyNote.textContent = '当前已有总分 ' + op.score +
            ' 分（尚无逐条评分记录）；录入各评分要点得分后将按分项重新汇总。';
          box.appendChild(legacyNote);
        }
        var rubricList = document.createElement('div');
        rubricList.className = 'grade-rubric-list';
        var totalRow = document.createElement('div');
        totalRow.className = 'grade-op-input grade-rubric-total';
        var totalLabel = document.createElement('b');
        totalLabel.textContent = '本题合计';
        var totalValue = document.createElement('output');
        totalValue.className = 'grade-rubric-sum';
        totalValue.textContent = '0';
        totalRow.appendChild(totalLabel);
        totalRow.appendChild(totalValue);
        var totalMax = document.createElement('span');
        totalMax.textContent = '/ ' + op.max_points + ' 分';
        totalRow.appendChild(totalMax);

        requirements.forEach(function (requirement, index) {
          var row = document.createElement('label');
          row.className = 'grade-rubric-item';
          var text = document.createElement('span');
          text.className = 'grade-rubric-text';
          text.textContent = (index + 1) + '. ' + requirement;
          var scoreInput = document.createElement('input');
          scoreInput.className = 'inp';
          scoreInput.type = 'number';
          scoreInput.min = '0';
          scoreInput.max = String(op.max_points);
          scoreInput.step = '0.1';
          scoreInput.dataset.opId = op.op_id;
          scoreInput.dataset.rubricIndex = String(index);
          if (rubricScores[index] !== undefined && rubricScores[index] !== null) {
            scoreInput.value = rubricScores[index];
          }
          scoreInput.setAttribute('aria-label', '评分要点 ' + (index + 1) + ' 得分');
          var unit = document.createElement('span');
          unit.className = 'grade-rubric-unit';
          unit.textContent = '分';
          row.appendChild(text);
          row.appendChild(scoreInput);
          row.appendChild(unit);
          rubricList.appendChild(row);
          scoreInput.addEventListener('input', function () {
            var sum = 0;
            rubricList.querySelectorAll('input[data-rubric-index]').forEach(function (input) {
              var value = parseFloat(input.value);
              if (input.value.trim() !== '' && !isNaN(value)) sum += value;
            });
            totalValue.textContent = String(Math.round(sum * 10) / 10);
            totalValue.classList.toggle('over-limit', sum > Number(op.max_points));
          });
        });
        box.appendChild(rubricList);
        if (manualPending) {
          var warn = document.createElement('div');
          warn.className = 'grade-ai-manual';
          var warnTitle = document.createElement('div');
          warnTitle.className = 'grade-ai-manual-title';
          warnTitle.textContent = '需人工核对：以下内容 AI 无法确认，请对照原始文件核实后再保存';
          warn.appendChild(warnTitle);
          (op.ai_grade.manual_review || []).forEach(function (item) {
            var warnItem = document.createElement('div');
            warnItem.className = 'grade-ai-manual-item';
            warnItem.textContent = '· ' + item;
            warn.appendChild(warnItem);
          });
          box.appendChild(warn);
        } else if (manualConfirmed) {
          var done = document.createElement('div');
          done.className = 'grade-ai-done';
          done.textContent = '已人工核对（' + (aiGrade.confirmed_at || '已保存') + '），AI 原始提示已归档，下方仍可查看依据';
          box.appendChild(done);
        }
        if (op.ai_grade && op.ai_grade.ok) {
          var aiBox = document.createElement('div');
          aiBox.className = 'grade-ai-box';
          var aiHead = document.createElement('div');
          aiHead.className = 'grade-ai-head';
          aiHead.textContent = 'AI 预评（模型：' + (op.ai_grade.model || '—') + '，' + (op.ai_grade.at || '') +
            '）：分数已自动填入，可直接修改；依据如下';
          aiBox.appendChild(aiHead);
          (op.ai_grade.reasons || []).forEach(function (reason, i) {
            var line = document.createElement('div');
            line.className = 'grade-ai-reason';
            line.textContent = (i + 1) + '. ' + (reason || '（无理由）');
            aiBox.appendChild(line);
          });
          if (op.ai_grade.summary) {
            var summaryLine = document.createElement('div');
            summaryLine.className = 'grade-ai-reason';
            summaryLine.textContent = '总评：' + op.ai_grade.summary;
            aiBox.appendChild(summaryLine);
          }
          box.appendChild(aiBox);
        }
        box.appendChild(totalRow);
        body.appendChild(box);
        rubricList.querySelectorAll('input[data-rubric-index]').forEach(function (input) {
          input.dispatchEvent(new Event('input'));
        });
      });
      if (!(rec.operations || []).length) {
        body.textContent = '该场考试没有实操题。';
      }
      document.getElementById('g-modal').hidden = false;
    }).catch(function (e) { toast(e.message, false); });
  }

  var aiJobId = null;
  var aiJobTimer = null;

  function setAiPanel(text, canCancel, canClose) {
    var panel = document.getElementById('ai-job-panel');
    if (!panel) return;
    panel.hidden = !text;
    document.getElementById('ai-job-text').textContent = text || '';
    document.getElementById('btn-ai-job-cancel').hidden = !canCancel;
    document.getElementById('btn-ai-job-close').hidden = !canClose;
  }

  function watchAiJob(jobId, label, onDone) {
    aiJobId = jobId;
    function tick() {
      api('GET', '/api/admin/ai/jobs/' + jobId).then(function (d) {
        var job = d.job;
        if (job.status === 'running') {
          setAiPanel((label || 'AI 预评') + '：' + job.done + '/' + job.total +
            (job.current ? ' · 正在分析 ' + job.current : '') +
            (job.failed_count ? ' · 失败 ' + job.failed_count : ''), true, false);
          aiJobTimer = setTimeout(tick, 2000);
          return;
        }
        aiJobId = null;
        var msg;
        if (job.status === 'done') {
          msg = (label || 'AI 预评') + '已完成：共 ' + job.total + ' 题，成功 ' + job.ok_count +
            ' 题，失败 ' + job.failed_count + ' 题';
        } else if (job.status === 'cancelled') {
          msg = (label || 'AI 预评') + '已取消：已完成 ' + job.ok_count + ' 题';
        } else {
          msg = (label || 'AI 预评') + '中断（服务重启或异常）：已完成 ' + job.ok_count + ' 题';
        }
        if (job.zero_count) { msg += '；其中 ' + job.zero_count + ' 题未上传成果文件，已记 0 分'; }
        if (job.manual_count) { msg += '；其中 ' + job.manual_count + ' 题需人工核对（成绩列表已标红）'; }
        if (job.skipped) { msg += '；跳过已有分数 ' + job.skipped + ' 题'; }
        var failed = (job.failed || []).slice(0, 3).map(function (it) {
          return it.student + '·' + it.title + '：' + it.error;
        }).join('；');
        if (failed) { msg += '。失败示例：' + failed; }
        setAiPanel(msg, false, true);
        toast(msg, job.status === 'done');
        loadRecords();
        if (onDone) onDone(job);
        window.alert(msg);
      }).catch(function (e) {
        aiJobId = null;
        setAiPanel('', false);
        toast(e.message, false);
      });
    }
    tick();
  }

  document.getElementById('btn-ai-job-close').addEventListener('click', function () {
    if (!aiJobId) setAiPanel('', false, false);
  });

  document.getElementById('btn-ai-job-cancel').addEventListener('click', function () {
    if (!aiJobId) { setAiPanel('', false); return; }
    api('POST', '/api/admin/ai/jobs/' + aiJobId + '/cancel').then(function () {
      toast('已请求取消，当前题完成后停止');
    }).catch(function (e) { toast(e.message, false); });
  });

  document.getElementById('g-modal-ai').addEventListener('click', function () {
    if (!gradeRecordId) return;
    if (!window.confirm('对该学生所有尚未批改的实操题执行 AI 预评并自动写入分数？\n已有分数的题目会跳过；AI 分数可在批改弹窗中修改。')) return;
    var rid = gradeRecordId;
    api('POST', '/api/admin/ai/jobs', { scope: 'record', record_id: rid, overwrite: false }).then(function (d) {
      toast('已开始 AI 预评，共 ' + d.job.total + ' 题');
      watchAiJob(d.job.id, 'AI 预评该生', function () {
        if (!document.getElementById('g-modal').hidden && gradeRecordId === rid) { openGradeModal(rid); }
      });
    }).catch(function (e) { toast(e.message, false); });
  });

  document.getElementById('g-modal-cancel').addEventListener('click', function () {
    document.getElementById('g-modal').hidden = true;
  });
  document.getElementById('g-modal-save').addEventListener('click', function () {
    if (!gradeRecordId) return;
    var rubricScores = {};
    var allValid = true;
    document.querySelectorAll('#g-body input[data-rubric-index]').forEach(function (inp) {
      var value = parseFloat(inp.value);
      if (inp.value.trim() === '' || isNaN(value) || value < 0) {
        allValid = false;
        inp.setCustomValidity('请输入不小于 0 的分数');
        inp.reportValidity();
        return;
      }
      inp.setCustomValidity('');
      var opId = inp.dataset.opId;
      if (!rubricScores[opId]) rubricScores[opId] = [];
      rubricScores[opId][Number(inp.dataset.rubricIndex)] = value;
    });
    if (!allValid) { toast('请填写所有评分要点的有效分数', false); return; }
    var pendingCount = document.querySelectorAll('#g-body .grade-ai-manual').length;
    if (pendingCount && !window.confirm('本份还有 ' + pendingCount + ' 题标记为“需人工核对”，保存后视为已人工核对，成绩列表的红色提醒将消除。确定保存？')) return;
    api('POST', '/api/admin/record/' + gradeRecordId + '/grade',
      { rubric_scores: rubricScores }).then(function (d) {
      toast('已保存，总分 ' + d.final_score);
      document.getElementById('g-modal').hidden = true;
      loadRecords();
    }).catch(function (e) { toast(e.message, false); });
  });

  /* ================= 数据统计 ================= */
  function loadStats() {
    api('GET', '/api/admin/stats').then(function (data) {
      var box = document.getElementById('stats-content');
      box.textContent = '';
      box.className = '';

      var cards = document.createElement('div');
      cards.className = 'stats-cards';
      [['学生总数', data.student_count],
       ['已交卷', data.records_count],
       ['平均理论分', data.avg_theory],
       ['已批改', data.graded_count],
       ['平均总分', data.avg_final],
       ['及格率', data.pass_rate + '%'],
       ['待批改', data.pending_count]].forEach(function (item) {
        var c = document.createElement('div');
        c.className = 'stats-card';
        var b = document.createElement('b');
        b.textContent = String(item[1]);
        var s = document.createElement('small');
        s.textContent = item[0];
        c.appendChild(b);
        c.appendChild(s);
        cards.appendChild(c);
      });
      box.appendChild(cards);

      var h2 = document.createElement('h2');
      h2.className = 'detail-title';
      h2.textContent = '班级统计';
      box.appendChild(h2);
      var wrap1 = document.createElement('div');
      wrap1.className = 'table-wrap';
      var t1 = document.createElement('table');
      t1.className = 'table';
      var thead1 = document.createElement('thead');
      var hr1 = document.createElement('tr');
      ['班级', '学生数', '已交卷', '平均总分'].forEach(function (h) {
        var th = document.createElement('th');
        th.textContent = h;
        hr1.appendChild(th);
      });
      thead1.appendChild(hr1);
      t1.appendChild(thead1);
      var tb1 = document.createElement('tbody');
      data.class_stats.forEach(function (c) {
        var tr = document.createElement('tr');
        tr.appendChild(td(c.class_name));
        tr.appendChild(td(String(c.students)));
        tr.appendChild(td(String(c.submitted)));
        tr.appendChild(td(c.avg_final === null ? '—' : String(c.avg_final), 'td-dim'));
        tb1.appendChild(tr);
      });
      t1.appendChild(tb1);
      wrap1.appendChild(t1);
      box.appendChild(wrap1);

      var h3 = document.createElement('h2');
      h3.className = 'detail-title';
      h3.textContent = '题库总览';
      box.appendChild(h3);
      var wrap2 = document.createElement('div');
      wrap2.className = 'table-wrap';
      var table = document.createElement('table');
      table.className = 'table';
      var thead = document.createElement('thead');
      var hr = document.createElement('tr');
      ['模块', '单选', '多选', '判断', '填空', '理论合计', '实操题'].forEach(function (h) {
        var th = document.createElement('th');
        th.textContent = h;
        hr.appendChild(th);
      });
      thead.appendChild(hr);
      table.appendChild(thead);
      var tbody = document.createElement('tbody');
      data.bank.forEach(function (m) {
        var tr = document.createElement('tr');
        tr.appendChild(td(m.name));
        tr.appendChild(td(String(m.by_type.single || 0)));
        tr.appendChild(td(String(m.by_type.multiple || 0)));
        tr.appendChild(td(String(m.by_type.judge || 0)));
        tr.appendChild(td(String(m.by_type.fill || 0)));
        tr.appendChild(td(String(m.total), 'td-dim'));
        tr.appendChild(td(String(m.ops), 'td-dim'));
        tbody.appendChild(tr);
      });
      table.appendChild(tbody);
      wrap2.appendChild(table);
      box.appendChild(wrap2);
    }).catch(function (e) { toast(e.message, false); });
  }

  /* ---------- Esc 关闭弹窗 ---------- */
  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape') {
      ['q-modal', 'o-modal', 'g-modal'].forEach(function (id) {
        document.getElementById(id).hidden = true;
      });
    }
  });

  /* ---------- 初始化 ---------- */
  loadStudents();
  loadQuestions();
  loadOperations();
  loadExamState();
})();
