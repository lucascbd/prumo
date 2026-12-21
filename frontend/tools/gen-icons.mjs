// Gera src/js/00-icons.js com os ícones Hugeicons usados no app.
// Uso (a partir de frontend/):
//   npm pack @hugeicons/core-free-icons && tar xzf hugeicons-core-free-icons-*.tgz
//   node tools/gen-icons.mjs ./package src/js/00-icons.js && rm -rf package hugeicons-core-free-icons-*.tgz
// Para adicionar um ícone: inclua "chave: 'NomeSemSufixoIcon'" no mapa abaixo (nomes em hugeicons.com).
import fs from 'fs';
import path from 'path';
import { pathToFileURL } from 'url';
const PKG = pathToFileURL(path.resolve(process.argv[2])).href, OUT = process.argv[3];
const map = {
  home:'Home01', expense:'MoneySend01', income:'MoneyReceive01', bank:'Bank', wallet:'Wallet01',
  charts:'Analytics01', inflation:'ChartLineData01', reserves:'PiggyBank', agent:'AiChat02',
  bell:'Notification01', repeat:'Repeat', target:'Target02', card:'CreditCard', bag:'ShoppingBag01',
  balance:'BalanceScale', users:'UserGroup', user:'User', search:'Search01', palette:'PaintBoard',
  edit:'PencilEdit02', trash:'Delete02', close:'Cancel01', refresh:'Reload', drag:'DragDropVertical',
  chevR:'ArrowRight01', chevL:'ArrowLeft01', shared:'UserMultiple', calendar:'Calendar03',
  pause:'Pause', play:'Play', settings:'Settings02', folder:'Folder01', folderOpen:'FolderOpen',
  image:'Image01', list:'CheckList', xls:'Xls01', hourglass:'Hourglass', ok:'CheckmarkCircle02',
  warn:'Alert02', err:'CancelCircle', info:'InformationCircle', file:'File01', flash:'Flash',
  wrench:'Wrench01', mute:'VolumeOff', party:'Party', tick:'Tick02', money:'Money03',
  growth:'ChartIncrease', percent:'PercentCircle', atm:'Atm01', phone:'SmartPhone01',
  globe:'Globe02', share:'Share03', next:'ArrowRight02',
  view:'View', viewOff:'ViewOffSlash', lock:'SquareLock02', unlock:'SquareUnlock02',
  back:'ArrowLeft02', pos:'CreditCardPos'
};
const kebab = s => s.replace(/[A-Z]/g, m => '-' + m.toLowerCase());
const lines = [];
for (const [k, name] of Object.entries(map)) {
  const mod = await import(`${PKG}/dist/esm/${name}Icon.js`);
  const inner = mod.default.map(([tag, attrs]) => '<' + tag + Object.entries(attrs)
    .filter(([a]) => a !== 'key')
    .map(([a, v]) => ` ${kebab(a)}="${v}"`).join('') + '/>').join('');
  lines.push(`        ${k}: '${inner.replace(/'/g, "\\'")}',`);
}
fs.writeFileSync(OUT, `        // Ícones Hugeicons (free, stroke rounded, MIT — https://hugeicons.com).
        // Gerado a partir de @hugeicons/core-free-icons; só os ícones usados no app.
        window.ICONS = {
${lines.join('\n')}
        };
        // ic('home') → <svg> inline que herda a cor do texto (currentColor).
        window.ic = (name, size = 18, style = '') => {
            const p = window.ICONS[name];
            if (!p) return '';
            return \`<svg class="hgi" width="\${size}" height="\${size}" viewBox="0 0 24 24" fill="none" aria-hidden="true" style="display:inline-block;vertical-align:middle;flex-shrink:0;\${style}">\${p}</svg>\`;
        };
        // Placeholders estáticos do index.html: <i data-ic="home" data-s="22"></i>
        window.hydrateIcons = (root = document) => {
            root.querySelectorAll('i[data-ic]').forEach(el => {
                el.outerHTML = window.ic(el.dataset.ic, +el.dataset.s || 18, el.getAttribute('style') || '');
            });
        };
        window.hydrateIcons();
`);
console.log(Object.keys(map).length, 'ícones');
