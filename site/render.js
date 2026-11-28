// Turns Claude's Markdown answers into HTML, for the answer panel on the
// headlines page and for the Reading Lists page. Claude's answers can quote
// text from outside websites, so everything is escaped first and only https
// links are turned back into links.
(function () {
  function escapeHtml(s) {
    return s.replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }

  function inline(s) {
    s = escapeHtml(s);
    s = s.replace(/\[([^\]]+)\]\((https:\/\/[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>');
    s = s.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    s = s.replace(/(^|[^*\w])\*([^*\n]+)\*(?!\w)/g, "$1<em>$2</em>");
    return s;
  }

  // Headings, bullet and numbered lists, paragraphs, and the lines of S2's
  // Wire layout (//...//, -----BEGIN TEARLINE-----, -HomeFront-, Analyst Comment:).
  function renderMarkdown(text) {
    var html = [], list = null;
    function closeList() { if (list) { html.push("</" + list + ">"); list = null; } }
    text.split("\n").forEach(function (raw) {
      var line = raw.trim(), m;
      if (!line) { closeList(); return; }
      if ((m = line.match(/^#{1,4}\s+(.*)$/))) { closeList(); html.push("<h3>" + inline(m[1]) + "</h3>"); return; }
      if ((m = line.match(/^[-*]\s+(.*)$/)) && !/^-[^-\s].*-$/.test(line)) {
        if (list !== "ul") { closeList(); html.push("<ul>"); list = "ul"; }
        html.push("<li>" + inline(m[1]) + "</li>"); return;
      }
      if ((m = line.match(/^\d+[.)]\s+(.*)$/))) {
        if (list !== "ol") { closeList(); html.push("<ol>"); list = "ol"; }
        html.push("<li>" + inline(m[1]) + "</li>"); return;
      }
      closeList();
      if (/^\/\/.*\/\/$/.test(line) || /^-{3,}.*-{3,}$/.test(line)) { html.push('<p class="wire">' + inline(line) + "</p>"); return; }
      if (/^-[^-].*-$/.test(line)) { html.push('<p class="wire-head">' + inline(line) + "</p>"); return; }
      if (/^analyst comments?:/i.test(line)) { html.push('<p class="analyst">' + inline(line) + "</p>"); return; }
      html.push("<p>" + inline(line) + "</p>");
    });
    closeList();
    return html.join("");
  }

  window.VigilRender = { escapeHtml: escapeHtml, renderMarkdown: renderMarkdown };
})();
