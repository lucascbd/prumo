// Gera a galeria completa de ícones Hugeicons (free, stroke rounded, MIT) para o
// seletor de ícones: <out>/NN.json (32 arquivos), cada um { Nome: "<path .../>..." }.
// O arquivo de cada ícone é escolhido por hash do nome (FNV-1a % 32), a mesma
// função usada em src/js/14-icon-gallery.js, então o app baixa só o arquivo
// do ícone que precisa; a galeria baixa todos.
// Atributos padrão (stroke=currentColor, 1.5, round/round) ficam no <svg> raiz.
// Uso: node tools/gen-gallery.mjs <pasta do pacote @hugeicons/core-free-icons> <saída>
import fs from 'fs';
import path from 'path';
import { pathToFileURL } from 'url';

const [pkgArg, out] = process.argv.slice(2);
const esm = path.resolve(pkgArg, 'dist/esm');
const BUCKETS = 32;
const bucketOf = name => {
  let h = 0x811c9dc5;
  for (let i = 0; i < name.length; i++) { h ^= name.charCodeAt(i); h = Math.imul(h, 0x01000193) >>> 0; }
  return h % BUCKETS;
};
const kebab = s => s.replace(/[A-Z]/g, m => '-' + m.toLowerCase());
const esc = v => String(v).replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;');

const buckets = Array.from({ length: BUCKETS }, () => ({}));
const seen = new Set();
let n = 0;
for (const f of fs.readdirSync(esm).filter(f => f.endsWith('Icon.js')).sort()) {
  const name = f.slice(0, -'Icon.js'.length);
  const { default: nodes } = await import(pathToFileURL(path.join(esm, f)).href);
  const inner = nodes.map(([tag, a]) => {
    const attrs = { ...a };
    delete attrs.key;
    if (attrs.stroke === 'currentColor') {
      delete attrs.stroke;
      if (attrs.strokeWidth === '1.5') delete attrs.strokeWidth;
      if (attrs.strokeLinecap === 'round') delete attrs.strokeLinecap; else if (!attrs.strokeLinecap) attrs.strokeLinecap = 'butt';
      if (attrs.strokeLinejoin === 'round') delete attrs.strokeLinejoin; else if (!attrs.strokeLinejoin) attrs.strokeLinejoin = 'miter';
    } else if (!attrs.stroke) {
      attrs.stroke = 'none';
    }
    return `<${tag}${Object.entries(attrs).map(([k, v]) => ` ${kebab(k)}="${esc(v)}"`).join('')}/>`;
  }).join('');
  if (seen.has(inner)) continue; // aliases com o mesmo desenho
  seen.add(inner);
  buckets[bucketOf(name)][name] = inner;
  n++;
}
fs.mkdirSync(out, { recursive: true });
buckets.forEach((b, i) => fs.writeFileSync(path.join(out, String(i).padStart(2, '0') + '.json'), JSON.stringify(b)));
console.log(`galeria: ${n} ícones em ${BUCKETS} arquivos → ${out}`);
