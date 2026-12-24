// Small enhancements over server-rendered pages: dialogs, fields that show for
// one choice only, one Save for the notes, copy buttons, clickable rows, keyboard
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
    btn.addEventListener("click", function () { btn.closest("dialog").close(); });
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

  // Edit buttons on log entries, history events, files and the origin date.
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
        log: "Edit log entry", event: "Edit history event", origin: "Change origin date", enclosure: "Edit file"
      }[what];
      openDialog(dialog);
    });
  });

  // The Notes tab has one Save. Only the fields edited here are sent, so a
  // change someone else saved to another field meanwhile stays; leaving the
  // page with unsaved edits asks first.
  var notes = $("#notes-form"), saving = false;
  if (notes) {
    var unedited = function (ta) { return ta.value === ta.defaultValue; };
    notes.addEventListener("submit", function () { saving = true; });
    notes.addEventListener("formdata", function (ev) {
      $$("textarea", notes).filter(unedited).forEach(function (ta) { ev.formData.delete(ta.name); });
    });
    window.addEventListener("beforeunload", function (ev) {
      if (!saving && !$$("textarea", notes).every(unedited)) { ev.preventDefault(); ev.returnValue = "unsaved"; }
    });
  }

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
  // a dialog marked data-autoopen (e.g. the schedule editor) opens on load.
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
