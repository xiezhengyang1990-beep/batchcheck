// Build the GitHub Pages entry point using Node 18+.
// Run: node web/build-pages.mjs > path/to/gh-pages/index.html
// web/index.html is also the complete, human-readable offline app.
import { readFileSync } from 'node:fs';
const source = readFileSync(new URL('./index.html', import.meta.url));
const html = source.toString('utf8');
const marker = '</body>';
if (html.split(marker).length !== 2) throw new Error('Expected one closing body tag');

// Some in-app browsers ignore download links to a regular HTML URL.
// Offer a fixed build-time copy, never a snapshot of the current document.
// There is no read of form fields, report data or file names in this script.
const offline = `<script id="offline-copy">
{
  const bytes = Uint8Array.from(atob('${source.toString('base64')}'), c => c.charCodeAt(0));
  const file = new Blob([bytes], {type:'text/html;charset=utf-8'});
  document.getElementById('offline').href = URL.createObjectURL(file);
}
</script>
`;
process.stdout.write(html.replace(marker, () => offline + marker));
