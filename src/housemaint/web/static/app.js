// Small enhancements over server-rendered pages: dialogs, fields that show for
// one choice only, saving an item's edits, copy buttons, clickable rows, keyboard
// shortcuts, and keeping the scroll position when a form reloads the page.
(function () {
  "use strict";
  var $ = function (sel, root) { return (root || document).querySelector(sel); };
  var $$ = function (sel, root) { return Array.prototype.slice.call((root || document).querySelectorAll(sel)); };

  // Fields marked data-show-when="name=value" appear only when that choice is
  // selected; "name!=value" when anything else is.
  function syncShowWhen(form) {
    $$("[data-show-when]", form).forEach(function (el) {
      var m = /^([^!=]+)(!?=)(.*)$/.exec(el.getAttribute("data-show-when"));
      var input = m && form.elements[m[1]];
      var match = !!input && input.value === m[3];
      el.style.display = input && (m[2] === "=" ? match : !match) ? "" : "none";
    });
  }
  $$("form").forEach(function (form) {
    if ($("[data-show-when]", form)) {
      form.addEventListener("change", function () { syncShowWhen(form); });
      syncShowWhen(form);
    }
  });

  function openDialog(dialog) {
    if (!dialog) return;
    $$("details.menu[open]").forEach(function (menu) { menu.open = false; });  // the menu it came from
    dialog.showModal();
    var first = $$("input[type=text], input[type=number], textarea, input[type=date]", dialog)
      .filter(function (el) { return el.offsetParent !== null; })[0];
    if (first) first.focus();
  }

  // Buttons with data-open="#dialog-id".
  $$("[data-open]").forEach(function (btn) {
    btn.addEventListener("click", function () { openDialog($(btn.getAttribute("data-open"))); });
  });
  $$("dialog [data-close]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var dialog = btn.closest("dialog");
      if (dialog.tryClose) dialog.tryClose(); else dialog.close();
    });
  });

  // "New item instead" in the link dialog: the New item dialog, set to link back.
  $$("[data-new-linked]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      btn.closest("dialog").close();
      $("#link-to-open").checked = true;
      openDialog($("#new-item"));
    });
  });

  // Item actions share one dialog; the button says which verb.
  var VERBS = {
    complete: ["Complete", "Note for the log (optional; for a recurring task it's also the round's result)"],
    close: ["Close defect", "Closing note (optional; printed on the Defects report)"],
    skip: ["Skip this round", "Reason (optional)"],
    defer: ["Defer", "Reason (optional)"],
    delay: ["Delay", "Reason (optional)"],
    resume: ["Resume", "Note for the log (optional)"],
    reopen: ["Reopen", "Reason (optional)"],
    cancel: ["Cancel item", "Reason (optional)"]
  };
  $$("[data-event]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var dialog = $("#event-dialog"), verb = btn.getAttribute("data-event"), words = VERBS[verb];
      var form = $("form", dialog);
      form.elements.verb.value = verb;
      $("#event-title").textContent = words[0];
      $("[data-submit-label]", dialog).textContent = words[0];
      $("[data-note-label]", dialog).textContent = words[1];
      $$("[data-verb-only]", dialog).forEach(function (el) {
        el.style.display = el.getAttribute("data-verb-only") === verb ? "" : "none";
      });
      form.elements.until.required = verb === "delay";
      openDialog(dialog);
    });
  });

  // Edit buttons on log entries, history events and files.
  $$("[data-correct]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var dialog = $("#correct-dialog"), form = $("form", dialog), d = btn.dataset, what = d.correct;
      form.elements.what.value = what;
      form.elements.n.value = d.n || "";
      form.elements.date.value = d.date || "";
      form.elements.text.value = d.text || "";
      form.elements.result.value = d.result || "";
      form.elements.until.value = d.until || "";
      form.elements.title.value = d.title || "";
      form.elements.pages.value = d.pages || "";
      $$("[data-for]", dialog).forEach(function (el) {
        var tags = el.getAttribute("data-for").split(" ");
        var visible = tags.indexOf(what) >= 0
          || (tags.indexOf("result") >= 0 && what === "event" && (d.kind === "completed" || d.kind === "skipped"))
          || (tags.indexOf("until") >= 0 && what === "event" && d.kind === "delayed");
        el.style.display = visible ? "" : "none";
      });
      $("#correct-title").textContent = {
        log: "Edit log entry", event: "Edit history event", enclosure: "Edit file"
      }[what];
      openDialog(dialog);
    });
  });

  // Forms that edit an item (data-guard: the item editor and the Notes tab).
  // They're sent from here, so if something is wrong the page stays open with
  // what was typed. Leaving with unsaved edits asks first. With data-changes-only,
  // only the fields edited are sent, so a change someone else saved meanwhile to
  // another field stays; the fields in a data-together group go as one.
  function isEdited(el) {
    if (el.type === "radio" || el.type === "checkbox") return el.checked !== el.defaultChecked;
    if (el.tagName === "SELECT") return el.selectedIndex >= 0 && !el.options[el.selectedIndex].defaultSelected;
    return el.type !== "hidden" && "defaultValue" in el && el.value !== el.defaultValue;
  }
  function edited(root) { return $$("input, select, textarea", root).some(isEdited); }
  function inUse(form) { var dialog = form.closest("dialog"); return !dialog || dialog.open; }

  $$("form[data-guard]").forEach(function (form) {
    var saving = false, dialog = form.closest("dialog"), changesOnly = "changesOnly" in form.dataset;
    var problem = document.createElement("p");
    problem.className = "form-error";
    problem.setAttribute("role", "alert");
    problem.hidden = true;
    form.insertBefore(problem, $(".actions", form) || form.lastElementChild);
    function showProblem(text) {
      saving = false;
      problem.textContent = text;
      problem.hidden = false;
      problem.scrollIntoView({ block: "center" });
    }

    form.addEventListener("submit", function (ev) {
      ev.preventDefault();
      if (saving) return;
      var data = new FormData(form), button = ev.submitter;
      if (button && button.name) data.append(button.name, button.value);
      if (changesOnly) {
        $$("input:not([type=hidden]), select, textarea", form).forEach(function (el) {
          if (el.name && !edited(el.closest("[data-together]") || el.closest("label") || el.parentNode)) data.delete(el.name);
        });
      }
      saving = true;
      problem.hidden = true;
      fetch(form.action, { method: "POST", body: data, headers: { "X-From-Script": "1" } }).then(function (r) {
        return r.text().then(function (text) {
          if (r.ok) location.href = text;
          else showProblem(r.status === 400 ? text : "Couldn't save (error " + r.status + "). Try again.");
        });
      }).catch(function () { showProblem("Couldn't reach the server, so nothing was saved. Try again."); });
    });
    window.addEventListener("beforeunload", function (ev) {
      if (!saving && inUse(form) && edited(form)) { ev.preventDefault(); ev.returnValue = "unsaved"; }
    });

    // "Takes effect on" shows once something else in its group is edited.
    $$("[data-when-edited]", form).forEach(function (el) {
      var group = el.closest("[data-together]"), sync = function () { el.style.display = edited(group) ? "" : "none"; };
      group.addEventListener("input", sync);
      form.addEventListener("reset", function () { setTimeout(sync); });
      sync();
    });

    if (!dialog) return;
    var discard = $("[data-discard]", form), buttons = $(".actions:not([data-discard])", form);
    function ask(on) { discard.hidden = !on; buttons.hidden = on; }
    dialog.tryClose = function () {
      if (!edited(form)) { dialog.close(); return; }
      ask(true);
      $("[data-keep]", discard).focus();
    };
    $("[data-keep]", discard).addEventListener("click", function () { ask(false); });
    $("[data-discard-now]", discard).addEventListener("click", function () { dialog.close(); });
    // Esc, and a phone's back gesture.
    dialog.addEventListener("keydown", function (ev) {
      if (ev.key === "Escape") { ev.preventDefault(); dialog.tryClose(); }
    });
    dialog.addEventListener("cancel", function (ev) { ev.preventDefault(); dialog.tryClose(); });
    dialog.addEventListener("close", function () {
      form.reset();
      syncShowWhen(form);
      ask(false);
      problem.hidden = true;
      var url = new URL(location.href);  // so a reload doesn't open the editor again
      url.searchParams.delete("edit");
      url.searchParams.delete("new");
      history.replaceState(null, "", url);
    });
  });

  // Copy buttons (data-copy="#field"). The page is often served over plain
  // http, where the Clipboard API is missing, so fall back to selecting the text.
  $$("[data-copy]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var field = $(btn.getAttribute("data-copy")), done = function () { btn.textContent = "Copied"; };
      field.select();
      if (navigator.clipboard && window.isSecureContext) {
        navigator.clipboard.writeText(field.value).then(done, function () { if (document.execCommand("copy")) done(); });
      } else if (document.execCommand("copy")) {
        done();
      }
    });
  });

  // Clickable table rows.
  $$("tr[data-href]").forEach(function (tr) {
    tr.addEventListener("click", function (ev) {
      if (ev.target.closest("a, button, input, form")) return;
      location.href = tr.getAttribute("data-href");
    });
  });

  // Enter adds a log entry; Shift+Enter makes a new line.
  $$("textarea[data-submit-on-enter]").forEach(function (ta) {
    ta.addEventListener("keydown", function (ev) {
      if (ev.key === "Enter" && !ev.shiftKey && ta.value.trim()) {
        ev.preventDefault();
        ta.form.requestSubmit();
      }
    });
  });

  // Keyboard shortcuts: N new item, / search, Esc close the item panel.
  document.addEventListener("keydown", function (ev) {
    var typing = ev.target.closest("input, textarea, select, [contenteditable]") || $("dialog[open]");
    if (typing || ev.ctrlKey || ev.metaKey || ev.altKey) return;
    if (ev.key === "n" || ev.key === "N") { ev.preventDefault(); openDialog($("#new-item")); }
    else if (ev.key === "/") { ev.preventDefault(); $("#search").focus(); }
    else if (ev.key === "Escape" && $("[data-close-panel]")) { location.href = $("[data-close-panel]").href; }
  });

  // "Create and add another" reopens the dialog with the same type chosen;
  // a dialog marked data-autoopen (the item editor, from ?edit=) opens on load.
  if (document.body.dataset.openNew) openDialog($("#new-item"));
  $$("dialog[data-autoopen]").forEach(openDialog);

  // Keep the scroll position when a form on this page reloads it.
  var KEY = "scroll:" + location.pathname;
  try {
    var saved = sessionStorage.getItem(KEY);
    if (saved) { window.scrollTo(0, +saved); sessionStorage.removeItem(KEY); }
  } catch (e) { /* storage unavailable */ }
  document.addEventListener("submit", function () {
    try { sessionStorage.setItem(KEY, String(window.scrollY)); } catch (e) { /* storage unavailable */ }
  });

  // The confirmation message fades after a few seconds.
  var snack = $(".snack");
  if (snack) setTimeout(function () { snack.remove(); }, 6000);
})();
