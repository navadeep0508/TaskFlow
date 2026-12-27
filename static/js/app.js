/* TaskFlow UI behaviour. No dependencies; CSP-safe (no inline scripts). */
(function () {
  'use strict';

  function $(selector, root) { return (root || document).querySelector(selector); }
  function $all(selector, root) { return Array.prototype.slice.call((root || document).querySelectorAll(selector)); }

  function csrfToken() {
    var meta = $('meta[name="csrf-token"]');
    return meta ? meta.getAttribute('content') : '';
  }

  function toast(message, type) {
    var host = $('#toasts');
    if (!host) return;
    var el = document.createElement('div');
    el.className = 'toast ' + (type || 'info');
    el.setAttribute('role', 'status');
    var text = document.createElement('span');
    text.textContent = message;
    var close = document.createElement('button');
    close.type = 'button';
    close.setAttribute('aria-label', 'Dismiss');
    close.textContent = '×';
    close.addEventListener('click', function () { el.remove(); });
    el.appendChild(text);
    el.appendChild(close);
    host.appendChild(el);
    window.setTimeout(function () { if (el.parentNode) el.remove(); }, type === 'error' ? 7000 : 4200);
  }

  function requestJson(url, method, body) {
    var options = {
      method: method || 'GET',
      credentials: 'same-origin',
      headers: { 'Accept': 'application/json', 'X-CSRF-Token': csrfToken() }
    };
    if (body !== undefined) {
      options.headers['Content-Type'] = 'application/json';
      options.body = JSON.stringify(body);
    }
    return fetch(url, options).then(function (response) {
      return response.json().catch(function () { return {}; }).then(function (data) {
        if (!response.ok) {
          var message = (data && data.error && data.error.message) || ('Request failed (' + response.status + ')');
          var error = new Error(message);
          error.status = response.status;
          throw error;
        }
        return data;
      });
    });
  }

  // ------------------------------------------------------------ sidebar/topbar
  function initShell() {
    var body = document.body;
    var toggle = $('#sidebar-toggle');
    var scrim = $('#sidebar-scrim');
    if (toggle) {
      toggle.addEventListener('click', function () { body.classList.toggle('sidebar-open'); });
    }
    if (scrim) {
      scrim.addEventListener('click', function () { body.classList.remove('sidebar-open'); });
    }
    var collapse = $('#sidebar-collapse');
    if (collapse) {
      var apply = function () {
        var collapsed = window.localStorage.getItem('tf_sidebar') === 'collapsed';
        body.classList.toggle('sidebar-collapsed', collapsed);
        collapse.setAttribute('aria-expanded', collapsed ? 'false' : 'true');
      };
      apply();
      collapse.addEventListener('click', function () {
        var next = !body.classList.contains('sidebar-collapsed');
        window.localStorage.setItem('tf_sidebar', next ? 'collapsed' : 'expanded');
        apply();
      });
    }
    document.addEventListener('click', function (event) {
      $all('details[open]').forEach(function (details) {
        if (!details.contains(event.target)) details.removeAttribute('open');
      });
    });
    // Close mobile sidebar after navigation.
    $all('.sidebar a').forEach(function (link) {
      link.addEventListener('click', function () { body.classList.remove('sidebar-open'); });
    });
  }

  function initDialogs() {
    $all('[data-dialog-open]').forEach(function (trigger) {
      trigger.addEventListener('click', function () {
        var dialog = document.getElementById(trigger.getAttribute('data-dialog-open'));
        if (dialog && dialog.showModal) dialog.showModal();
      });
    });
    $all('dialog').forEach(function (dialog) {
      $all('[data-dialog-close]', dialog).forEach(function (btn) {
        btn.addEventListener('click', function () { dialog.close(); });
      });
      dialog.addEventListener('click', function (event) {
        if (event.target === dialog) dialog.close();
      });
    });
  }

  function initConfirm() {
    document.addEventListener('submit', function (event) {
      var form = event.target;
      if (!(form instanceof HTMLFormElement)) return;
      var message = form.getAttribute('data-confirm');
      if (message && !window.confirm(message)) {
        event.preventDefault();
        event.stopImmediatePropagation();
      }
    }, true);
  }

  function initFlash() {
    $all('.toast[data-autohide]').forEach(function (el) {
      var delay = parseInt(el.getAttribute('data-autohide'), 10) || 4500;
      var btn = $('button', el);
      if (btn) btn.addEventListener('click', function () { el.remove(); });
      window.setTimeout(function () { if (el.parentNode) el.remove(); }, delay);
    });
  }

  // ------------------------------------------------------------- notifications
  function initNotifications() {
    var badge = $('#notif-badge');
    if (!badge || !document.body.hasAttribute('data-authenticated')) return;
    var update = function () {
      fetch('/notifications/unread-count', { credentials: 'same-origin', headers: { 'Accept': 'application/json' } })
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (data) {
          if (!data || !data.data) return;
          var count = data.data.unread || 0;
          badge.textContent = count > 99 ? '99+' : String(count);
          badge.hidden = count === 0;
        })
        .catch(function () {});
    };
    update();
    window.setInterval(update, 45000);
    document.addEventListener('visibilitychange', function () {
      if (!document.hidden) update();
    });
  }

  // ------------------------------------------------------------------ drawer
  var drawer, drawerScrim;
  function openDrawer() {
    if (!drawer) return;
    drawer.classList.add('open');
    drawer.setAttribute('aria-hidden', 'false');
    if (drawerScrim) drawerScrim.classList.add('open');
  }
  function closeDrawer() {
    if (!drawer) return;
    drawer.classList.remove('open');
    drawer.setAttribute('aria-hidden', 'true');
    if (drawerScrim) drawerScrim.classList.remove('open');
    if (window.location.search.indexOf('task=') !== -1) {
      var url = new URL(window.location.href);
      url.searchParams.delete('task');
      window.history.replaceState({}, '', url.toString());
    }
  }
  function loadTaskPanel(taskId, pushUrl) {
    if (!drawer) return;
    drawer.innerHTML = '<div class="drawer-inner"><div class="drawer-body"><p class="muted">Loading task…</p></div></div>';
    openDrawer();
    fetch('/tasks/' + taskId + '/panel', { credentials: 'same-origin', headers: { 'X-Requested-With': 'XMLHttpRequest' } })
      .then(function (response) {
        if (!response.ok) throw new Error('You cannot open this task.');
        return response.text();
      })
      .then(function (html) {
        drawer.innerHTML = html;
        bindClose();
        if (pushUrl) {
          var url = new URL(window.location.href);
          url.searchParams.set('task', taskId);
          window.history.replaceState({}, '', url.toString());
        }
        var first = $('[data-autofocus]', drawer);
        if (first) first.focus();
        attachDrawerForms();
        drawer.querySelectorAll('[data-dialog-open]').forEach(function (trigger) {
          trigger.addEventListener('click', function () {
            var dialog = document.getElementById(trigger.getAttribute('data-dialog-open'));
            if (dialog && dialog.showModal) dialog.showModal();
          });
        });
      })
      .catch(function (error) {
        drawer.innerHTML = '<div class="drawer-inner"><div class="drawer-head"><div class="grow"><h3>Task unavailable</h3></div><button type="button" class="icon-btn" data-drawer-close aria-label="Close">×</button></div><div class="drawer-body"><p class="muted">' + error.message + '</p></div></div>';
        bindClose();
      });
  }
  function bindClose() {
    if (!drawer) return;
    drawer.querySelectorAll('[data-drawer-close]').forEach(function (btn) {
      btn.addEventListener('click', closeDrawer);
    });
  }
  function attachDrawerForms() {
    // Drawer forms submit as normal POST requests and reload the current view with ?task=id.
    drawer.querySelectorAll('form').forEach(function (form) {
      if (form.method.toLowerCase() === 'post' && !form.querySelector('input[name="next"]') && !form.hasAttribute('data-ajax-form')) {
        var next = document.createElement('input');
        next.type = 'hidden';
        next.name = 'next';
        next.value = window.location.pathname + window.location.search;
        form.appendChild(next);
      }
    });
    var editor = drawer.querySelector('[data-comment-editor]');
    if (editor) {
      var toggle = drawer.querySelector('[data-comment-toggle]');
      if (toggle) toggle.addEventListener('click', function () { editor.hidden = !editor.hidden; });
    }
  }
  function initDrawer() {
    drawer = $('#task-drawer');
    drawerScrim = $('#drawer-scrim');
    if (!drawer) return;
    bindClose();
    if (drawerScrim) drawerScrim.addEventListener('click', closeDrawer);
    document.addEventListener('keydown', function (event) {
      if (event.key === 'Escape') closeDrawer();
    });
    document.addEventListener('click', function (event) {
      var trigger = event.target.closest('[data-task-open]');
      if (!trigger) return;
      if (event.metaKey || event.ctrlKey || event.shiftKey) return;
      event.preventDefault();
      loadTaskPanel(trigger.getAttribute('data-task-open'), true);
    });
    var params = new URLSearchParams(window.location.search);
    var taskId = params.get('task');
    if (taskId && /^\d+$/.test(taskId)) loadTaskPanel(taskId, false);
  }

  // ------------------------------------------------------------- board drag/drop
  function initBoard() {
    var board = $('[data-board]');
    if (!board) return;
    var groupBy = board.getAttribute('data-group-by') || 'status';
    if (groupBy !== 'status') return;
    var dragged = null;
    $all('.task-card', board).forEach(function (card) {
      if (card.getAttribute('data-can-transition') !== '1') return;
      card.setAttribute('draggable', 'true');
      card.addEventListener('dragstart', function (event) {
        dragged = card;
        card.classList.add('dragging');
        event.dataTransfer.effectAllowed = 'move';
        event.dataTransfer.setData('text/plain', card.getAttribute('data-task-id'));
      });
      card.addEventListener('dragend', function () {
        card.classList.remove('dragging');
        dragged = null;
      });
    });
    $all('.board-col', board).forEach(function (col) {
      col.addEventListener('dragover', function (event) {
        if (!dragged) return;
        event.preventDefault();
        col.classList.add('drop-target');
      });
      col.addEventListener('dragleave', function () { col.classList.remove('drop-target'); });
      col.addEventListener('drop', function (event) {
        event.preventDefault();
        col.classList.remove('drop-target');
        if (!dragged) return;
        var taskId = dragged.getAttribute('data-task-id');
        var statusKey = col.getAttribute('data-col-key');
        if (!statusKey || dragged.getAttribute('data-status') === statusKey) return;
        var originalCol = dragged.parentNode;
        var cards = $('.board-cards', col);
        cards.appendChild(dragged);
        requestJson('/tasks/' + taskId + '/transition', 'POST', { status: statusKey })
          .then(function (payload) {
            var task = payload.data;
            dragged.setAttribute('data-status', task.status);
            var newCard = buildBoardCard(task);
            dragged.replaceWith(newCard);
            bindCard(newCard);
            updateColumnCounts(board);
            toast('Moved ' + task.identifier + ' to ' + task.status + '.', 'success');
          })
          .catch(function (error) {
            originalCol.querySelector('.board-cards').appendChild(dragged);
            updateColumnCounts(board);
            toast(error.message, 'error');
          });
      });
    });
  }
  function bindCard(card) {
    card.addEventListener('click', function (event) {
      if (event.target.closest('a, button')) return;
      loadTaskPanel(card.getAttribute('data-task-id'), true);
    });
    card.querySelectorAll('[data-task-open]').forEach(function (btn) {
      btn.addEventListener('click', function (event) {
        if (btn.tagName === 'A' && btn.getAttribute('href')) return;
        event.preventDefault();
        loadTaskPanel(btn.getAttribute('data-task-open'), true);
      });
    });
  }
  function buildBoardCard(task) {
    var card = document.createElement('article');
    card.className = 'task-card';
    card.setAttribute('data-task-id', task.id);
    card.setAttribute('data-task-open', task.id);
    card.setAttribute('data-status', task.status);
    card.setAttribute('data-can-transition', '1');
    card.setAttribute('draggable', 'true');
    card.tabIndex = 0;
    var id = document.createElement('span');
    id.className = 'id';
    id.textContent = task.identifier || ('#' + task.id);
    var title = document.createElement('span');
    title.className = 'card-title';
    title.textContent = task.title;
    var meta = document.createElement('div');
    meta.className = 'card-meta';
    var prio = document.createElement('span');
    prio.className = 'priority priority-' + task.priority;
    prio.textContent = task.priority;
    meta.appendChild(prio);
    if (task.due_date) {
      var due = document.createElement('span');
      due.textContent = task.due_date.slice(0, 10);
      meta.appendChild(due);
    }
    if (task.is_overdue) {
      var overdue = document.createElement('span');
      overdue.className = 'badge badge-clay';
      overdue.textContent = 'Overdue';
      meta.appendChild(overdue);
    }
    card.appendChild(id);
    card.appendChild(title);
    card.appendChild(meta);
    card.addEventListener('dragstart', function (event) {
      event.dataTransfer.setData('text/plain', String(task.id));
    });
    return card;
  }
  function updateColumnCounts(board) {
    $all('.board-col', board).forEach(function (col) {
      var n = col.querySelectorAll('.task-card').length;
      var counter = $('.col-count', col);
      if (counter) counter.textContent = String(n);
    });
  }

  function initFilters() {
    $all('form[data-auto-submit] select').forEach(function (select) {
      select.addEventListener('change', function () { select.form.submit(); });
    });
  }

  function initTabs() {
    // My tasks / notifications use query-string tabs (server rendered).
  }

  // -------------------------------------------------------------- AI planner
  function initAiPlanner() {
    var form = $('#ai-plan-form');
    if (!form) return;
    var preview = $('#ai-plan-preview');
    var saveBtn = $('#ai-plan-save');
    var generateBtn = $('#ai-plan-generate');
    var status = $('#ai-plan-status');
    var state = { plan: null, meta: null };

    function setStatus(message, cls) {
      if (!status) return;
      status.textContent = message;
      status.className = 'inline-note ' + (cls || '');
      status.hidden = !message;
    }
    function inputCell(value, type, cls) {
      var input = document.createElement('input');
      input.type = type || 'text';
      input.value = value === null || value === undefined ? '' : value;
      if (cls) input.className = cls;
      return input;
    }
    function renderPreview() {
      preview.innerHTML = '';
      if (!state.plan) { preview.hidden = true; return; }
      preview.hidden = false;
      var heading = document.createElement('h3');
      heading.textContent = 'Review and edit the proposed plan';
      preview.appendChild(heading);
      if (state.plan.summary) {
        var summary = document.createElement('p');
        summary.className = 'muted';
        summary.textContent = state.plan.summary;
        preview.appendChild(summary);
      }
      var wrap = document.createElement('div');
      wrap.className = 'table-wrap';
      var table = document.createElement('table');
      table.className = 'table';
      var thead = document.createElement('thead');
      thead.innerHTML = '<tr><th>#</th><th>Task</th><th>Priority</th><th>Estimate (h)</th><th>Due date</th><th>Assignee</th><th>Depends on</th><th></th></tr>';
      table.appendChild(thead);
      var tbody = document.createElement('tbody');
      state.plan.tasks.forEach(function (task, index) {
        var tr = document.createElement('tr');
        var idx = document.createElement('td');
        idx.textContent = String(index + 1);
        tr.appendChild(idx);

        var titleCell = document.createElement('td');
        var titleInput = inputCell(task.title);
        titleInput.style.width = '210px';
        titleCell.appendChild(titleInput);
        var descInput = document.createElement('textarea');
        descInput.value = task.description || '';
        descInput.rows = 2;
        descInput.style.width = '210px';
        descInput.style.marginTop = '4px';
        titleCell.appendChild(descInput);
        tr.appendChild(titleCell);

        var prioCell = document.createElement('td');
        var select = document.createElement('select');
        ['low', 'medium', 'high', 'urgent'].forEach(function (p) {
          var option = document.createElement('option');
          option.value = p; option.textContent = p;
          if (p === task.priority) option.selected = true;
          select.appendChild(option);
        });
        prioCell.appendChild(select);
        tr.appendChild(prioCell);

        var estCell = document.createElement('td');
        var estInput = inputCell(task.estimate_hours, 'number');
        estInput.min = '0'; estInput.step = '0.5'; estInput.style.width = '70px';
        estCell.appendChild(estInput);
        tr.appendChild(estCell);

        var dueCell = document.createElement('td');
        var dueInput = inputCell(task.due_date, 'date');
        dueCell.appendChild(dueInput);
        tr.appendChild(dueCell);

        var assigneeCell = document.createElement('td');
        var team = (state.meta && state.meta.team) || [];
        var assigneeSelect = document.createElement('select');
        assigneeSelect.multiple = true;
        assigneeSelect.size = 3;
        team.forEach(function (member) {
          var option = document.createElement('option');
          option.value = String(member.id);
          option.textContent = member.name;
          if ((task.assignees || []).indexOf(member.id) !== -1) option.selected = true;
          assigneeSelect.appendChild(option);
        });
        assigneeCell.appendChild(assigneeSelect);
        tr.appendChild(assigneeCell);

        var depsCell = document.createElement('td');
        var depsInput = inputCell((task.depends_on || []).map(function (i) { return i + 1; }).join(','));
        depsInput.style.width = '64px';
        depsCell.appendChild(depsInput);
        tr.appendChild(depsCell);

        var removeCell = document.createElement('td');
        var removeBtn = document.createElement('button');
        removeBtn.type = 'button';
        removeBtn.className = 'btn btn-ghost btn-sm';
        removeBtn.textContent = 'Remove';
        removeBtn.addEventListener('click', function () {
          state.plan.tasks.splice(index, 1);
          renderPreview();
        });
        removeCell.appendChild(removeBtn);
        tr.appendChild(removeCell);

        tbody.appendChild(tr);
        tr.addEventListener('input', function () { task.title = titleInput.value; });
        titleInput.addEventListener('input', function () { task.title = titleInput.value; });
        descInput.addEventListener('input', function () { task.description = descInput.value; });
        select.addEventListener('change', function () { task.priority = select.value; });
        estInput.addEventListener('input', function () { task.estimate_hours = parseFloat(estInput.value) || null; });
        dueInput.addEventListener('change', function () { task.due_date = dueInput.value || null; });
        assigneeSelect.addEventListener('change', function () {
          task.assignees = Array.prototype.slice.call(assigneeSelect.selectedOptions).map(function (o) { return parseInt(o.value, 10); });
        });
        depsInput.addEventListener('input', function () {
          task.depends_on = depsInput.value.split(',').map(function (x) { return parseInt(x.trim(), 10) - 1; })
            .filter(function (n) { return Number.isInteger(n) && n >= 0; });
        });
      });
      table.appendChild(tbody);
      wrap.appendChild(table);
      preview.appendChild(wrap);
      if ((state.plan.milestones || []).length) {
        var ms = document.createElement('p');
        ms.className = 'small muted mt-2';
        ms.textContent = 'Milestones: ' + state.plan.milestones.map(function (m) { return m.title + (m.due_date ? ' (' + m.due_date + ')' : ''); }).join(', ');
        preview.appendChild(ms);
      }
      if ((state.plan.sprints || []).length) {
        var sp = document.createElement('p');
        sp.className = 'small muted';
        sp.textContent = 'Sprints: ' + state.plan.sprints.map(function (s) { return s.name; }).join(', ');
        preview.appendChild(sp);
      }
      saveBtn.hidden = false;
    }
    function collectPlan() {
      return {
        summary: state.plan.summary || '',
        milestones: state.plan.milestones || [],
        tasks: state.plan.tasks.map(function (task, index) {
          return Object.assign({}, task, { index: index });
        }),
        sprints: state.plan.sprints || []
      };
    }
    if (generateBtn) {
      generateBtn.addEventListener('click', function () {
        var payload = {
          project_id: form.querySelector('[name="project_id"]').value || null,
          title: form.querySelector('[name="title"]').value,
          description: form.querySelector('[name="description"]').value,
          deadline: form.querySelector('[name="deadline"]').value || null,
          context: form.querySelector('[name="context"]').value,
          team_ids: Array.prototype.slice.call(form.querySelectorAll('[name="team_ids"]:checked')).map(function (c) { return parseInt(c.value, 10); })
        };
        generateBtn.disabled = true;
        setStatus('Generating a plan…', '');
        requestJson('/ai/plan/generate', 'POST', payload)
          .then(function (response) {
            state.plan = response.data;
            state.meta = response.meta;
            saveBtn.hidden = true;
            renderPreview();
            setStatus('Plan generated. Edit any field, then confirm to save.', 'good');
          })
          .catch(function (error) { setStatus(error.message, 'danger'); })
          .finally(function () { generateBtn.disabled = false; });
      });
    }
    if (saveBtn) {
      saveBtn.addEventListener('click', function () {
        if (!state.plan) return;
        if (!window.confirm('Create ' + state.plan.tasks.length + ' tasks in the project? You can edit or delete them later.')) return;
        var payload = {
          confirmed: true,
          project_id: form.querySelector('[name="project_id"]').value || null,
          title: form.querySelector('[name="title"]').value,
          description: form.querySelector('[name="description"]').value,
          deadline: form.querySelector('[name="deadline"]').value || null,
          plan: collectPlan()
        };
        saveBtn.disabled = true;
        requestJson('/ai/plan/save', 'POST', payload)
          .then(function (response) {
            var result = response.data;
            toast('Created ' + result.tasks + ' tasks and ' + result.milestones + ' milestones.', 'success');
            window.location.href = '/projects/' + result.project_id;
          })
          .catch(function (error) { setStatus(error.message, 'danger'); })
          .finally(function () { saveBtn.disabled = false; });
      });
    }
  }

  function renderAiResult(target, data) {
    target.hidden = false;
    target.innerHTML = '';
    if (typeof data === 'string') {
      target.textContent = data;
      return;
    }
    var pre = document.createElement('div');
    pre.className = 'result-box';
    var simple = function (value) {
      if (Array.isArray(value)) {
        var list = document.createElement('ul');
        value.forEach(function (item) {
          var li = document.createElement('li');
          li.textContent = typeof item === 'object' ? JSON.stringify(item) : String(item);
          list.appendChild(li);
        });
        pre.appendChild(list);
      } else {
        var p = document.createElement('p');
        p.textContent = value === null || value === undefined ? 'No details returned.' : String(value);
        pre.appendChild(p);
      }
    };
    Object.keys(data).forEach(function (key) {
      var label = document.createElement('p');
      label.className = 'small muted mt-2';
      label.textContent = key.replace(/_/g, ' ');
      pre.appendChild(label);
      simple(data[key]);
    });
    target.appendChild(pre);
  }

  function initAiTools() {
    $all('[data-ai-tool]').forEach(function (button) {
      button.addEventListener('click', function () {
        var card = button.closest('.assistant-card');
        var target = card ? card.querySelector('.result-box') : null;
        var payload = {};
        card.querySelectorAll('[data-ai-field]').forEach(function (field) {
          payload[field.getAttribute('data-ai-field')] = field.value;
        });
        if (!payload.question && card.querySelector('[data-ai-field="question"]')) {
          toast('Type a question first.', 'warning');
          return;
        }
        button.disabled = true;
        if (target) { target.hidden = false; target.textContent = 'Working…'; }
        requestJson(button.getAttribute('data-ai-url'), 'POST', payload)
          .then(function (response) { if (target) renderAiResult(target, response.data); })
          .catch(function (error) { if (target) { target.hidden = false; target.textContent = error.message; } })
          .finally(function () { button.disabled = false; });
      });
    });
  }

  function initTimer() {
    $all('[data-timer-start]').forEach(function (form) {
      form.addEventListener('submit', function (event) { event.preventDefault(); });
    });
  }

  function initScrollToTask() {
    var params = new URLSearchParams(window.location.search);
    if (params.get('task')) return; // drawer handles it
  }

  document.addEventListener('DOMContentLoaded', function () {
    initShell();
    initDialogs();
    initConfirm();
    initFlash();
    initNotifications();
    initDrawer();
    initBoard();
    initFilters();
    initAiPlanner();
    initAiTools();
    initTimer();
    initScrollToTask();
    document.documentElement.classList.add('js-ready');
  });

  window.TaskFlow = { requestJson: requestJson, toast: toast, loadTaskPanel: loadTaskPanel };
})();
