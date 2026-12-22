import MarkdownIt from 'markdown-it'

// Treat model output as untrusted. No raw HTML, external image loads or actionable links.
const renderer = new MarkdownIt({ html: false, breaks: true, linkify: false })
renderer.disable(['image', 'link', 'autolink'])
export function renderMarkdown(text) {
  return renderer.render(String(text ?? ''))
}
