// Answer text as HTML, shared by the panel's chat and the on-screen answer card: paragraphs, headings,
// bullet and numbered lists, **bold**, `code` and links. Everything is escaped first.
const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

function inline(s) {
  return esc(s).replace(/`([^`]+)`/g, '<code>$1</code>').replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
    .replace(/(https?:\/\/[^\s<)]+)/g, '<a href="$1" target="_blank">$1</a>');
}

function rich(text) {
  const out = [];
  let list = null;
  for (const raw of String(text).split('\n')) {
    const line = raw.trim(), b = line.match(/^[-*•]\s+(.*)/), n = line.match(/^\d+[.)]\s+(.*)/), h = line.match(/^#{1,4}\s+(.*)/);
    if (b || n) {
      const tag = b ? 'ul' : 'ol';
      if (!list || list.tag !== tag) out.push(list = { tag, items: [] });
      list.items.push(inline((b || n)[1]));
      continue;
    }
    list = null;
    if (h) out.push(`<h3>${inline(h[1])}</h3>`);
    else if (line) out.push(`<p>${inline(line)}</p>`);
  }
  return out.map((x) => (typeof x === 'string' ? x : `<${x.tag}>${x.items.map((i) => `<li>${i}</li>`).join('')}</${x.tag}>`)).join('');
}
