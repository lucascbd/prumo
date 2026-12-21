        // ── Ícones escolhidos pelo usuário (categorias, perfis, usuários, targets) ──────
        // O valor salvo é um emoji (legado) ou "hgi:NomeDoIcone" (galeria Hugeicons free).
        // A galeria completa fica em /hgi/<versão>/NN.json (gerada no build por
        // tools/gen-gallery.mjs); cada ícone mora no arquivo hash(nome) % 32.
        // Os ícones em uso ficam em cache no localStorage: o app abre sem esperar rede.
        const HGI_VER = '4.5.0';            // precisa bater com HGI_VERSION do build.sh
        const HGI_BUCKETS = 32;
        const HGI_CACHE_KEY = 'hgi_cache_' + HGI_VER;
        const HGI_ROOT = 'fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"';

        const _hgiData = {};                // nome → markup interno do <svg>
        const _hgiBucketReq = {};           // bucket → Promise
        const _hgiWanted = new Set();       // nomes em uso (vão para o cache local)
        try { Object.assign(_hgiData, JSON.parse(localStorage.getItem(HGI_CACHE_KEY) || '{}')); } catch (e) {}

        const _hgiBucketOf = name => {
            let h = 0x811c9dc5;
            for (let i = 0; i < name.length; i++) { h ^= name.charCodeAt(i); h = Math.imul(h, 0x01000193) >>> 0; }
            return h % HGI_BUCKETS;
        };
        window.isHgi = v => typeof v === 'string' && /^hgi:[A-Za-z0-9]{1,58}$/.test(v);
        const _hgiName = v => v.slice(4);

        function _hgiLoadBucket(b) {
            if (!_hgiBucketReq[b]) {
                _hgiBucketReq[b] = fetch(`/hgi/${HGI_VER}/${String(b).padStart(2, '0')}.json`)
                    .then(r => { if (!r.ok) throw new Error(r.status); return r.json(); })
                    .then(json => { Object.assign(_hgiData, json); return json; })
                    .catch(err => { delete _hgiBucketReq[b]; throw err; });
            }
            return _hgiBucketReq[b];
        }
        function _hgiSaveCache() {
            const out = {};
            _hgiWanted.forEach(n => { if (_hgiData[n]) out[n] = _hgiData[n]; });
            try { localStorage.setItem(HGI_CACHE_KEY, JSON.stringify(out)); } catch (e) {}
        }
        // Preenche os <svg data-hgi> que foram desenhados antes do ícone chegar
        function _hgiFillPlaceholders() {
            document.querySelectorAll('svg.uicon[data-hgi]:empty').forEach(el => {
                const inner = _hgiData[el.dataset.hgi];
                if (inner) el.innerHTML = inner;
            });
            _hgiRedrawCharts();
        }
        // Garante que os ícones da lista estejam carregados (para canvas/gráficos)
        window.ensureIcons = async function(values) {
            const names = [...new Set((values || []).filter(isHgi).map(_hgiName))];
            names.forEach(n => _hgiWanted.add(n));
            const missing = names.filter(n => !_hgiData[n]);
            if (missing.length) {
                await Promise.all([...new Set(missing.map(_hgiBucketOf))].map(b => _hgiLoadBucket(b).catch(() => null)));
                _hgiFillPlaceholders();
            }
            if (names.length) _hgiSaveCache();
        };
        window.ensureUserIcons = () => ensureIcons([
            'hgi:Folder01', 'hgi:BalanceScale', 'hgi:User', 'hgi:Target02', 'hgi:MoneySend01',  // padrões
            ...(typeof categories !== 'undefined' ? categories : []).map(c => c.icon),
            ...(typeof profiles !== 'undefined' ? profiles : []).map(p => p.emoji),
            ...(typeof users !== 'undefined' ? users : []).map(u => u.emoji),
            ...(typeof targets !== 'undefined' ? targets : []).map(t => t.emoji),
        ]);

        // HTML: emoji volta como texto; ícone vira <svg> de 1em (acompanha o font-size do contexto)
        window.uicon = function(v, size = '1em', style = '') {
            if (!isHgi(v)) return v ?? '';
            const n = _hgiName(v);
            const inner = _hgiData[n];
            if (!inner) ensureIcons([v]);
            else _hgiWanted.add(n);
            return `<svg class="hgi uicon" data-hgi="${n}" width="${size}" height="${size}" viewBox="0 0 24 24" ${HGI_ROOT} aria-hidden="true" style="display:inline-block;vertical-align:-0.15em;flex-shrink:0;${style}">${inner || ''}</svg>`;
        };
        // Texto puro (<option>, title, tooltip em canvas): ícone da galeria não tem texto
        window.uiconText = v => isHgi(v) ? '' : (v || '');
        // "ícone nome" para texto puro, sem espaço sobrando quando o ícone é da galeria
        window.uiconLabel = (v, name) => isHgi(v) || !v ? (name || '') : `${v} ${name || ''}`.trim();

        // ── Canvas (Chart.js): ícone desenhado via Path2D, entregue como <img> nítida ──
        const _hgiImgCache = {};
        let _hgiRedrawQueued = false;
        function _hgiRedrawCharts() {
            if (_hgiRedrawQueued || !window.Chart) return;
            _hgiRedrawQueued = true;
            requestAnimationFrame(() => {
                _hgiRedrawQueued = false;
                Object.values(Chart.instances || {}).forEach(c => { try { c.draw(); } catch (e) {} });
            });
        }
        function _hgiDraw(ctx, inner, color) {
            const re = /<(path|circle|rect|ellipse)\b([^>]*)\/>/g;
            let m;
            while ((m = re.exec(inner))) {
                const a = {};
                m[2].replace(/([a-z-]+)="([^"]*)"/g, (_, k, v) => { a[k] = v; });
                ctx.save();
                const tm = a.transform && a.transform.match(/matrix\(([^)]+)\)/);
                if (tm) ctx.transform(...tm[1].trim().split(/[\s,]+/).map(Number));
                if (a.opacity) ctx.globalAlpha *= +a.opacity;
                let p;
                if (m[1] === 'path') p = new Path2D(a.d);
                else {
                    p = new Path2D();
                    if (m[1] === 'circle') p.arc(+a.cx, +a.cy, +a.r, 0, Math.PI * 2);
                    else if (m[1] === 'ellipse') p.ellipse(+a.cx, +a.cy, +a.rx, +a.ry, 0, 0, Math.PI * 2);
                    else if (p.roundRect) p.roundRect(+a.x || 0, +a.y || 0, +a.width, +a.height, +(a.rx || 0));
                    else p.rect(+a.x || 0, +a.y || 0, +a.width, +a.height);
                }
                if (a.fill && a.fill !== 'none') { ctx.fillStyle = color; ctx.fill(p, a['fill-rule'] === 'evenodd' ? 'evenodd' : 'nonzero'); }
                if (a.stroke !== 'none') {
                    ctx.strokeStyle = color;
                    ctx.lineWidth = +(a['stroke-width'] || 1.5);
                    ctx.lineCap = a['stroke-linecap'] || 'round';
                    ctx.lineJoin = a['stroke-linejoin'] || 'round';
                    ctx.stroke(p);
                }
                ctx.restore();
            }
        }
        // <img> de px×px (resolução de tela retina) ou null se o ícone ainda não chegou
        window.uiconImg = function(v, color, px) {
            if (!isHgi(v)) return null;
            const n = _hgiName(v), key = `${n}|${color}|${px}`;
            if (_hgiImgCache[key]) return _hgiImgCache[key];
            const inner = _hgiData[n];
            if (!inner) { ensureIcons([v]); return null; }
            const dpr = Math.max(2, window.devicePixelRatio || 1);
            const cv = document.createElement('canvas');
            cv.width = cv.height = Math.round(px * dpr);
            const ctx = cv.getContext('2d');
            ctx.scale(cv.width / 24, cv.height / 24);
            _hgiDraw(ctx, inner, color);
            const img = new Image();
            img.width = img.height = px;
            img.onload = _hgiRedrawCharts;
            img.src = cv.toDataURL();
            return (_hgiImgCache[key] = img);
        };
        // Plugin para eixo com ícones: o tick reserva o espaço e o plugin desenha o ícone por cima
        window.UICON_TICK_SPACER = '\u2003\u2002';
        // Cor da categoria por id, nome ou ícone (nas respostas da API nem sempre vem a cor)
        window.catColor = function(key, fallback = '#5f6368') {
            const list = typeof categories !== 'undefined' ? categories : [];
            const c = typeof key === 'number' ? list.find(x => x.id === key)
                : list.find(x => x.name === key) || list.find(x => x.icon && x.icon === key);
            return c?.color || fallback;
        };
        // Ícone de categoria na cor da categoria (emoji mantém as próprias cores).
        // color com !important inline vence as regras de dark mode que forçam a cor dos spans.
        window.catIcon = function(icon, color, size = '1em') {
            return `<span class="cat-opt-icon" style="display:inline-flex;align-items:center;line-height:1;flex-shrink:0;color:${color || '#5f6368'} !important;">${uicon(icon || 'hgi:Folder01', size)}</span>`;
        };
        // getIcon/getColor recebem (índice, chart) e devem ler o estado do próprio chart
        // (ex.: chart.data.datasets[0]._rows): upsertChart troca data/options mas mantém
        // os plugins da primeira renderização, então closures ficariam com dados antigos.
        window.uiconAxisPlugin = (axis, getIcon, getColor, px) => ({
            id: 'uiconAxis_' + axis,
            afterDraw(chart) {
                const s = chart.scales[axis];
                if (!s) return;
                const pad = s.options.ticks?.padding ?? 3;
                s.ticks.forEach((t, i) => {
                    const img = uiconImg(getIcon(i, chart), getColor(i, chart), px);
                    if (!img || !img.complete) return;
                    const y = s.getPixelForTick(i);
                    chart.ctx.drawImage(img, s.right - pad - px - 2, y - px / 2, px, px);
                });
            }
        });

        // ── Seletor (galeria) ───────────────────────────────────────────────────────
        const _norm = s => (s || '').toLowerCase().normalize('NFD').replace(/[\u0300-\u036f]/g, '').trim();
        // Busca em português → termos dos nomes (em inglês) dos ícones
        const _HGI_PT = {
            comida: 'food restaurant dish pizza burger noodles rice cutlery', alimentacao: 'food restaurant dish cutlery',
            restaurante: 'restaurant dish cutlery chef', mercado: 'shopping cart basket store', supermercado: 'shopping cart basket store',
            feira: 'fruit vegetable apple orange', padaria: 'bread croissant cake', cafe: 'coffee cup tea mug',
            bebida: 'drink beer wine glass cocktail', bar: 'drink beer wine cocktail', lanche: 'burger pizza fries sandwich hotdog',
            doce: 'cake candy cookie ice cupcake', fruta: 'apple banana cherry orange fruit',
            casa: 'home house sofa bed', moradia: 'home house building apartment', aluguel: 'home house building key',
            condominio: 'building apartment city', luz: 'bulb flash plug electric energy power', energia: 'bulb flash plug electric energy power battery',
            agua: 'water drop tap shower', gas: 'fire flame gas', internet: 'wifi internet router globe', wifi: 'wifi router',
            telefone: 'call phone smartphone mobile', celular: 'smartphone mobile phone call', limpeza: 'clean broom bucket washing spray',
            moveis: 'sofa chair table bed lamp', reforma: 'wrench tool hammer screwdriver paint construction', manutencao: 'wrench tool hammer screwdriver',
            conserto: 'wrench tool hammer screwdriver', jardim: 'plant flower tree leaf garden', planta: 'plant flower tree leaf',
            transporte: 'car bus train taxi bicycle motorbike metro', carro: 'car', combustivel: 'fuel gas petrol station', gasolina: 'fuel gas petrol station',
            posto: 'fuel gas station', estacionamento: 'parking car', uber: 'taxi car', taxi: 'taxi car', onibus: 'bus', metro: 'train metro subway',
            trem: 'train metro', moto: 'motorbike motorcycle scooter', bicicleta: 'bicycle bike', bike: 'bicycle bike', aviao: 'airplane flight plane',
            voo: 'airplane flight plane', viagem: 'airplane luggage travel suitcase beach map passport', ferias: 'beach sun island luggage airplane',
            hotel: 'hotel bed building', praia: 'beach sun umbrella island', saude: 'health medicine hospital heart pill stethoscope doctor medical',
            farmacia: 'pill medicine tablet capsule drug', remedio: 'pill medicine tablet capsule drug', medico: 'doctor hospital stethoscope medical',
            consulta: 'doctor stethoscope medical', hospital: 'hospital medical ambulance', dentista: 'dental tooth', academia: 'dumbbell gym workout fitness',
            esporte: 'sport running football basketball dumbbell', educacao: 'school book education graduation student pencil library',
            escola: 'school book student pencil', curso: 'school book education graduation', faculdade: 'graduation school university student',
            livro: 'book library', lazer: 'game gamepad movie music party ticket', diversao: 'game party smile ticket',
            cinema: 'movie film cinema popcorn video', filme: 'movie film video', musica: 'music headphones note guitar',
            jogo: 'game gamepad console joystick', games: 'game gamepad console joystick', streaming: 'tv play video monitor music',
            assinatura: 'subscription tv play video music', compras: 'shopping bag cart store tag gift', shopping: 'shopping bag cart store',
            roupa: 'shirt dress clothes jacket hanger', vestuario: 'shirt dress clothes jacket hanger', sapato: 'shoe sneaker boot', tenis: 'shoe sneaker',
            beleza: 'beauty hair scissors lipstick makeup perfume cosmetic', cabelo: 'hair scissors comb', salao: 'hair scissors beauty',
            presente: 'gift present', pet: 'dog cat pet paw bone fish bird', animal: 'dog cat pet paw bird fish', cachorro: 'dog paw bone',
            gato: 'cat paw', racao: 'dog cat bone paw', crianca: 'baby child kid toy teddy', bebe: 'baby child', filho: 'baby child kid',
            familia: 'family user users people group', pessoa: 'user man woman', pessoas: 'users people group family', usuario: 'user',
            casal: 'heart love couple ring', amor: 'heart love', trabalho: 'work office briefcase laptop desk', escritorio: 'office briefcase desk laptop',
            tecnologia: 'laptop computer smartphone headphones cpu', eletronico: 'laptop computer smartphone headphones',
            dinheiro: 'money coin wallet cash dollar', financas: 'money bank coin wallet chart credit', banco: 'bank', cartao: 'credit card',
            investimento: 'piggy saving chart growth invest gold coin', poupanca: 'piggy saving coin', reserva: 'piggy saving safe',
            imposto: 'tax invoice receipt document percent', taxa: 'tax percent receipt', seguro: 'shield insurance umbrella security',
            emprestimo: 'loan money bank', divida: 'loan money invoice', salario: 'money salary wallet cash briefcase', renda: 'money wallet cash',
            doacao: 'donation charity heart hand', igreja: 'church pray', servicos: 'service tool wrench settings customer',
            documento: 'document file paper contract stamp', correio: 'mail package delivery box truck', entrega: 'delivery package box truck',
            seguranca: 'shield lock security camera', divisao: 'balance scale split divide share', balanca: 'balance scale',
            meta: 'target goal flag trophy star', alvo: 'target', objetivo: 'target goal flag trophy', outros: 'grid category dashboard star more folder',
        };
        const _HGI_CHIPS = ['Sugestões', 'Finanças', 'Casa', 'Comida', 'Mercado', 'Transporte', 'Saúde', 'Lazer', 'Compras', 'Pessoas', 'Pet', 'Viagem', 'Educação', 'Trabalho', 'Serviços'];
        const _HGI_SUGGESTED = ['ShoppingCart01', 'ShoppingBag01', 'Restaurant01', 'Coffee01', 'Pizza01', 'Hamburger01', 'Home01', 'Building03', 'Bulb', 'Flash',
            'Wifi01', 'SmartPhone01', 'Car01', 'Bus01', 'Train01', 'FuelStation', 'Airplane01', 'Medicine02', 'Hospital01', 'Dumbbell01', 'Book02',
            'School', 'Game', 'Video01', 'MusicNote01', 'TShirt', 'Gift', 'PawPrint', 'Cat', 'Baby01', 'UserGroup', 'User', 'Briefcase01', 'Laptop',
            'Money03', 'Wallet01', 'CreditCard', 'PiggyBank', 'Bank', 'Invoice01', 'Shield01', 'Wrench01', 'DeliveryTruck02', 'Target02', 'BalanceScale',
            'Favourite', 'Star', 'Folder01', 'Settings02', 'Calendar03'];

        let _hgiIndex = null;  // [{n, t:[tokens]}]
        function _hgiBuildIndex() {
            _hgiIndex = Object.keys(_hgiData).sort().map(n => ({
                n, t: n.split(/(?<=[a-z])(?=[A-Z])|(?<=[A-Za-z])(?=\d)|(?<=\d)(?=[A-Za-z])/).map(x => x.toLowerCase())
            }));
        }
        function _hgiSearch(q) {
            const words = _norm(q).split(/\s+/).filter(Boolean);
            if (!words.length) return _HGI_SUGGESTED.filter(n => _hgiData[n]);
            const groups = words.map(w => {
                const terms = new Set([w]);
                Object.keys(_HGI_PT).forEach(k => { if (k === w || (w.length >= 3 && k.startsWith(w))) _HGI_PT[k].split(' ').forEach(t => terms.add(t)); });
                return [...terms];
            });
            const scored = [];
            for (const it of _hgiIndex) {
                let score = 0, ok = true;
                for (const terms of groups) {
                    let best = 0;
                    for (const term of terms) for (const tk of it.t) {
                        if (tk === term) best = Math.max(best, 2);
                        else if (term.length >= 2 && tk.startsWith(term)) best = Math.max(best, 1);
                    }
                    if (!best) { ok = false; break; }
                    score += best;
                }
                if (ok) scored.push([score, it.n]);
            }
            return scored.sort((a, b) => b[0] - a[0] || a[1].length - b[1].length || a[1].localeCompare(b[1])).map(x => x[1]);
        }

        // Campo de formulário: input hidden (mesmo id de antes) + botão que abre a galeria
        window.iconField = function(id, value, fallback) {
            const v = value || fallback || '';
            return `<input type="hidden" id="${id}" value="${(v || '').replace(/"/g, '&quot;')}">
                <button type="button" class="icon-field-btn" id="${id}_btn" onclick="openIconPicker('${id}')" title="Escolher ícone">
                    <span class="icon-field-preview" id="${id}_preview">${uicon(v) || '<span style="opacity:.45;font-size:22px;">+</span>'}</span>
                </button>`;
        };

        let _hgiPickerTarget = null;
        window.openIconPicker = async function(targetId) {
            _hgiPickerTarget = targetId;
            const cur = document.getElementById(targetId)?.value || '';
            document.getElementById('iconPicker')?.remove();
            const el = document.createElement('div');
            el.id = 'iconPicker';
            el.className = 'icon-picker-overlay';
            el.innerHTML = `
                <div class="icon-picker" role="dialog" aria-label="Escolher ícone">
                    <div class="icon-picker-head">
                        <h3>Escolher ícone</h3>
                        <button type="button" class="ic-btn icon-picker-close" onclick="closeIconPicker()">${ic('close', 22)}</button>
                    </div>
                    <div class="icon-picker-search">
                        ${ic('search', 18)}
                        <input type="text" id="iconPickerQ" placeholder="Buscar (ex.: mercado, carro, saúde)" autocomplete="off" oninput="_hgiRenderGrid()">
                    </div>
                    <div class="icon-picker-chips">${_HGI_CHIPS.map(c => `<button type="button" onclick="_hgiChip('${c}')">${c}</button>`).join('')}</div>
                    <div class="icon-picker-grid" id="iconPickerGrid"><p class="icon-picker-msg">Carregando ícones…</p></div>
                    <div class="icon-picker-foot">
                        <span>ou emoji</span>
                        <input type="text" id="iconPickerEmoji" maxlength="10" value="${isHgi(cur) ? '' : (cur || '').replace(/"/g, '&quot;')}">
                        <button type="button" class="icon-picker-use" onclick="_hgiPick(document.getElementById('iconPickerEmoji').value.trim())">Usar emoji</button>
                    </div>
                </div>`;
            document.body.appendChild(el);
            document.addEventListener('keydown', _hgiEsc);
            const all = Array.from({ length: HGI_BUCKETS }, (_, b) => _hgiLoadBucket(b));
            try {
                await Promise.all(all);
            } catch (e) {
                const g = document.getElementById('iconPickerGrid');
                if (g) g.innerHTML = '<p class="icon-picker-msg">Não foi possível carregar a galeria. Verifique a conexão.</p>';
                return;
            }
            _hgiBuildIndex();
            if (document.getElementById('iconPicker')) _hgiRenderGrid();
        };
        function _hgiEsc(e) { if (e.key === 'Escape') closeIconPicker(); }
        window.closeIconPicker = function() {
            document.getElementById('iconPicker')?.remove();
            document.removeEventListener('keydown', _hgiEsc);
        };
        window._hgiChip = function(c) {
            const q = document.getElementById('iconPickerQ');
            q.value = c === 'Sugestões' ? '' : c;
            _hgiRenderGrid();
        };
        const HGI_MAX_GRID = 240;
        window._hgiRenderGrid = function() {
            const grid = document.getElementById('iconPickerGrid');
            if (!grid || !_hgiIndex) return;
            const q = document.getElementById('iconPickerQ').value;
            const cur = document.getElementById(_hgiPickerTarget)?.value || '';
            const res = _hgiSearch(q);
            if (!res.length) { grid.innerHTML = '<p class="icon-picker-msg">Nenhum ícone encontrado. Tente outra palavra (em português ou inglês).</p>'; return; }
            grid.innerHTML = res.slice(0, HGI_MAX_GRID).map(n => `
                <button type="button" class="icon-picker-cell${cur === 'hgi:' + n ? ' selected' : ''}" title="${n}" onclick="_hgiPick('hgi:${n}')">
                    <svg width="24" height="24" viewBox="0 0 24 24" ${HGI_ROOT}>${_hgiData[n]}</svg>
                </button>`).join('')
                + (res.length > HGI_MAX_GRID ? `<p class="icon-picker-msg">Mostrando ${HGI_MAX_GRID} de ${res.length}. Refine a busca.</p>` : '');
            grid.scrollTop = 0;
        };
        window._hgiPick = function(v) {
            if (!v) return;
            const input = document.getElementById(_hgiPickerTarget);
            if (input) {
                input.value = v;
                if (isHgi(v)) ensureIcons([v]);
                const prev = document.getElementById(_hgiPickerTarget + '_preview');
                if (prev) prev.innerHTML = uicon(v);
                input.dispatchEvent(new Event('change', { bubbles: true }));
            }
            closeIconPicker();
        };
