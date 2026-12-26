import { cpSync, mkdirSync } from 'node:fs';

const output = new URL('dist/', import.meta.url);
mkdirSync(new URL('assets/', output), { recursive: true });

for (const name of ['index.html', 'download.css', '_headers']) {
  cpSync(new URL(name, import.meta.url), new URL(name, output));
}

for (const name of [
  'styles.css',
  'assets/roadvision.png',
  'assets/bike-road.webp',
  'assets/bike-road-mobile.webp',
  'assets/manrope-cyrillic.woff2',
  'assets/manrope-latin.woff2',
  'assets/manrope-OFL.txt',
]) {
  cpSync(new URL(`../${name}`, import.meta.url), new URL(name, output));
}
