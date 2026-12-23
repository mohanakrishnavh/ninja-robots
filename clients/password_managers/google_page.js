/* Runs inside passwords.google.com; called by google.py as (this)(op, args, cfg).
   Synchronous (AppleScript can't await), so google.py polls between steps.
   Returns a JSON string. Keep this file ASCII. Anything unexpected is an error, never a guess. */
(function (op, args, cfg) {
  var PASSWORD_MASK = /^\u2022*$/;
  function reply(o) { return JSON.stringify(o); }
  function fail(message) { throw new Error(message); }
  function all(root, selector) { return Array.prototype.slice.call(root.querySelectorAll(selector)); }
  function visible(el) { return el.getClientRects().length > 0; }
  function clean(s) { return (s || "").replace(/\s+/g, " ").trim(); }
  function label(el) {
    var ref = el.getAttribute("aria-labelledby");
    return clean(el.getAttribute("aria-label")) ||
      clean((ref ? ref.split(/\s+/) : []).map(function (id) {
        var n = document.getElementById(id); return n ? n.textContent : "";
      }).join(" ")) ||
      clean(el.labels && el.labels[0] ? el.labels[0].textContent : "") ||
      clean(el.textContent);
  }
  function named(el, names) {
    var l = label(el).toLowerCase();
    return names.some(function (n) { return l === n || l.indexOf(n + " ") === 0; });
  }
  function dialog() { return all(document, cfg.dialog_selector).filter(visible).pop() || null; }
  function inDialog(el) { return !!el.closest(cfg.dialog_selector); }
  function buttons(root, names) {
    var hits = all(root, "button, [role='button']").filter(function (b) {
      return visible(b) && named(b, names) && (root !== document && root.matches(cfg.dialog_selector) || !inDialog(b));
    });
    return hits.filter(function (b) { return !hits.some(function (o) { return o !== b && b.contains(o); }); });
  }
  function button(root, names) {
    var hits = buttons(root, names);
    if (hits.length !== 1) fail("expected one '" + names[0] + "' button, found " + hits.length);
    return hits[0];
  }
  function enabled(b) { return !b.disabled && b.getAttribute("aria-disabled") !== "true"; }
  function passwordFields(root) {
    return all(root, "input").filter(function (i) {
      return visible(i) && (i.type === "password" || named(i, cfg.password_labels));
    });
  }
  function usernameOf(root) {
    var hits = all(root, "input").filter(function (i) { return visible(i) && named(i, cfg.username_labels); });
    return hits.length === 1 ? hits[0].value : null;
  }
  /* One block per account: the largest ancestor of a password field holding no other one. */
  function blocks() {
    var fields = passwordFields(document).filter(function (f) { return !inDialog(f); });
    return fields.map(function (f) {
      var root = f;
      while (root.parentElement && fields.filter(function (o) { return root.parentElement.contains(o); }).length === 1)
        root = root.parentElement;
      return { field: f, root: root, username: usernameOf(root) };
    });
  }
  function pick() {
    var hits = blocks().filter(function (b) { return b.username === args.username; });
    if (hits.length !== 1) fail("expected one matching account, found " + hits.length);
    return hits[0];
  }
  function editForm() {
    var root = dialog();
    if (!root) { var b = pick(); return { root: b.root, field: b.field }; }
    var fields = passwordFields(root);
    if (fields.length !== 1) fail("expected one password field in the edit form, found " + fields.length);
    var user = usernameOf(root);
    if (user !== null && args.username !== null && user !== args.username) fail("edit form is for a different account");
    return { root: root, field: fields[0] };
  }

  function category(text) {
    var t = text.toLowerCase();
    return Object.keys(cfg.risk_categories).filter(function (c) {
      return cfg.risk_categories[c].some(function (w) { return t.indexOf(w) >= 0; });
    })[0] || null;
  }

  var ops = {
    entries: function () {
      var seen = {}, out = [];
      all(document, cfg.entry_link_selector).forEach(function (a) {
        var url = new URL(a.href, location.href);
        if (url.origin !== cfg.origin || url.pathname.indexOf(cfg.entry_path_prefix) !== 0 || seen[url.pathname]) return;
        seen[url.pathname] = true;
        out.push({ id: url.pathname, label: label(a) });
      });
      return { entries: out };
    },
    /* Walk headings and entry links in page order; links belong to the category heading above. */
    risks: function () {
      var current = null, found = {}, out = [];
      all(document, "h1, h2, h3, h4, [role='heading'], " + cfg.entry_link_selector).filter(visible).forEach(function (el) {
        if (el.matches(cfg.entry_link_selector)) {
          var url = new URL(el.href, location.href);
          if (!current || url.origin !== cfg.origin || url.pathname.indexOf(cfg.entry_path_prefix) !== 0) return;
          found[current].listed += 1;
          out.push({ id: url.pathname, label: label(el), category: current });
          return;
        }
        var text = label(el);
        current = category(text);
        if (!current) return;
        var first = text.toLowerCase().split(" ")[0];
        var count = cfg.no_risk_words.indexOf(first) >= 0 ? 0 : (/^\d+$/.test(first) ? Number(first) : null);
        found[current] = found[current] || { reported: count, listed: 0 };
      });
      var missing = Object.keys(cfg.risk_categories).filter(function (c) { return !found[c]; });
      return { risks: out, categories: found, missing: missing };
    },
    accounts: function () {
      var h = all(document, "h1, h2, [role='heading']").filter(visible).map(label).filter(Boolean)[0];
      return { site: h || document.title, accounts: blocks().map(function (b) { return b.username; }) };
    },
    show: function () {
      var b = pick();
      if (b.field.type === "password") button(b.root, cfg.show_labels).click();
      return { ok: true };
    },
    read: function () {
      var f = pick().field;
      return { value: f.type === "password" || PASSWORD_MASK.test(f.value) ? null : f.value };
    },
    open_edit: function () { button(pick().root, cfg.edit_labels).click(); return { ok: true }; },
    edit_ready: function () {
      var form = editForm();
      return { ready: !form.field.readOnly && !form.field.disabled && buttons(form.root, cfg.save_labels).length === 1 };
    },
    fill: function () {
      var f = editForm().field;
      f.focus();
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set.call(f, args.value);
      f.dispatchEvent(new Event("input", { bubbles: true }));
      f.dispatchEvent(new Event("change", { bubbles: true }));
      return { ok: f.value === args.value };
    },
    can_save: function () { return { ready: enabled(button(editForm().root, cfg.save_labels)) }; },
    save: function () { button(editForm().root, cfg.save_labels).click(); return { ok: true }; },
    editing: function () {
      var d = dialog();
      return { editing: buttons(d || document, cfg.save_labels).length > 0 };
    },
    open_delete: function () { button(pick().root, cfg.delete_labels).click(); return { ok: true }; },
    delete_ready: function () { var d = dialog(); return { ready: !!d && buttons(d, cfg.delete_labels).length === 1 }; },
    confirm_delete: function () {
      var d = dialog();
      if (!d) fail("no delete confirmation");
      button(d, cfg.delete_labels).click();
      return { ok: true };
    },
    dialog_open: function () { return { open: !!dialog() }; }
  };

  try {
    /* Checked on every call: secrets are never read from or typed into another site. */
    if (location.origin !== cfg.origin) return reply({ away: location.hostname });
    if (document.readyState !== "complete") return reply({ loading: true });
    return reply(ops[op]());
  } catch (e) {
    return reply({ error: String(e.message || e) });
  }
})
