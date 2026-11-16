(function () {
  "use strict";
  var data = JSON.parse(document.getElementById("momotron-graph").textContent);
  var comments = JSON.parse(document.getElementById("momotron-comments").textContent);
  var tokenMeta = document.querySelector('meta[name="momotron-token"]');
  var canSave = !!tokenMeta && location.protocol !== "file:";
  var current = "plan";

  function el(tag, text, attrs) {
    var n = document.createElement(tag);
    if (text !== undefined && text !== null) n.textContent = String(text);
    if (attrs) Object.keys(attrs).forEach(function (k) { n.setAttribute(k, attrs[k]); });
    return n;
  }

  // Open every collapsed panel that contains n (child views are nested <details>).
  function reveal(n) {
    for (var p = n; p; p = p.parentElement) {
      if (p.tagName === "DETAILS" && !p.open) p.open = true;
    }
  }

  function openView(slug, focus) {
    var v = document.getElementById("view-" + slug);
    if (!v) return;
    reveal(v);
    var target = v.tagName === "DETAILS" ? v.querySelector(":scope > summary") : v.querySelector(".view-heading");
    if (target) {
      target.scrollIntoView({block: "start"});
      if (focus) target.focus();
    }
  }

  function focusNode(id) {
    var n = document.getElementById("node-" + id) || document.getElementById("overview-node-" + id);
    if (!n) return;
    reveal(n);
    n.scrollIntoView({block: "center"});
    n.focus();
  }

  function showDetails(id) {
    var d = data.nodes[id];
    if (!d) return;
    current = id;
    document.querySelectorAll(".node.selected").forEach(function (n) { n.classList.remove("selected"); });
    document.querySelectorAll("[data-node-id]").forEach(function (n) {
      if (n.getAttribute("data-node-id") === id) n.classList.add("selected");
    });
    var body = document.getElementById("details-body");
    body.replaceChildren();
    body.appendChild(el("h3", d.title));
    var dl = el("dl");
    [["ID", d.id], ["Kind", d.kind], ["State", d.state], ["Selection", d.selection],
     ["Executor", d.executor], ["Description", d.description],
     ["Outcomes", (d.outcomes || []).join(", ")], ["Checks", (d.checks || []).join("\n")],
     ["Parameters", d.params && Object.keys(d.params).length ? JSON.stringify(d.params, null, 1) : ""],
     ["Gate decision", d.gate ? d.gate.outcome + " by " + d.gate.actor + " (" + d.gate.evidence + ")" : ""]]
      .forEach(function (row) {
        if (row[1]) { dl.appendChild(el("dt", row[0])); dl.appendChild(el("dd", row[1])); }
      });
    body.appendChild(dl);
    if (d.links && d.links.length) {
      var ul = el("ul");
      d.links.forEach(function (l) {
        var li = el("li"); li.appendChild(el("a", l.text, { href: l.href })); ul.appendChild(li);
      });
      body.appendChild(el("h4", "Assets")); body.appendChild(ul);
    }
    if (d.view) {
      var open = el("button", "Open process view", {type: "button", "data-open-view": d.view});
      open.addEventListener("click", function () { openView(d.view, true); });
      body.appendChild(open);
    }
    document.getElementById("comment-target").textContent = id;
    renderComments();
  }

  function renderComments() {
    var list = document.getElementById("comment-list");
    list.replaceChildren();
    comments.comments.filter(function (c) { return c.target === current; }).forEach(function (c) {
      var li = el("li", c.text, { "data-comment-id": c.id });
      li.insertBefore(el("strong", c.author + ": "), li.firstChild);
      list.appendChild(li);
    });
    var orphans = comments.comments.filter(function (c) { return c.orphaned || !data.nodes[c.target]; });
    var sec = document.getElementById("orphans");
    var ol = document.getElementById("orphan-list");
    ol.replaceChildren();
    orphans.forEach(function (c) {
      ol.appendChild(el("li", c.author + " on missing " + c.target + ": " + c.text, { "data-comment-id": c.id }));
    });
    sec.hidden = orphans.length === 0;
  }

  document.querySelectorAll("[data-node-id]").forEach(function (n) {
    var id = n.getAttribute("data-node-id");
    n.addEventListener("click", function () { showDetails(id); });
    n.addEventListener("keydown", function (ev) {
      if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); showDetails(id); }
    });
  });
  document.querySelectorAll("[data-node-link]").forEach(function (a) {
    a.addEventListener("click", function (ev) {
      var id = a.getAttribute("data-node-link");
      if (data.nodes[id]) { ev.preventDefault(); showDetails(id); focusNode(id); }
    });
  });
  // Navigation links and collapsed subprocess shapes open (and focus) the child view panel.
  document.querySelectorAll("[data-view-link]").forEach(function (a) {
    var slug = a.getAttribute("data-view-link");
    a.addEventListener("click", function (ev) { ev.preventDefault(); openView(slug, true); });
    if (a.tagName !== "A") {
      a.addEventListener("keydown", function (ev) {
        if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); openView(slug, true); }
      });
    }
  });

  document.querySelectorAll("[data-diagram-source]").forEach(function (button) {
    button.addEventListener("click", function () {
      var key = button.getAttribute("data-diagram-source");
      var source = data.diagram_sources && data.diagram_sources[key];
      if (!source) return;
      var url = URL.createObjectURL(new Blob([source.source], {type: "text/plain;charset=utf-8"}));
      var link = el("a", "", {href: url, download: key + (source.kind === "bpmn" ? ".bpmn" : ".mmd")});
      document.body.appendChild(link); link.click(); link.remove();
      setTimeout(function () { URL.revokeObjectURL(url); }, 1000);
    });
  });

  var form = document.getElementById("comment-form");
  var status = document.getElementById("comment-status");
  var mode = document.getElementById("save-mode");
  if (canSave) {
    form.hidden = false;
    mode.textContent = "Served by momotron: each Save writes the comment into this HTML file on disk.";
    var author = document.getElementById("comment-author");
    try { author.value = localStorage.getItem("momotron-author") || ""; } catch (e) { /* ignore */ }
    form.addEventListener("submit", function (ev) {
      ev.preventDefault();
      var text = document.getElementById("comment-text");
      var id = (window.crypto && crypto.randomUUID) ? crypto.randomUUID() : String(Date.now()) + Math.random();
      status.textContent = "Saving…";
      fetch("/api/comments", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Momotron-Token": tokenMeta.content },
        body: JSON.stringify({ revision: comments.revision,
          comment: { id: id, target: current, author: author.value, text: text.value } })
      }).then(function (r) {
        return r.json().then(function (body) { return { status: r.status, body: body }; });
      }).then(function (res) {
        if (res.status === 200) {
          comments = res.body.comments;
          text.value = "";
          try { localStorage.setItem("momotron-author", author.value); } catch (e) { /* ignore */ }
          status.textContent = "Saved to disk (revision " + comments.revision + ").";
          renderComments();
        } else if (res.status === 409) {
          status.textContent = "Not saved: another reviewer saved first. Your draft is kept; reload the page, then save again.";
        } else {
          status.textContent = "Not saved: " + (res.body.error || res.status);
        }
      }).catch(function (err) { status.textContent = "Not saved: " + err; });
    });
  }
  showDetails("plan");
  var hash = decodeURIComponent(location.hash.slice(1));
  if (hash.indexOf("view-") === 0) openView(hash.slice(5), false);
  else if (hash.indexOf("node-") === 0 && data.nodes[hash.slice(5)]) { showDetails(hash.slice(5)); focusNode(hash.slice(5)); }
})();
