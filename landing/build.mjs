import { cpSync, mkdirSync, readFileSync, rmSync, statSync, writeFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

const output = new URL('dist/', import.meta.url);
const parallaxPath = 'assets/parallax/';
const parallaxSource = new URL(parallaxPath, import.meta.url);
const parallaxOutput = new URL(parallaxPath, output);
const parallaxDirectory = fileURLToPath(new URL('assets/parallax', import.meta.url));
const planes = ['scene', 'cyclist', 'foreground'];
const hasScene = planes.every((plane) => {
  const image = statSync(new URL(`${plane}.webp`, parallaxSource), { throwIfNoEntry: false });
  return image?.isFile() && image.size > 0;
});

mkdirSync(output, { recursive: true });

for (const entry of ['styles.css', 'demo.css', 'demo.js', 'parallax.js', 'assets']) {
  cpSync(new URL(entry, import.meta.url), new URL(entry, output), {
    recursive: true,
    filter: (source) => source !== parallaxDirectory,
  });
}

let html = readFileSync(new URL('index.html', import.meta.url), 'utf8');

if (hasScene) {
  mkdirSync(parallaxOutput, { recursive: true });
  const images = planes.map((plane) => {
    const priority = plane === 'scene' ? ' fetchpriority="high"' : '';
    cpSync(new URL(`${plane}.webp`, parallaxSource), new URL(`${plane}.webp`, parallaxOutput));
    return `<img class="hero-plane hero-${plane}" src="${parallaxPath}${plane}.webp" alt=""${priority}>`;
  });
  html = html.replace(/<!-- parallax:preview -->[\s\S]*?<!-- \/parallax:preview -->/, images.join('\n        '));
} else {
  for (const plane of planes) {
    rmSync(new URL(`${plane}.webp`, parallaxOutput), { force: true });
  }
}

if (process.argv.includes('--probook')) {
  // The main page is at /, while all of its resources live under /landing/.
  const resources = /\b(href|src|srcset)="(assets\/|styles\.css"|demo\.(?:css|js)"|parallax\.js")/g;
  html = html.replace(resources, '$1="/landing/$2');
}

writeFileSync(new URL('index.html', output), html);
